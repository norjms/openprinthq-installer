"""A real sign-in to the hub through Authentik, without a browser (V1-AUTH-02).

It does what a browser does: starts at the hub's /auth/login, follows the redirect to Authentik, answers
Authentik's flows through its flow executor API (the same API Authentik's own pages use), follows the
authorization back to the hub's callback, and ends with the hub's session cookie. Nothing is short-cut: the
hub exchanges the code with Authentik and reads the person's groups exactly as it would for anyone.
"""

from typing import Any
from urllib.parse import parse_qs, quote, urljoin, urlsplit

import httpx

from manager import authentik as ak


def _executor(base: str, slug: str, query: str) -> str:
    return f"{base}/api/v3/flows/executor/{slug}/?query={quote(query)}"


def _run_flow(
    client: httpx.Client,
    base: str,
    slug: str,
    query: str,
    username: str = "",
    password: str = "",
    prompt: dict[str, str] | None = None,
    seen: list[str] | None = None,
) -> str:
    """Answer one Authentik flow; return where it sends the browser when done. ``prompt`` answers a prompt
    stage, such as the password flow's (V1-AUTH-06)."""
    url = _executor(base, slug, query)
    response = client.get(url)
    for _ in range(12):
        if response.is_redirect:
            target = urljoin(base + "/", response.headers["location"])
            if urlsplit(target).path.endswith(f"/api/v3/flows/executor/{slug}/"):
                # A stage passed and the executor sends the browser back to itself for the next one.
                url = target
                response = client.get(url)
                continue
            return target
        challenge = response.json()
        component = challenge.get("component")
        if seen is not None:
            seen.append(str(component))
        if challenge.get("response_errors"):
            raise AssertionError(
                f"Authentik refused the answer to {component}: {challenge['response_errors']}"
            )
        if component == "xak-flow-redirect":
            target = challenge["to"]
            if "/api/v3/flows/executor/" in target:
                response = client.get(urljoin(base + "/", target))
                continue
            return urljoin(base + "/", target)
        if component == "ak-stage-identification":
            response = client.post(url, json={"component": component, "uid_field": username})
        elif component == "ak-stage-password":
            response = client.post(url, json={"component": component, "password": password})
        elif component == "ak-stage-consent":
            response = client.post(url, json={"component": component, "token": challenge.get("token", "")})
        elif component == "ak-stage-prompt" and prompt is not None:
            response = client.post(url, json={"component": component, **prompt})
        elif component == "ak-stage-access-denied":
            raise AssertionError(f"Authentik denied access: {challenge.get('error_message')}")
        else:
            raise AssertionError(f"unexpected Authentik challenge {component}: {challenge}")
    raise AssertionError("Authentik's flow did not finish")


_FLOW = "/if/flow/"
_EXECUTOR = "/api/v3/flows/executor/"


def _flow_at(location: str) -> tuple[str, str, str] | None:
    """(Authentik's base address, flow slug, flow query) when the location is one of Authentik's flows.
    Authentik may be at the root of its own name or at a path of another (decision 133), so the base is
    everything before the flow's own path."""
    parts = urlsplit(location)
    origin = f"{parts.scheme}://{parts.netloc}"
    if _FLOW in parts.path:
        prefix, rest = parts.path.split(_FLOW, 1)
        return origin + prefix, rest.split("/")[0], parts.query
    if _EXECUTOR in parts.path:
        # Authentik may send a client that does not ask for a page straight to its flow executor.
        prefix, rest = parts.path.split(_EXECUTOR, 1)
        return origin + prefix, rest.split("/")[0], parse_qs(parts.query).get("query", [""])[0]
    return None


def sign_in(hub_url: str, username: str, password: str, verify: Any) -> httpx.Client:
    """Sign in to the hub as this person; returns a client holding the hub's session."""
    client = httpx.Client(verify=verify, follow_redirects=False, timeout=60)
    response = client.get(f"{hub_url}/auth/login")
    assert response.status_code in (302, 303, 307), f"/auth/login answered {response.status_code}"
    location = response.headers["location"]
    for _ in range(10):
        parts = urlsplit(location)
        if parts.netloc == urlsplit(hub_url).netloc and parts.path.startswith("/auth/callback"):
            response = client.get(location)  # the hub's callback: it exchanges the code with Authentik
            assert response.status_code in (302, 303, 307), (
                f"callback answered {response.status_code}: {response.text[:300]}"
            )
            return client
        flow = _flow_at(location)
        if flow:
            location = _run_flow(client, *flow, username, password)
            continue
        response = client.get(location)
        assert response.is_redirect, f"{location} answered {response.status_code}: {response.text[:300]}"
        location = urljoin(location, response.headers["location"])
    raise AssertionError("sign-in did not reach the hub's callback")


def choose_password(link: str, password: str, verify: Any) -> str:
    """Follow a one-time password link from Authentik, as the owner does in a browser: Authentik's page asks
    for the new password twice, writes it and signs the person in. Returns where Authentik sends them."""
    flow = _flow_at(link)
    assert flow, link
    base, slug, query = flow
    seen: list[str] = []
    with httpx.Client(verify=verify, follow_redirects=False, timeout=60) as client:
        page = client.get(link)
        assert page.status_code == 200, f"{link} answered {page.status_code}"
        done = _run_flow(
            client,
            base,
            slug,
            query,
            prompt={"password": password, "password_repeat": password},
            seen=seen,
        )
    assert "ak-stage-prompt" in seen, f"Authentik's page never asked for the password: {seen}, then {done}"
    return done


def create_person(
    base_url: str, token: str, username: str, password: str, group: str = ak.ADMIN_GROUP
) -> None:
    """A test person in Authentik, in the hub's admin group, with a password."""
    with ak.Authentik(base_url, token) as api:
        group_pk = api.group(group)
        found = api._one("/core/users/", username=username)  # noqa: SLF001
        if found is None:
            found = api._call(  # noqa: SLF001
                "POST",
                "/core/users/",
                json={
                    "username": username,
                    "name": "Test Person",
                    "email": f"{username}@example.test",
                    "groups": [group_pk],
                },
            )
        api._call("POST", f"/core/users/{found['pk']}/set_password/", json={"password": password})  # noqa: SLF001


def sign_in_forward(app_url: str, username: str, password: str, verify: Any) -> httpx.Client:
    """Sign in to an application behind Authentik's forward-auth, such as OpenPrintHQ: start at its page,
    follow the outpost's redirect to Authentik, answer the flows, follow the outpost's callback, and end with
    the outpost's session cookie for the application's own address."""
    client = httpx.Client(verify=verify, follow_redirects=False, timeout=60)
    app_parts = urlsplit(app_url)
    location = f"{app_url}/"
    for _ in range(14):
        parts = urlsplit(location)
        flow = _flow_at(location)
        if flow:
            location = _run_flow(client, *flow, username, password)
            continue
        if parts.netloc == app_parts.netloc and parts.path.startswith(app_parts.path + "/"):
            # The application's own page: through forward-auth, with the outpost's cookie once signed in.
            response = client.get(location)
            if response.status_code == 200:
                return client
            assert response.is_redirect, f"{location} answered {response.status_code}: {response.text[:300]}"
            location = urljoin(location, response.headers["location"])
            continue
        # Anything else (the outpost's start and callback, Authentik's authorization) only redirects.
        response = client.get(location)
        assert response.is_redirect, f"{location} answered {response.status_code}: {response.text[:300]}"
        location = urljoin(location, response.headers["location"])
    raise AssertionError(f"forward-auth sign-in did not reach {app_url}")

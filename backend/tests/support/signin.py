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


def _run_flow(client: httpx.Client, base: str, slug: str, query: str, username: str, password: str) -> str:
    """Answer one Authentik flow; return where it sends the browser when done."""
    url = _executor(base, slug, query)
    response = client.get(url)
    for _ in range(12):
        if response.is_redirect:
            return urljoin(base + "/", response.headers["location"])
        challenge = response.json()
        component = challenge.get("component")
        if component == "xak-flow-redirect":
            target = challenge["to"]
            if target.startswith("/api/v3/flows/executor/"):
                response = client.get(base + target)
                continue
            return urljoin(base + "/", target)
        if component == "ak-stage-identification":
            response = client.post(url, json={"component": component, "uid_field": username})
        elif component == "ak-stage-password":
            response = client.post(url, json={"component": component, "password": password})
        elif component == "ak-stage-consent":
            response = client.post(url, json={"component": component, "token": challenge.get("token", "")})
        elif component == "ak-stage-access-denied":
            raise AssertionError(f"Authentik denied access: {challenge.get('error_message')}")
        else:
            raise AssertionError(f"unexpected Authentik challenge {component}: {challenge}")
    raise AssertionError("Authentik's flow did not finish")


def sign_in(hub_url: str, username: str, password: str, verify: Any) -> httpx.Client:
    """Sign in to the hub as this person; returns a client holding the hub's session."""
    client = httpx.Client(verify=verify, follow_redirects=False, timeout=60)
    response = client.get(f"{hub_url}/auth/login")
    assert response.status_code in (302, 303, 307), f"/auth/login answered {response.status_code}"
    location = response.headers["location"]
    for _ in range(10):
        parts = urlsplit(location)
        if parts.netloc == urlsplit(hub_url).netloc:
            response = client.get(location)  # the hub's callback: it exchanges the code with Authentik
            assert response.status_code in (302, 303, 307), (
                f"callback answered {response.status_code}: {response.text[:300]}"
            )
            return client
        base = f"{parts.scheme}://{parts.netloc}"
        if parts.path.startswith("/if/flow/"):
            slug = parts.path.split("/")[3]
            location = _run_flow(client, base, slug, parts.query, username, password)
            continue
        if parts.path.startswith("/api/v3/flows/executor/"):
            # Authentik may send a client that does not ask for a page straight to its flow executor.
            slug = parts.path.split("/")[5]
            query = parse_qs(parts.query).get("query", [""])[0]
            location = _run_flow(client, base, slug, query, username, password)
            continue
        response = client.get(location)
        assert response.is_redirect, f"{location} answered {response.status_code}: {response.text[:300]}"
        location = urljoin(location, response.headers["location"])
    raise AssertionError("sign-in did not reach the hub's callback")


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

"""A real sign-in through Authelia, without a browser (V1-AUTH-02, round 29).

It does what a browser does: starts at the hub's /auth/login (or at a page of the farm, behind forward-auth),
follows the redirects to Authelia's sign-in page, answers it through Authelia's own API (the one its page
uses), and follows Authelia back. Nothing is short-cut: the hub exchanges the code with Authelia and reads the
person's groups from the ID token exactly as it would for anyone.
"""

import base64
import hashlib
import hmac
import struct
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

AUTH_PATH = "/authelia"


def _auth_base(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{AUTH_PATH}"


def _is_portal(url: str) -> bool:
    """Authelia's sign-in or consent page: under its path, and not its API."""
    path = urlsplit(url).path
    return path.startswith(AUTH_PATH) and not path.startswith(f"{AUTH_PATH}/api/")


def _first_factor(client: httpx.Client, portal: str, username: str, password: str) -> str | None:
    """Sign in on Authelia's page; returns where Authelia sends the browser next, if anywhere."""
    query = {k: v[0] for k, v in parse_qs(urlsplit(portal).query).items()}
    body: dict[str, Any] = {"username": username, "password": password, "keepMeLoggedIn": False}
    if "rd" in query:
        body["targetURL"] = query["rd"]
        body["requestMethod"] = "GET"
    if "flow_id" in query:
        body["flowID"] = query["flow_id"]
        body["flow"] = query.get("flow", "openid_connect")
        if "subflow" in query:
            body["subflow"] = query["subflow"]
    answer = client.post(f"{_auth_base(portal)}/api/firstfactor", json=body)
    assert answer.status_code == 200, (
        f"Authelia refused the sign-in: {answer.status_code} {answer.text[:300]}"
    )
    data = answer.json()
    assert data.get("status") == "OK", data
    return (data.get("data") or {}).get("redirect")


def _consent(client: httpx.Client, portal: str) -> str:
    """Authelia's consent page for the hub: implicit consent normally skips it; if shown, accept it."""
    query = {k: v[0] for k, v in parse_qs(urlsplit(portal).query).items()}
    flow = query.get("flow_id") or query.get("id")
    details = client.get(f"{_auth_base(portal)}/api/oidc/consent", params={"flow_id": flow})
    assert details.status_code == 200, details.text[:300]
    client_id = details.json()["data"]["client_id"]
    answer = client.post(
        f"{_auth_base(portal)}/api/oidc/consent",
        json={"flow_id": flow, "client_id": client_id, "consent": True, "pre_configuration": False},
    )
    assert answer.status_code == 200, answer.text[:300]
    return answer.json()["data"]["redirect_uri"]


class AuthenticatorApp:
    """What a phone does with the key of two-factor sign-in: a new code every half minute. Authelia takes each
    code once, and the next one too, so this gives one it hasn't given, and waits if it must."""

    def __init__(self, key: str) -> None:
        self._key = base64.b32decode(key.replace(" ", "") + "=" * (-len(key.replace(" ", "")) % 8))
        self._last = 0

    def code(self) -> str:
        while (step := max(self._last + 1, int(time.time()) // 30)) > int(time.time()) // 30 + 1:
            time.sleep(1)
        self._last = step
        mac = hmac.new(self._key, struct.pack(">Q", step), hashlib.sha1).digest()
        at = mac[-1] & 15
        return f"{(struct.unpack('>I', mac[at : at + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def _where(portal: str) -> dict[str, Any]:
    """What the sign-in page sends along so that Authelia knows where the person was going."""
    query = {k: v[0] for k, v in parse_qs(urlsplit(portal).query).items()}
    names = {"rd": "targetURL", "flow_id": "flowID", "flow": "flow", "subflow": "subflow"}
    return {names[k]: v for k, v in query.items() if k in names}


def send_code(client: httpx.Client, portal: str, code: str) -> httpx.Response:
    """Two-factor sign-in: the code, on the page after the password."""
    return client.post(f"{_auth_base(portal)}/api/secondfactor/totp", json={"token": code, **_where(portal)})


def password_again(client: httpx.Client, portal: str, password: str) -> str:
    """The password once more, on the page that asks for it before something sensitive."""
    answer = client.post(
        f"{_auth_base(portal)}/api/firstfactor/reauthenticate", json={"password": password, **_where(portal)}
    )
    assert answer.status_code == 200, answer.text[:300]
    return answer.json()["data"]["redirect"]


def _follow(
    client: httpx.Client,
    start: str,
    username: str,
    password: str,
    done: Any,
    steps: int = 16,
    code: Callable[[], str] | None = None,
) -> httpx.Response:
    location = start
    signed_in = False
    for _ in range(steps):
        if _is_portal(location):
            if "consent" in urlsplit(location).path:
                location = _consent(client, location)
                continue
            if signed_in and code:
                answer = send_code(client, location, code())
                assert answer.status_code == 200, f"the code was refused: {answer.text[:300]}"
                code = None
                location = answer.json()["data"]["redirect"]
                continue
            if signed_in:
                raise AssertionError(f"Authelia asked to sign in again: {location}")
            redirect = _first_factor(client, location, username, password)
            signed_in = True
            location = redirect or parse_qs(urlsplit(location).query).get("rd", [location])[0]
            continue
        response = client.get(location)
        if done(location, response):
            return response
        assert response.is_redirect, f"{location} answered {response.status_code}: {response.text[:300]}"
        location = urljoin(location, response.headers["location"])
    raise AssertionError(f"sign-in did not finish, last at {location}")


def sign_in(
    hub_url: str, username: str, password: str, verify: Any, code: Callable[[], str] | None = None
) -> httpx.Client:
    """Sign in to the hub as this person, with a code when they have two-factor sign-in on; returns a client
    holding the hub's session."""
    client = httpx.Client(verify=verify, follow_redirects=False, timeout=60)
    hub = urlsplit(hub_url).netloc

    def at_callback(location: str, response: httpx.Response) -> bool:
        parts = urlsplit(location)
        if parts.netloc == hub and parts.path.startswith("/auth/callback"):
            # The hub's callback: it exchanges the code with Authelia and starts its own session.
            assert response.status_code in (302, 303, 307), (
                f"callback answered {response.status_code}: {response.text[:300]}"
            )
            return True
        return False

    _follow(client, f"{hub_url}/auth/login", username, password, at_callback, code=code)
    return client


def sign_in_forward(app_url: str, username: str, password: str, verify: Any) -> httpx.Client:
    """Sign in to an application behind Authelia's forward-auth, such as the farm: start at its page, follow
    the redirect to Authelia's sign-in page, sign in there, and end on the application's page, with
    Authelia's session cookie for the hub's name."""
    client = httpx.Client(verify=verify, follow_redirects=False, timeout=60)
    app = urlsplit(app_url)

    def on_app(location: str, response: httpx.Response) -> bool:
        parts = urlsplit(location)
        return parts.netloc == app.netloc and parts.path.startswith(app.path) and response.status_code == 200

    _follow(client, f"{app_url}/", username, password, on_app)
    return client


def sign_in_refused(app_url: str, username: str, password: str, verify: Any) -> httpx.Response:
    """Sign in through Authelia's page on the way to an application behind forward-auth that this person may
    not open, then ask for the application again. Returns that answer: the proxy's, for a refusal."""
    with httpx.Client(verify=verify, follow_redirects=False, timeout=60) as client:
        first = client.get(f"{app_url}/", headers={"Accept": "text/html"})
        assert first.is_redirect, f"{app_url}/ answered {first.status_code} before signing in"
        portal = urljoin(f"{app_url}/", first.headers["location"])
        assert _is_portal(portal), portal
        _first_factor(client, portal, username, password)
        return client.get(f"{app_url}/", headers={"Accept": "text/html"})


def choose_password(link: str, password: str, verify: Any) -> str:
    """Follow the hub's one-time password link as the owner does in a browser: the hub's page asks for the
    new password twice and sets it in LLDAP. Returns where the hub sends them (its sign-in)."""
    with httpx.Client(verify=verify, follow_redirects=False, timeout=60) as client:
        page = client.get(link)
        assert page.status_code == 200 and 'name="password"' in page.text, (
            f"{link} answered {page.status_code}"
        )
        answer = client.post(link, data={"password": password, "again": password})
        assert answer.status_code == 303, (
            f"the hub refused the password: {answer.status_code} {answer.text[:300]}"
        )
        return answer.headers["location"]


def create_person(directory: Any, username: str, password: str, groups: tuple[str, ...]) -> None:
    """A test person in LLDAP, in these groups, with a password; ``directory`` is the manager's LLDAP "
    "client."""
    directory.ready()
    directory.ensure_user(username, f"{username}@example.test", "Test Person")
    for group in groups:
        directory.ensure_member(username, group)
    directory.ensure_password(username, password)

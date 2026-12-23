"""The installer's own sign-in: its service account, one-time links, sessions, the API token and the host
commands (V1-MGR-06, V1-MGR-07). Fakes only; the build stage runs the same commands in both images."""

import re
import stat

import pytest
from fastapi.testclient import TestClient

from manager import __main__ as entry
from manager.config import Settings, _host_address
from manager.errors import InstallerError
from manager.main import OPEN, create_app
from manager.signin import (
    CODE_LIFETIME,
    COOKIE,
    RENEW_AFTER,
    SESSION_LIFETIME,
    SIGNIN_FILE,
    Attempts,
    SignIn,
    link_line,
)
from tests.support.api import signed_in
from tests.support.v1 import make_installer

LINE = re.compile(
    r"Sign in to the installer: open http://<this machine>:18367/manage/signin#([A-Za-z0-9_-]{40,}) "
)


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _app(tmp_path):
    installer, *_ = make_installer(tmp_path)
    settings = Settings(
        bind="127.0.0.1", port=18367, data_dir=tmp_path / "data", resume_apply=False, backup_schedule=False
    )
    return create_app(settings, installer)


def _code(output: str) -> str:
    found = LINE.findall(output)
    assert len(found) == 1, output
    return found[0]


def _sign_in(client: TestClient, code: str):
    return client.post("/api/v1/auth/signin", json={"code": code})


def _error(response, status: int, code: str) -> dict:
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert error["code"] == code
    return error


@pytest.mark.req("V1-MGR-06")
def test_the_first_start_makes_the_service_account_and_logs_a_one_time_link(tmp_path, capsys):
    app = _app(tmp_path)
    with TestClient(app) as client:
        code = _code(capsys.readouterr().out)
        assert app.state.signin.has_account()
        assert client.get("/api/v1/auth/status").json() == {"signed_in": False}
        _error(client.get("/api/v1/install/state"), 401, "AUTH_REQUIRED")

        answer = _sign_in(client, code)
        assert answer.status_code == 200 and answer.json() == {"signed_in": True}
        cookie = answer.headers["set-cookie"]
        assert cookie.startswith(f"{COOKIE}=")
        assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/" in cookie
        assert f"Max-Age={SESSION_LIFETIME}" in cookie
        assert "Secure" not in cookie  # plain HTTP on the owner's own network
        assert client.get("/api/v1/auth/status").json() == {"signed_in": True}
        assert client.get("/api/v1/install/state").status_code == 200
        # Used once, it is spent.
        _error(_sign_in(TestClient(app), code), 401, "AUTH_CODE_INVALID")


@pytest.mark.req("V1-MGR-06")
def test_every_start_with_no_browser_signed_in_logs_a_new_link_and_none_once_one_is(tmp_path, capsys):
    clock = Clock()
    first = _app(tmp_path)
    first.state.signin.clock = clock
    with TestClient(first):
        lost = _code(capsys.readouterr().out)  # the log that held it was rotated away
    # Restarted with no one signed in: a new link, and the account is the same one.
    again = _app(tmp_path)
    again.state.signin.clock = clock
    with TestClient(again) as browser:
        code = _code(capsys.readouterr().out)
        assert code != lost
        assert _sign_in(browser, code).status_code == 200
        session = browser.cookies[COOKIE]
    # Restarted with a browser signed in: nothing is logged, and no code is made.
    quiet = _app(tmp_path)
    quiet.state.signin.clock = clock
    with TestClient(quiet):
        assert "Sign in to the installer" not in capsys.readouterr().out
    assert quiet.state.signin.check_session(session) == "ok"
    # Once that session has ended (signed out, or 30 days unused), a start logs a link again.
    clock.now += SESSION_LIFETIME + 1
    later = _app(tmp_path)
    later.state.signin.clock = clock
    with TestClient(later):
        _code(capsys.readouterr().out)
    signin = SignIn(tmp_path / "data", clock=clock)
    signin.end_session(signin.redeem(signin.new_code()))
    with TestClient(_app(tmp_path)):
        _code(capsys.readouterr().out)


@pytest.mark.req("V1-MGR-06")
def test_a_code_works_once_and_for_24_hours_and_a_refusal_says_not_which(tmp_path):
    clock = Clock()
    signin = SignIn(tmp_path / "data", clock=clock)
    old = signin.new_code()
    used = signin.new_code()
    assert signin.redeem(used)
    clock.now += CODE_LIFETIME + 1
    app = _app(tmp_path)
    app.state.signin.clock = clock
    client = TestClient(app)
    refusals = [_sign_in(client, c) for c in (used, old, "a-wrong-code-of-the-right-length-0123456789abc")]
    bodies = [_error(r, 401, "AUTH_CODE_INVALID") for r in refusals]
    assert bodies[0] == bodies[1] == bodies[2]
    assert bodies[0]["check"][1].startswith("Use the newest link")
    fresh = app.state.signin.new_code()
    assert _sign_in(client, fresh).status_code == 200


@pytest.mark.req("V1-MGR-06")
def test_sessions_and_the_api_token_grant_access_and_nothing_else_does(tmp_path):
    app = _app(tmp_path)
    signin = app.state.signin
    browser = TestClient(app)
    assert _sign_in(browser, signin.new_code()).status_code == 200
    assert browser.get("/api/v1/install/state").status_code == 200

    token = signin.new_token()
    script = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    assert script.get("/api/v1/install/state").status_code == 200
    for header in (f"Bearer {token}x", f"Basic {token}", "Bearer ", token):
        _error(
            TestClient(app, headers={"Authorization": header}).get("/api/v1/install/state"),
            401,
            "AUTH_REQUIRED",
        )
    forged = TestClient(app, cookies={COOKIE: "not-a-session"})
    _error(forged.get("/api/v1/install/state"), 401, "AUTH_REQUIRED")
    assert forged.get("/api/v1/auth/status").json() == {"signed_in": False}
    # A new token replaces the old one.
    signin.new_token()
    _error(script.get("/api/v1/install/state"), 401, "AUTH_REQUIRED")


def _sample_path(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x", path)


def _routes(routes):
    """Every route the app answers, through the routers it includes (FastAPI keeps those as their own
    objects in app.routes, holding the router they came from)."""
    for route in routes:
        included = getattr(route, "original_router", None)
        if included is not None:
            yield from _routes(included.routes)
        else:
            yield route


@pytest.mark.req("V1-MGR-06")
def test_every_api_route_but_the_open_ones_is_refused_without_signing_in(tmp_path):
    app = _app(tmp_path)
    client = TestClient(app)
    checked, seen = 0, set()
    for route in _routes(app.routes):
        methods = getattr(route, "methods", None) or set()
        path = route.path
        # Any route outside /api would be served without signing in: only /health may be.
        assert path.startswith("/api/") or path == "/health", path
        for method in sorted(methods):
            seen.add(f"{method} {path}")
            response = client.request(method, _sample_path(path), json={})
            if (method, path) in OPEN:
                assert response.status_code != 401, (method, path)
            elif method == "HEAD":
                assert response.status_code == 401, path  # no body to a HEAD
                checked += 1
            else:
                _error(response, 401, "AUTH_REQUIRED")
                checked += 1
    # The walk found every route the API documents, so none was missed.
    documented = {
        f"{m.upper()} {p}"
        for p, ops in signed_in(app).get("/api/openapi.json").json()["paths"].items()
        for m in ops
    }
    assert documented <= seen, documented - seen
    assert checked >= 25
    assert {("POST", "/api/v1/auth/signin"), ("GET", "/api/v1/auth/status")} <= OPEN
    assert {p for _, p in OPEN} == {"/health", "/api/v1/auth/signin", "/api/v1/auth/status"}
    # Paths no route has are refused too, before anything says whether they exist.
    _error(client.get("/api/nope"), 401, "AUTH_REQUIRED")
    # Whoever is not signed in is not told how the machine is run (OPHQ-197): the screens explain that.
    for refused in (
        client.get("/api/v1/install/state"),
        client.post("/api/v1/auth/signin", json={"code": "wrong"}),
    ):
        assert refused.status_code == 401
        for told in ("docker", "signin-link", "api-token", "Bearer"):
            assert told not in refused.text, (told, refused.text)


@pytest.mark.req("V1-MGR-06")
def test_a_change_with_a_session_needs_the_screens_header_or_json_and_a_token_does_not(tmp_path):
    app = _app(tmp_path)
    browser = TestClient(app)
    assert _sign_in(browser, app.state.signin.new_code()).status_code == 200
    plain = {"content-type": "text/plain"}
    _error(
        browser.post("/api/v1/install/preflight/continue", content=b"", headers=plain),
        403,
        "AUTH_NOT_FROM_SCREENS",
    )
    _error(
        browser.post("/api/v1/install/preflight", content=b"{}", headers=plain), 403, "AUTH_NOT_FROM_SCREENS"
    )
    assert browser.post("/api/v1/install/preflight", json={}).status_code == 200
    screens = browser.post("/api/v1/install/preflight", content=b"{}", headers={**plain, "x-installer": "1"})
    assert screens.status_code != 403
    assert browser.get("/api/v1/install/state").status_code == 200  # reading needs no header
    token = app.state.signin.new_token()
    script = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    assert script.post("/api/v1/install/preflight", content=b"{}", headers=plain).status_code != 403
    # Signing in itself must come from the screens too.
    code = app.state.signin.new_code()
    form = {"content-type": "application/x-www-form-urlencoded"}
    _error(
        TestClient(app).post("/api/v1/auth/signin", content=f"code={code}", headers=form),
        403,
        "AUTH_NOT_FROM_SCREENS",
    )


@pytest.mark.req("V1-MGR-07")
def test_sign_out_ends_this_session_and_sign_out_everywhere_ends_all(tmp_path):
    app = _app(tmp_path)
    signin = app.state.signin
    one, two = TestClient(app), TestClient(app)
    for client in (one, two):
        assert _sign_in(client, signin.new_code()).status_code == 200
    out = one.post("/api/v1/auth/signout", json={})
    assert out.status_code == 200 and out.json() == {"signed_in": False}
    assert f'{COOKIE}=""' in out.headers["set-cookie"] and "Max-Age=0" in out.headers["set-cookie"]
    assert one.get("/api/v1/auth/status").json() == {"signed_in": False}
    _error(one.get("/api/v1/install/state"), 401, "AUTH_REQUIRED")
    assert two.get("/api/v1/install/state").status_code == 200

    three = TestClient(app)
    assert _sign_in(three, signin.new_code()).status_code == 200
    unused = signin.new_code()
    token = signin.new_token()
    assert two.post("/api/v1/auth/signout-all", json={}).status_code == 200
    for client in (two, three):
        _error(client.get("/api/v1/install/state"), 401, "AUTH_REQUIRED")
    _error(_sign_in(TestClient(app), unused), 401, "AUTH_CODE_INVALID")
    # The token is the scripts' own; a new one is made with api-token.
    assert (
        TestClient(app, headers={"Authorization": f"Bearer {token}"}).get("/api/v1/install/state").status_code
        == 200
    )
    # Signing out needs a sign-in, so a page on another site cannot sign the owner out.
    _error(TestClient(app).post("/api/v1/auth/signout-all", json={}), 401, "AUTH_REQUIRED")


@pytest.mark.req("V1-MGR-06")
def test_a_session_lasts_30_days_from_its_last_use_and_is_renewed_on_use(tmp_path):
    clock = Clock()
    app = _app(tmp_path)
    app.state.signin.clock = clock
    browser = TestClient(app)
    assert _sign_in(browser, app.state.signin.new_code()).status_code == 200
    assert "set-cookie" not in browser.get("/api/v1/install/state").headers
    clock.now += RENEW_AFTER
    renewed = browser.get("/api/v1/install/state")
    assert renewed.status_code == 200 and f"Max-Age={SESSION_LIFETIME}" in renewed.headers["set-cookie"]
    clock.now += SESSION_LIFETIME - 10
    assert browser.get("/api/v1/install/state").status_code == 200
    clock.now += SESSION_LIFETIME + 1
    _error(browser.get("/api/v1/install/state"), 401, "AUTH_REQUIRED")


@pytest.mark.req("V1-MGR-06")
def test_sign_in_attempts_are_limited_per_client(tmp_path):
    clock = Clock()
    app = _app(tmp_path)
    app.state.signin_attempts = Attempts(limit=10, window=60, clock=clock)
    client = TestClient(app)
    for _ in range(10):
        _error(_sign_in(client, "wrong-code"), 401, "AUTH_CODE_INVALID")
    good = app.state.signin.new_code()
    _error(_sign_in(client, good), 429, "AUTH_TOO_MANY_TRIES")
    clock.now += 61
    assert _sign_in(client, good).status_code == 200


@pytest.mark.req("V1-MGR-03", "V1-MGR-06")
def test_no_code_session_or_token_is_written_in_plain_text(tmp_path, capsys):
    app = _app(tmp_path)
    secrets: list[str] = []
    with TestClient(app) as browser:
        first = _code(capsys.readouterr().out)
        secrets.append(first)
        answer = _sign_in(browser, first)
        secrets.append(answer.cookies[COOKIE])
        secrets.append(app.state.signin.new_code())
        secrets.append(app.state.signin.new_token())
        assert browser.get("/api/v1/install/state").status_code == 200
    data = tmp_path / "data"
    files = [p for p in data.rglob("*") if p.is_file()]
    assert data / SIGNIN_FILE in files
    for path in files:
        content = path.read_bytes()
        for secret in secrets:
            assert secret.encode() not in content, path.name
    assert stat.S_IMODE((data / SIGNIN_FILE).stat().st_mode) == 0o600
    assert "sha256:" in (data / SIGNIN_FILE).read_text()


@pytest.mark.req("V1-MGR-07")
def test_the_host_commands_make_a_link_a_token_and_sign_everyone_out(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AHI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AHI_PORT", "18367")
    monkeypatch.delenv("AHI_HOST_ADDRESS", raising=False)
    app = _app(tmp_path)
    signin = app.state.signin

    assert entry.main(["signin-link"]) == 0
    code = _code(capsys.readouterr().out)
    browser = TestClient(app)
    assert _sign_in(browser, code).status_code == 200

    assert entry.main(["api-token"]) == 0
    out = capsys.readouterr()
    token = out.out.strip()
    assert "\n" not in token and token.startswith("ahi_")
    assert token not in out.err and "Authorization: Bearer" in out.err
    assert signin.check_token(token)
    assert entry.main(["api-token"]) == 0
    assert not signin.check_token(token)
    assert signin.check_token(capsys.readouterr().out.strip())

    assert entry.main(["signout-all"]) == 0
    assert "signed out" in capsys.readouterr().out
    _error(browser.get("/api/v1/install/state"), 401, "AUTH_REQUIRED")
    assert entry.main(["nonsense"]) == 2


@pytest.mark.req("V1-MGR-07")
def test_a_host_command_and_the_running_manager_do_not_undo_each_other(tmp_path):
    # The command runs in a second process with its own view of the file; each change is read, made and
    # written under the lock, so neither loses the other's.
    manager, command = SignIn(tmp_path / "data"), SignIn(tmp_path / "data")
    session = manager.redeem(manager.new_code())
    token = command.new_token()
    code = command.new_code()
    assert manager.check_session(session) == "ok"
    assert manager.check_token(token)
    assert manager.redeem(code)
    with pytest.raises(InstallerError) as excinfo:
        command.redeem(code)
    assert excinfo.value.code == "AUTH_CODE_INVALID"


@pytest.mark.req("V1-MGR-06")
def test_the_signed_in_test_client_uses_the_token(tmp_path):
    app = _app(tmp_path)
    assert signed_in(app).get("/api/v1/install/state").status_code == 200


@pytest.mark.req("V1-MGR-06")
def test_the_sign_in_screen_says_what_the_catalogue_says():
    from pathlib import Path

    from manager.errors import catalogue

    frontend = Path(__file__).resolve().parents[2] / "frontend" / "src"
    page = (frontend / "routes" / "signin" / "+page.svelte").read_text(encoding="utf-8")
    entry = catalogue()["AUTH_CODE_INVALID"]
    assert entry.message in page
    for item in entry.check:
        assert item in page
    commands = (frontend / "lib" / "session.svelte.js").read_text(encoding="utf-8")
    for command in ("python -m manager signin-link", "/app/artisanhub-manager signin-link"):
        assert f"docker exec artisanhub-manager {command}" in commands


@pytest.mark.req("V1-MGR-06")
def test_the_link_carries_the_machines_address_when_the_start_command_passes_it(tmp_path, capsys):
    """B2: with AHI_HOST_ADDRESS from the documented start command, the logged link opens as printed."""
    installer, *_ = make_installer(tmp_path)
    settings = Settings(
        bind="127.0.0.1",
        port=18367,
        data_dir=tmp_path / "data",
        host_address="192.0.2.20",
        resume_apply=False,
        backup_schedule=False,
    )
    with TestClient(create_app(settings, installer)):
        pass
    out = capsys.readouterr().out
    line = re.compile(
        r"Sign in to the installer: open http://192\.0\.2\.20:18367/manage/signin#([\w-]{40,}) "
    )
    found = line.findall(out)
    assert len(found) == 1, out
    assert "<this machine>" not in out


@pytest.mark.req("V1-MGR-07")
def test_signin_link_uses_the_address_too(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AHI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AHI_HOST_ADDRESS", "192.0.2.20 198.51.100.5 2001:db8::1")
    assert entry.main(["signin-link"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Sign in to the installer: open http://192.0.2.20:18367/manage/signin#")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("192.0.2.20", "192.0.2.20"),
        ("192.0.2.20 198.51.100.5 2001:db8::1\n", "192.0.2.20"),
        ("2001:db8::1", "[2001:db8::1]"),
        ("[2001:db8::1]", "[2001:db8::1]"),
        ("beta.lan.example", "beta.lan.example"),
        ("", None),
        ("   ", None),
        ("evil.example/path", None),
        ("host<script>", None),
        ("-leading-dash", None),
    ],
)
def test_only_a_plain_host_name_or_address_goes_into_the_link(value, expected):
    assert _host_address(value) == expected


def test_without_an_address_the_link_still_says_to_fill_it_in():
    assert "http://<this machine>:18367/manage/signin#abc " in link_line("abc", 18367)
    assert link_line("abc", 18367, "192.0.2.20").startswith(
        "Sign in to the installer: open http://192.0.2.20:18367/"
    )


@pytest.mark.req("V1-MGR-06")
def test_only_the_newest_link_signs_in(tmp_path, capsys):
    """B4: every start while no browser is signed in, and every signin-link, prints a new link. The older ones
    stop working, so links left in an old log or a snapshot rolled back to sign nobody in."""
    app = _app(tmp_path)
    signin = app.state.signin
    with TestClient(app):
        pass
    first = _code(capsys.readouterr().out)
    with TestClient(app):
        pass
    second = _code(capsys.readouterr().out)
    third = signin.new_code()
    assert len({first, second, third}) == 3
    browser = TestClient(app)
    for old in (first, second):
        _error(_sign_in(browser, old), 401, "AUTH_CODE_INVALID")
    assert _sign_in(browser, third).status_code == 200


@pytest.mark.req("V1-MGR-06")
def test_a_new_link_leaves_browsers_already_signed_in_alone(tmp_path):
    app = _app(tmp_path)
    signin = app.state.signin
    browser = TestClient(app)
    assert _sign_in(browser, signin.new_code()).status_code == 200
    signin.new_code()
    assert browser.get("/api/v1/install/state").status_code == 200

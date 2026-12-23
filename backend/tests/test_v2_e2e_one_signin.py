"""v2 end to end: one sign-in for the whole installation (V2-SIGN-05), with limits of seconds, not hours.

A managed install with the hub, the farm, the model library and Laser Crafting, on real Docker. Then, from
outside, through the proxy: someone who is not signed in gets nothing anywhere, whatever headers they send;
signing in once opens every app; a page that keeps asking by itself does not keep the sign-in alive, and every
app closes at the same moment; someone who is there keeps it until the total is over; signing out in the hub
closes every app; and neither cookie opens the hub without the other. The farm's and the hub's keys work
throughout.

Then new values for what the hub's container held (V2-SEC-01), as an installation from before gets them: the
apply finishes, the engine is not restarted, the hub still reads the farm key it stores, and nothing signed in
before is. Everything is labelled with this run's install ID and removed afterwards.
"""

import json
import socket
import ssl
import time

import docker
import httpx
import pytest

from manager import authelia
from manager import components as comp
from manager import license as lic
from manager.apply.engine import container_name, teardown
from manager.config import Settings
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.main import create_app
from tests.support import signin
from tests.support.api import signed_in
from tests.support.records import attach
from tests.support.signin import choose_password, sign_in
from tests.support.v1 import LOGIN, with_login

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
PASSWORD = "Owner-chooses-this-9!"
IDLE, TOTAL = 20, 45
NEED = ComponentChoice(choice="need")
PAGE = {"Accept": "text/html", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
# As a page asks by itself.
ASKS = {"Accept": "application/json", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"}
# One thing in every app that only someone signed in gets.
PLACES = ("/api/me", "/apps/farm/api/me", "/apps/farm/app", "/apps/models/", "/apps/laser/")
UPGRADE = {
    "Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13",
    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
}  # fmt: skip


def _open(client: httpx.Client, hub: str, headers=ASKS) -> dict[str, bool]:
    return {place: client.get(hub + place, headers=headers).status_code == 200 for place in PLACES}


def _all(value: bool) -> dict[str, bool]:
    return {place: value for place in PLACES}


@pytest.mark.req("V2-SIGN-05", "V2-SEC-01")
def test_every_app_opens_and_closes_with_the_one_sign_in(
    docker_driver, e2e_install_id, tmp_path, monkeypatch
):
    monkeypatch.setattr(authelia, "SESSION_IDLE", f"{IDLE}s")
    monkeypatch.setattr(authelia, "SESSION_TOTAL", f"{TOTAL}s")
    # One product: nobody is asked to allow the hub to know who they are.
    monkeypatch.setattr(
        signin, "_consent", lambda _client, page: pytest.fail(f"a page asks to allow: {page}")
    )
    data = tmp_path / "data"
    data.mkdir()
    installer = Installer(
        Settings(bind="127.0.0.1", port=18367, data_dir=data, self_container=ME, resume_apply=False),
        driver_factory=lambda: docker_driver,
        name_taken=lambda name: False,
        apply_overrides={"wait_seconds": 420},
    )
    state = installer.load()
    state.install_id = e2e_install_id
    installer.save(state)
    attach(installer)
    installer.accept_license(lic.LICENSE_VERSION, "test")
    try:
        with_login(installer)
        installer.preflight(None)
        installer.answer_access(False, f"hub.{e2e_install_id}.example.test", "Test workshop")
        installer.continue_preflight()
        need = dict.fromkeys(("database", "spoolman", "proxy", "openprinthq"), NEED)
        installer.answer_components(need, ["laser"])
        view = installer.start_apply(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
        plan = installer.load().plan
        hub = f"https://{plan.hostnames['hub']}"
        farm = comp.ophq_public_url(plan)
        trusting = ssl.create_default_context(cadata=installer.ca_certificate())
        api = signed_in(create_app(installer.settings, installer))
        link = api.post("/api/v1/install/auth/password-link").json()["link"]
        choose_password(link, PASSWORD, trusting)

        def fresh() -> httpx.Client:
            client = sign_in(hub, LOGIN["username"], PASSWORD, trusting)
            assert _open(client, hub, PAGE) == _all(True)
            return client

        def keys_work() -> None:
            secrets = installer.store.load_secrets()
            with httpx.Client(verify=trusting, timeout=30) as program:
                for url, ref in (
                    (farm + "/api/me", comp.OPHQ_API_KEY),
                    (hub + "/api/stats", comp.HUB_API_KEY),
                ):
                    got = program.get(url, headers={"Authorization": f"Bearer {secrets.get(ref)}"})
                    assert got.status_code == 200, (url, got.status_code, got.text[:300])

        # A stranger, and one who says they are someone.
        claims = {
            "Remote-User": LOGIN["username"], "Remote-Groups": "hub-admins,openprinthq-owners",
            "Remote-Email": LOGIN["email"], "X-authentik-email": LOGIN["email"],
            "X-authentik-username": LOGIN["username"], "X-authentik-groups": "openprinthq-owners",
            "X-ophq-gateway": "x", "X-Ahi-Manage": "x", "Remote-Session-Since": str(int(time.time())),
        }  # fmt: skip
        with httpx.Client(verify=trusting, follow_redirects=False, timeout=30) as stranger:
            for extra in ({}, claims, UPGRADE):
                assert _open(stranger, hub, {**PAGE, **extra}) == _all(False), extra
                for place in ("/", "/devices", "/manage/", "/apps/farm/api/cameras"):
                    got = stranger.get(hub + place, headers={**PAGE, **extra})
                    # The hub has no websockets, so it refuses one outright.
                    refused = (302, 307, 403) if extra is UPGRADE else (302, 307)
                    assert got.status_code in refused and "<script" not in got.text, (place, extra)
            assert stranger.get(hub + "/auth/session").json() == {"signed_in": False}
            guard = stranger.get(hub + "/session-guard.js")
            assert guard.status_code == 200 and "javascript" in guard.headers["content-type"]

        # Nobody there: the pages ask by themselves all along, and everything closes together.
        client = fresh()
        began = time.monotonic()
        for place in ("/apps/farm/app", "/apps/models/", "/apps/laser/"):
            assert "/session-guard.js" in client.get(hub + place, headers=ASKS).text, place
        for place in ("/api/me", "/apps/farm/api/me", "/apps/models/"):
            assert client.get(hub + place, headers=ASKS).headers["cache-control"] == "no-store", place
        left = client.get(hub + "/auth/session").json()
        assert left["signed_in"] and 0 < left["idle_in"] <= IDLE and left["ends_in"] <= TOTAL, left
        while time.monotonic() - began < IDLE - 4:
            assert _open(client, hub) == _all(True), time.monotonic() - began
            time.sleep(3)
        time.sleep(IDLE + 4 - (time.monotonic() - began))
        assert _open(client, hub) == _all(False)
        assert client.get(hub + "/auth/session").json() == {"signed_in": False}
        keys_work()

        # Someone there, to the end of the total and no further.
        client = fresh()
        began = time.monotonic()
        while time.monotonic() - began < TOTAL - 6:
            said = client.post(hub + "/auth/activity")
            assert said.status_code == 200 and said.json()["signed_in"], said.text
            time.sleep(4)
        assert _open(client, hub) == _all(True)
        time.sleep(max(0, TOTAL + 2 - (time.monotonic() - began)))
        client.post(hub + "/auth/activity")
        assert _open(client, hub) == _all(False)

        # Neither cookie opens the hub alone, and signing out in the hub closes everything.
        client = fresh()
        cookies = {c.name: c.value for c in client.cookies.jar}
        with httpx.Client(verify=trusting, follow_redirects=False, timeout=30) as other:
            for name in ("ahub", "artisanhub_session"):
                got = other.get(hub + "/api/me", headers={**ASKS, "Cookie": f"{name}={cookies[name]}"})
                assert got.status_code == 401, name
        assert client.get(hub + "/auth/logout").headers["location"].startswith(f"{hub}/authelia/")
        with httpx.Client(verify=trusting, follow_redirects=False, timeout=30) as copied:
            copied.headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
            assert _open(copied, hub) == _all(False), "the session is over, not only this browser's cookies"
        keys_work()

        # V2-SEC-01: an installation from before the hole was closed.
        engine = docker.from_env().containers.get(container_name(plan, "openprinthq", comp.OPHQ_ENGINE_HOST))
        started = engine.attrs["State"]["StartedAt"]
        client = fresh()
        secrets = installer.store.load_secrets()
        before = secrets.to_dict()
        secrets.discard(comp.ROTATED)
        installer.store.save_secrets(secrets)
        view = installer.apply_update(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
        after = installer.store.load_secrets().to_dict()
        assert {k for k in before if after[k] != before[k]} >= {
            comp.HUB_SESSION_SECRET, comp.DATABASE_PASSWORD, comp.AUTH_SESSIONS_PASSWORD,
            comp.OPHQ_GATEWAY_SECRET,
        }  # fmt: skip
        engine.reload()
        assert engine.attrs["State"]["StartedAt"] == started, "the engine kept running"
        assert _open(client, hub) == _all(False)
        keys_work()
        client = fresh()
        tested = client.post(hub + "/api/connections/openprinthq/test")
        assert tested.status_code == 200 and tested.json()["last_test_ok"], tested.text[:300]
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))

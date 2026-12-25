"""v2 end to end: a computer with OpenPrintHQ for the desktop, connected once, stays signed in (V2-SIGN-05).

A managed install on real Docker, with a sign-in that is over within seconds. Somebody signs in and allows a
computer; from then on the app's own window is signed in with the app's key alone, through the proxy and as
often as it asks, long after the person's own sign-in is over. Nobody outside may ask Authelia for such a
session. Under Devices it is over at once. Everything is labelled with this run's install ID and removed
afterwards.
"""

import hashlib
import json
import secrets
import socket
import ssl
import time

import httpx
import pytest

from manager import authelia
from manager import license as lic
from manager.apply.engine import teardown
from manager.config import Settings
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.main import create_app
from tests.support.api import signed_in
from tests.support.records import attach
from tests.support.signin import choose_password, sign_in
from tests.support.v1 import LOGIN, with_login

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
PASSWORD = f"Owner-{secrets.token_hex(8)}-9!"
IDLE, TOTAL = 12, 25
NEED = ComponentChoice(choice="need")
PAGE = {"Accept": "text/html", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
DESKTOP = "/api/mobile/v1/desktop"
COMPUTER = "/authelia/api/openprinthq/computer"


@pytest.mark.req("V2-SIGN-05")
def test_a_connected_computer_stays_signed_in_until_it_is_disconnected(
    docker_driver, e2e_install_id, tmp_path, monkeypatch
):
    monkeypatch.setattr(authelia, "SESSION_IDLE", f"{IDLE}s")
    monkeypatch.setattr(authelia, "SESSION_TOTAL", f"{TOTAL}s")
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
        installer.answer_components(dict.fromkeys(("database", "spoolman", "proxy"), NEED))
        view = installer.start_apply(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
        hub = f"https://{installer.load().plan.hostnames['hub']}"
        trusting = ssl.create_default_context(cadata=installer.ca_certificate())
        api = signed_in(create_app(installer.settings, installer))
        choose_password(api.post("/api/v1/install/auth/password-link").json()["link"], PASSWORD, trusting)

        verifier = secrets.token_hex(32)
        app = httpx.Client(base_url=hub, verify=trusting, timeout=30)
        app.headers["X-Hub-Instance"] = "app-" + secrets.token_hex(12)
        start = app.post(
            f"{DESKTOP}/signin/start",
            json={
                "computer": "Test Mac",
                "system": "macOS",
                "version": "0.1.1",
                "challenge": hashlib.sha256(verifier.encode()).hexdigest(),
            },
        )
        assert start.status_code == 200, start.text
        ident = start.json()["request"]
        # A browser that has used a few desktops sends far more cookies than Authelia's own limit of 4 KB.
        cookies = {"Cookie": "a=" + "x" * 9000}
        crowded = httpx.get(f"{hub}/authelia/", verify=trusting, timeout=30, headers=cookies)
        assert crowded.status_code == 200, crowded.text[:300]
        person = sign_in(hub, LOGIN["username"], PASSWORD, trusting)
        said = person.post(f"{hub}{DESKTOP}/signin/{ident}", json={"allow": True})
        assert said.status_code == 200, said.text
        got = app.post(f"{DESKTOP}/signin/poll", json={"request": ident, "verifier": verifier}).json()
        assert got["state"] == "ready", got
        app.headers["Authorization"] = f"Bearer {got['key']}"
        assert app.get(DESKTOP).json()["pages"] is True

        def window() -> httpx.Client:
            """The app's own window, opened with nothing in it."""
            page = httpx.Client(base_url=hub, verify=trusting, follow_redirects=False, timeout=30)
            assert page.get("/devices", headers=PAGE).status_code in (302, 307)
            asked = app.post(f"{DESKTOP}/web")
            assert asked.status_code == 200, asked.text
            ticket = asked.json()["path"] + "&next=/devices"
            first = page.get(ticket, headers=PAGE)
            assert first.is_redirect and first.headers["location"].endswith("/devices"), first.text[:300]
            assert page.get("/devices", headers=PAGE).status_code == 200
            assert page.get("/api/me").json()["user"], "signed in as the person"
            with httpx.Client(base_url=hub, verify=trusting, follow_redirects=False, timeout=30) as other:
                other.get(ticket, headers=PAGE)
                assert other.get("/api/me").status_code == 401, "an address works once"
            return page

        first = window()
        time.sleep(TOTAL + 4)
        assert person.get(hub + "/api/me").status_code == 401, "the person's own sign-in is over"
        second = window()
        assert first.get("/api/me").status_code == 401, "one at a time for a computer"

        # Only the hub asks Authelia for these, and never through the proxy.
        fresh = sign_in(hub, LOGIN["username"], PASSWORD, trusting)
        for client in (fresh, second):
            for path in (COMPUTER, COMPUTER + "/session"):
                assert client.post(hub + path, json={"grant": "x"}).status_code in (403, 404), path

        computers = fresh.get(f"{hub}{DESKTOP}/computers").json()["computers"]
        mine = [c for c in computers if c["name"] == "Test Mac"]
        assert len(mine) == 1 and mine[0]["expires_at"] is None
        assert fresh.delete(f"{hub}{DESKTOP}/computers/{mine[0]['id']}").status_code == 200
        assert second.get("/api/me").status_code == 401, "its window is closed at once"
        assert app.post(f"{DESKTOP}/web").status_code == 401 and app.get(DESKTOP).status_code == 401
        assert fresh.get(hub + "/api/me").status_code == 200, "and nobody else's"
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))

"""v1 end to end: the owner path with the Authelia and LLDAP the installer runs (V1-AUTH-06, round 29).

The installer makes the owner's login in LLDAP without a password. After a managed install, the owner asks
the installer for a one-time link, which the hub makes, chooses the password on the hub's own page, and signs
in to the hub as owner through Authelia and the real OpenID Connect flow. The installer never sees the
password. Everything is labelled with this run's install ID and removed afterwards.
"""

import json
import socket
import ssl

import httpx
import pytest

from manager import license as lic
from manager.apply.engine import teardown
from manager.config import Settings
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.main import create_app
from manager.plan import Farm
from tests.support.api import signed_in
from tests.support.records import attach
from tests.support.signin import choose_password, sign_in

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
PASSWORD = "Owner-chooses-this-1!"


def _step(view, step_id):
    return next(s for s in view["steps"] if s["id"] == step_id)


@pytest.mark.req("V1-AUTH-06", "V1-AUTH-04", "V1-AUTH-02", "V2-SIGN-01", "V2-SIGN-02", "V2-SIGN-04")
def test_the_owner_chooses_the_password_from_a_one_time_link_and_signs_in_to_the_hub(
    docker_driver, e2e_install_id, tmp_path
):
    data = tmp_path / "data"
    data.mkdir()
    installer = Installer(
        Settings(bind="127.0.0.1", port=18367, data_dir=data, self_container=ME, resume_apply=False),
        driver_factory=lambda: docker_driver,
        apply_overrides={"wait_seconds": 300},
    )
    state = installer.load()
    state.install_id = e2e_install_id
    installer.save(state)
    attach(installer)  # a stand-in record service (B19)
    installer.accept_license(lic.LICENSE_VERSION, "test")  # B9: the agreement comes first
    try:
        installer.preflight(None)
        installer.continue_preflight()
        installer.answer_farm(Farm.OPENPRINTHQ, "Owner workshop")
        installer.answer_access(False, f"hub.{e2e_install_id}.example.test")
        installer.answer_components(
            {
                "database": ComponentChoice(choice="need"),
                "spoolman": ComponentChoice(choice="need"),
                "proxy": ComponentChoice(choice="need"),
            }
        )
        view = installer.start_apply(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
        plan = installer.load().plan
        step = _step(view, "auth.signin")
        assert step["action"]["path"] == "auth/password-link"
        assert step["act"]["link"] == f"https://{plan.hostnames['hub']}/"
        assert step["result"]["status"] != "passed"

        # The owner presses the button: the screen posts to the install API and opens the link it gets.
        api = signed_in(create_app(installer.settings, installer))
        answer = api.post(f"/api/v1/install/{step['action']['path']}")
        assert answer.status_code == 200, answer.text[:300]
        body = answer.json()
        assert body["expires_in_minutes"] == 30
        link = body["link"]
        assert link.startswith(f"https://{plan.hostnames['hub']}/account/password/")
        stored = [p.name for p in data.rglob("*") if p.is_file() and link.encode() in p.read_bytes()]
        assert stored == []

        trusting = ssl.create_default_context(cadata=installer.ca_certificate())
        assert choose_password(link, PASSWORD, trusting) == "/auth/login"
        # The link works once.
        with httpx.Client(verify=trusting, timeout=30) as http:
            assert http.get(link).status_code == 410

        hub = f"https://{plan.hostnames['hub']}"
        # The sign-in page people are sent to is ArtisanHub's (V2-SIGN-01), and it names the installation
        # (V2-SIGN-02).
        with httpx.Client(verify=trusting, timeout=30) as http:
            page = http.get(f"{hub}/authelia/")
            assert page.status_code == 200 and 'content="ArtisanHub sign-in"' in page.text, page.text[:300]
            named = http.get(f"{hub}/authelia/locales/en/install.json")
            assert named.status_code == 200 and named.json() == {"name": "Owner workshop"}, named.text[:200]
            # "Forgot your password?" opens the hub's reset page (V2-SIGN-04); Authelia has none of its own.
            custom = f'data-resetpasswordcustomurl="{hub}/account/password"'
            assert custom in page.text, page.text[:600]
            own = http.post(f"{hub}/authelia/api/reset-password/identity/start", json={"username": "owner"})
            assert own.status_code in (404, 405), own.status_code
            reset = http.get(f"{hub}/account/password")
            assert reset.status_code == 200 and "Reset your password" in reset.text, reset.text[:300]
        session = sign_in(hub, "owner", PASSWORD, trusting)
        me = session.get(f"{hub}/api/me").json()
        assert me["user"]["username"] == "owner" and me["team"]["role"] == "owner", me
        result = _step(installer.verify_step("auth.signin", {}), "auth.signin")["result"]
        assert result["status"] == "passed", result
        # The same button works again, for an owner who forgot the password.
        again = api.post("/api/v1/install/auth/password-link")
        assert again.status_code == 200 and again.json()["link"] != link
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))

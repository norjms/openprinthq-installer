"""v1 end to end: the owner path with the Authelia and LLDAP the installer runs (V1-AUTH-06, round 29,
V2-OWNER-01).

The person names their login before the install, password included; the installer makes it in LLDAP with that
password, so after a managed install they sign in to the hub as themselves through Authelia and the real
OpenID Connect flow, and become its owner. The installer keeps the password nowhere afterwards. A forgotten
password is chosen again from a one-time link the hub makes, which the installer hands back and keeps nowhere.
Everything is labelled with this run's install ID and removed afterwards.
"""

import json
import re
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
from tests.support.api import signed_in
from tests.support.records import attach
from tests.support.signin import choose_password, sign_in

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
PASSWORD = "Owner-chooses-this-1!"
NEW_PASSWORD = "And-later-this-one-2!"
LOGIN = {
    "username": "ada",
    "name": "Ada Lovelace",
    "email": "ada@workshop.example",
    "password": PASSWORD,
    "password_again": PASSWORD,
}


def _step(view, step_id):
    return next(s for s in view["steps"] if s["id"] == step_id)


@pytest.mark.req(
    "V1-AUTH-06", "V1-AUTH-04", "V1-AUTH-02", "V2-SIGN-01", "V2-SIGN-02", "V2-SIGN-04", "V2-OWNER-01"
)
def test_the_person_signs_in_with_the_login_they_chose_before_the_install_and_can_reset_it(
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
        installer.answer_access(False, f"hub.{e2e_install_id}.example.test", "Owner workshop")
        installer.continue_preflight()
        installer.answer_components(
            {
                "database": ComponentChoice(choice="need"),
                "spoolman": ComponentChoice(choice="need"),
                "proxy": ComponentChoice(choice="need"),
            }
        )
        installer.verify_step("owner.account", dict(LOGIN))
        installer.defer_step("backup.setup")
        view = installer.start_apply(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
        plan = installer.load().plan
        step = _step(view, "auth.signin")
        assert step["action"]["path"] == "auth/password-link" and "sign in as ada" in step["explain"]
        assert step["act"]["link"] == f"https://{plan.hostnames['hub']}/"
        assert step["result"]["status"] != "passed"
        # The password is kept nowhere once the install is done.
        assert not [p for p in data.rglob("*") if p.is_file() and PASSWORD.encode() in p.read_bytes()]
        assert not installer.store.load_secrets().has("secret:owner.account.password")

        trusting = ssl.create_default_context(cadata=installer.ca_certificate())
        hub = f"https://{plan.hostnames['hub']}"
        # Straight away, with the password given before the install: the first admin in becomes the owner.
        session = sign_in(hub, "ada", PASSWORD, trusting)
        me = session.get(f"{hub}/api/me").json()
        assert me["user"]["username"] == "ada" and me["team"]["role"] == "owner", me
        result = _step(installer.verify_step("auth.signin", {}), "auth.signin")["result"]
        assert result["status"] == "passed", result

        # Forgot it: the person presses the button, the screen posts to the install API and opens the link.
        api = signed_in(create_app(installer.settings, installer))
        answer = api.post(f"/api/v1/install/{step['action']['path']}")
        assert answer.status_code == 200, answer.text[:300]
        body = answer.json()
        assert body["expires_in_minutes"] == 30
        link = body["link"]
        assert link.startswith(f"https://{plan.hostnames['hub']}/account/password/")
        stored = [p.name for p in data.rglob("*") if p.is_file() and link.encode() in p.read_bytes()]
        assert stored == []

        # Everywhere it was signed in ends with the old password, so the way on is through signing out.
        assert choose_password(link, NEW_PASSWORD, trusting) == "/auth/logout"
        # The link works once.
        with httpx.Client(verify=trusting, timeout=30) as http:
            assert http.get(link).status_code == 410

        # The sign-in page people are sent to is OpenPrintHQ's (V2-SIGN-01), and it names the installation
        # (V2-SIGN-02).
        with httpx.Client(verify=trusting, timeout=30) as http:
            page = http.get(f"{hub}/authelia/")
            # The pinned portal may still be the one built before the rename, until the pins move (phase 4).
            title = re.search(r'content="(OpenPrintHQ|' + "Artisan" + 'Hub) sign-in"', page.text)
            assert page.status_code == 200 and title, page.text[:300]
            named = http.get(f"{hub}/authelia/locales/en/install.json")
            assert named.status_code == 200 and named.json() == {"name": "Owner workshop"}, named.text[:200]
            # "Forgot your password?" opens the hub's reset page (V2-SIGN-04); Authelia has none of its own.
            custom = f'data-resetpasswordcustomurl="{hub}/account/password"'
            assert custom in page.text, page.text[:600]
            own = http.post(f"{hub}/authelia/api/reset-password/identity/start", json={"username": "ada"})
            assert own.status_code in (404, 405), own.status_code
            reset = http.get(f"{hub}/account/password")
            assert reset.status_code == 200 and "Reset your password" in reset.text, reset.text[:300]
        session = sign_in(hub, "ada", NEW_PASSWORD, trusting)
        me = session.get(f"{hub}/api/me").json()
        assert me["user"]["username"] == "ada" and me["team"]["role"] == "owner", me
        # The same button works again.
        again = api.post("/api/v1/install/auth/password-link")
        assert again.status_code == 200 and again.json()["link"] != link
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))

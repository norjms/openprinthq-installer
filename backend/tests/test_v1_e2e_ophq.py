"""v1 end to end: ArtisanHub Farm installed as the farm at /farm of the hub's name (decisions 121 to 124 and
128 to 131, V1-OPHQ-02 to 04).

A managed install with OpenPrintHQ, Authelia and LLDAP, the proxy, Postgres and Spoolman, on real Docker.
Then, from outside, through the proxy: a person who has not signed in is sent to Authelia; identity headers a
client sends itself are not believed; the hub's key works on its own; and the owner signs in through
forward-auth and is OpenPrintHQ's owner. Everything is labelled with this run's install ID and removed
afterwards.
"""

import json
import socket
import ssl

import httpx
import pytest

from manager import components as comp
from manager import license as lic
from manager.apply.engine import teardown
from manager.config import Settings
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.main import create_app
from manager.plan import Farm
from tests.support.api import signed_in
from tests.support.records import attach
from tests.support.signin import choose_password, sign_in_forward
from tests.support.v1 import LOGIN, with_login

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
PASSWORD = "Owner-chooses-this-2!"


@pytest.mark.req("V1-OPHQ-02", "V1-OPHQ-03", "V1-OPHQ-04")
def test_openprinthq_installed_as_the_farm_signs_people_in_through_authelia(
    docker_driver, e2e_install_id, tmp_path
):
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
    attach(installer)  # a stand-in record service (B19)
    installer.accept_license(lic.LICENSE_VERSION, "test")  # B9: the agreement comes first
    try:
        with_login(installer)
        installer.preflight(None)
        installer.continue_preflight()
        installer.answer_farm(Farm.OPENPRINTHQ)
        installer.answer_access(False, f"hub.{e2e_install_id}.example.test", "Test workshop")
        installer.answer_components(
            {
                "database": ComponentChoice(choice="need"),
                "spoolman": ComponentChoice(choice="need"),
                "proxy": ComponentChoice(choice="need"),
                "openprinthq": ComponentChoice(choice="need"),
            }
        )
        view = installer.start_apply(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
        plan = installer.load().plan
        farm = comp.ophq_public_url(plan)
        hub_url = f"https://{plan.hostnames['hub']}"
        trusting = ssl.create_default_context(cadata=installer.ca_certificate())
        key = installer.store.load_secrets().get(comp.OPHQ_API_KEY)

        with httpx.Client(verify=trusting, follow_redirects=False, timeout=30) as http:
            # Not signed in: sent to Authelia's sign-in page, page and API alike.
            for path in ("/", "/api/me"):
                answer = http.get(farm + path)
                assert answer.status_code == 302, (path, answer.status_code)
                assert answer.headers["location"].startswith(f"{hub_url}/authelia/?rd="), path
            # The farm's path without its slash, and the hub, which is not behind forward-auth, beside it.
            bare = http.get(farm)
            assert bare.status_code == 301 and bare.headers["location"] == "/apps/farm/", bare.headers
            assert http.get(hub_url + "/healthz").status_code == 200
            # Identity a client sends itself is not believed.
            owner = LOGIN["email"]
            forged = http.get(farm + "/api/me", headers={"X-authentik-email": owner})
            assert forged.status_code == 302
            # The hub's key works on its own, and only on the API.
            bearer = {"Authorization": f"Bearer {key}"}
            me = http.get(farm + "/api/me", headers=bearer)
            assert me.status_code == 200, me.text[:300]
            assert me.json().get("apiKey", {}).get("scope") == "control", me.text[:300]
            printers = http.get(farm + "/api/engine/api/v1/printers/", headers=bearer)
            assert printers.status_code == 200 and printers.json() == []
            assert http.get(farm + "/api/internal/x", headers=bearer).status_code == 404

        # The person's own login (V2-OWNER-01), with a new password from the forgot-password link, signs in to
        # OpenPrintHQ through forward-auth, and owns it.
        api = signed_in(create_app(installer.settings, installer))
        answer = api.post("/api/v1/install/auth/password-link")
        assert answer.status_code == 200, answer.text[:300]
        link = answer.json()["link"]
        choose_password(link, PASSWORD, trusting)
        session = sign_in_forward(farm, LOGIN["username"], PASSWORD, trusting)
        me = session.get(farm + "/api/me")
        assert me.status_code == 200, me.text[:300]
        body = me.json()
        assert body.get("email") == LOGIN["email"] and body.get("isOwner") is True, body

        # The camera list answers through the router with the hub's key, as the hub reads it.
        cams = httpx.get(farm + "/api/cameras", headers={"Authorization": f"Bearer {key}"}, verify=trusting)
        assert cams.status_code == 200 and cams.json() == {"streams": []}
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))

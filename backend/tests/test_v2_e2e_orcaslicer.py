"""v2 end to end: the OrcaSlicer desktop and the farm's slicer, at one OrcaSlicer version (V2-ORCA).

A managed install with ArtisanHub Farm and the OrcaSlicer desktop, on real Docker. Then, from outside, through
the proxy: a person who has not signed in is sent to Authelia before the desktop; the owner signs in and the
desktop answers at /apps/orcaslicer; someone who may use the hub but was not given the desktop is sent to
the "no access" page, gets in once the hub's owner turns it on for them on People (the hub's API), and is
refused again once it is turned off (V2-ORCA-05); the farm's Slice tab reports the slicing service's
OrcaSlicer version and the desktop's address; and a print-host key made there is taken by the farm's
OctoPrint-compatible print host.
Everything is labelled with this run's install ID and removed afterwards.
"""

import json
import socket
import ssl
from urllib.parse import urljoin

import httpx
import pytest

from manager import authelia
from manager import components as comp
from manager import license as lic
from manager.apply.engine import teardown
from manager.apply.runner import directory_client
from manager.config import Settings
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.main import create_app
from manager.plan import Farm
from tests.support.api import signed_in
from tests.support.records import attach
from tests.support.signin import (
    choose_password,
    create_person,
    sign_in,
    sign_in_forward,
    sign_in_refused,
)

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
PASSWORD = "Owner-chooses-this-3!"
MAKER = "maker"
MAKER_PASSWORD = "Maker-chooses-this-4!"
DENIED = "/authelia/denied?app=OrcaSlicer"
NEED = ComponentChoice(choice="need")


@pytest.mark.req("V2-ORCA-02", "V2-ORCA-03", "V2-ORCA-05")
def test_the_desktop_is_behind_authelia_and_the_farm_slices_with_the_same_orcaslicer(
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
    installer.accept_license(lic.LICENSE_VERSION, "test")
    try:
        installer.preflight(None)
        installer.continue_preflight()
        installer.answer_farm(Farm.OPENPRINTHQ, "Slicing workshop")
        installer.answer_access(False, f"hub.{e2e_install_id}.example.test")
        installer.answer_components(
            {"database": NEED, "spoolman": NEED, "proxy": NEED, "openprinthq": NEED, "orcaslicer": NEED}
        )
        view = installer.start_apply(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
        plan = installer.load().plan
        hub_url = f"https://{plan.hostnames['hub']}"
        desktop = comp.orcaslicer_public_url(plan)
        farm = comp.ophq_public_url(plan)
        trusting = ssl.create_default_context(cadata=installer.ca_certificate())

        with httpx.Client(verify=trusting, follow_redirects=False, timeout=30) as http:
            # Not signed in: Caddy asks Authelia, which sends a browser to its sign-in page.
            answer = http.get(desktop + "/", headers={"Accept": "text/html"})
            assert answer.status_code == 302, answer.status_code
            assert answer.headers["location"].startswith(f"{hub_url}/authelia/?rd="), answer.headers
            # Identity a client sends itself is not believed.
            forged = http.get(desktop + "/", headers={"Accept": "text/html", "Remote-User": "owner"})
            assert forged.status_code == 302

        # The owner chooses the password and signs in; the desktop answers at its path.
        api = signed_in(create_app(installer.settings, installer))
        link = api.post("/api/v1/install/auth/password-link").json()["link"]
        choose_password(link, PASSWORD, trusting)
        session = sign_in_forward(desktop, "owner", PASSWORD, trusting)
        page = session.get(desktop + "/")
        assert page.status_code == 200 and "<title>" in page.text, page.text[:300]
        # The ArtisanHub page around OrcaSlicer, served under the path it was given (the retheme).
        assert "ahi/ahi-dashboard.css" in page.text, page.text[:600]
        style = session.get(desktop + "/ahi/ahi-dashboard.css")
        assert style.status_code == 200 and "#8fd3ff" in style.text.lower(), style.text[:300]

        # Someone who may use the hub, but was not given the desktop: signed in, and sent to "no access".
        directory = directory_client(installer.store.load_secrets())
        try:
            create_person(directory, MAKER, MAKER_PASSWORD, (authelia.USER_GROUP,))
        finally:
            directory.close()
        refused = sign_in_refused(desktop, MAKER, MAKER_PASSWORD, trusting)
        assert refused.status_code == 302, refused.status_code
        assert urljoin(desktop + "/", refused.headers["location"]) == hub_url + DENIED, refused.headers
        # The hub's owner turns it on for them on People (the hub's API, as the page calls it).
        sign_in(hub_url, MAKER, MAKER_PASSWORD, trusting).close()  # the hub knows them once they sign in
        hub = sign_in(hub_url, "owner", PASSWORD, trusting)
        access = hub.get(hub_url + "/api/platform/apps/orcaslicer").json()
        assert access["available"] is True and access["group"] == authelia.ORCASLICER_GROUP, access
        people = hub.get(hub_url + "/api/platform/users").json()
        maker_id = next(p["id"] for p in people if p["email"] == f"{MAKER}@example.test")
        owner_id = next(p["id"] for p in people if p["platform_admin"])
        assert owner_id in access["allowed"] and maker_id not in access["allowed"]
        switch = f"{hub_url}/api/platform/users/{maker_id}/orcaslicer"
        turned = hub.put(switch, json={"allowed": True})
        assert turned.status_code == 200 and turned.json()["changed"] is True, turned.text[:300]
        allowed = sign_in_forward(desktop, MAKER, MAKER_PASSWORD, trusting)
        page = allowed.get(desktop + "/")
        assert page.status_code == 200 and "<title>" in page.text, page.text[:300]
        allowed.close()
        # And turned off again, they are refused again.
        assert hub.put(switch, json={"allowed": False}).json()["changed"] is True
        again = sign_in_refused(desktop, MAKER, MAKER_PASSWORD, trusting)
        assert again.status_code == 302, again.status_code
        assert urljoin(desktop + "/", again.headers["location"]) == hub_url + DENIED, again.headers
        hub.close()

        # The farm's Slice tab: the slicing service's OrcaSlicer, the desktop, and where it sends plates.
        info = session.get(farm + "/api/slicer/info")
        assert info.status_code == 200, info.text[:300]
        body = info.json()
        assert body["version"] == comp.ORCASLICER_VERSION, body
        assert body["desktop_url"] == desktop + "/", body
        assert body["desktop_print_host"] == comp.ophq_printhost_internal_url(), body

        # A print-host key from the Slice tab is taken by the print host, as OrcaSlicer's connection test is.
        made = session.post(farm + "/api/slicer/printhost-key")
        assert made.status_code == 200, made.text[:300]
        key = made.json()["api_key"]
        version = httpx.get(farm + "/printhost/api/version", headers={"X-Api-Key": key}, verify=trusting)
        assert version.status_code == 200 and "OctoPrint" in version.json().get("text", ""), version.text[
            :300
        ]
        refused = httpx.get(farm + "/printhost/api/version", headers={"X-Api-Key": "nope"}, verify=trusting)
        assert refused.status_code == 401
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))

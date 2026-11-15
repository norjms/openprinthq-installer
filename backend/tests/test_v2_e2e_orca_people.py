"""v2 end to end: OrcaSlicer in the browser, a desktop for each person (V2-ORCA-09, V2-ORCA-10).

A managed install with ArtisanHub Farm and a desktop per person, on real Docker, with this test's container as
the manager (its gate bound on the gate network). From outside, through the proxy: the owner signs in and gets
the "Starting your desktop" page, which starts their own desktop; a login the browser sends is not believed;
a change without the page's header is refused; Riley, given the desktop on People's group, gets a desktop of
their own; each desktop sits alone with the proxy on its own internal network, reaches neither the other
desktop nor the manager's gate, and is refused everything on the hub's name but the print host; each sees only
its own folder of the outbox, which the hub's worker reads whole. An idle desktop stops and keeps its files,
and the owner lists and removes a person's files, which Riley may not. Everything is labelled with this run's
install ID and removed afterwards.
"""

import ipaddress
import json
import socket
import ssl
import time

import docker
import httpx
import pytest

from manager import authelia, desktops
from manager import components as comp
from manager import desktop_mounts as dm
from manager import license as lic
from manager.apply.engine import container_name, teardown
from manager.apply.runner import directory_client
from manager.config import Settings
from manager.driver.base import DESKTOP_LABEL, INSTALL_LABEL
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.main import create_app
from tests.support.api import signed_in
from tests.support.records import attach
from tests.support.signin import choose_password, create_person, sign_in_forward
from tests.support.v1 import LOGIN, with_login
from tests.test_v2_e2e_orcaslicer import _connects, _inside, _status

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
PASSWORD = "Owner-chooses-this-3!"
# The owner's own login, asked before the install (V2-OWNER-01).
OWNER = LOGIN["username"]
RILEY = "riley"
RILEY_PASSWORD = "Riley-chooses-this-5!"
NEED = ComponentChoice(choice="need")
CHANGE = {"X-AHI-Desktop": "1", "Accept": "application/json"}


def _ready(session: httpx.Client, desktop: str, deadline: float = 240) -> dict:
    """Ask for the desktop's state as the page does, until it is ready."""
    end = time.monotonic() + deadline
    state: dict = {}
    while time.monotonic() < end:
        state = session.get(f"{desktop}/_desktop/status", headers={"Accept": "application/json"}).json()
        if state.get("state") == "ready":
            return state
        time.sleep(3)
    raise AssertionError(f"the desktop did not get ready: {state}")


@pytest.mark.req("V2-ORCA-09", "V2-ORCA-10")
def test_each_person_has_a_desktop_of_their_own_behind_authelia_alone(
    docker_driver, e2e_install_id, tmp_path
):
    data = tmp_path / "data"
    data.mkdir()
    settings = Settings(
        bind="127.0.0.1",
        port=18367,
        data_dir=data,
        self_container=ME,
        resume_apply=False,
        desktop_tick_seconds=0,
    )
    installer = Installer(
        settings,
        driver_factory=lambda: docker_driver,
        name_taken=lambda name: False,
        apply_overrides={"wait_seconds": 420},
    )
    state = installer.load()
    state.install_id = e2e_install_id
    installer.save(state)
    attach(installer)
    installer.accept_license(lic.LICENSE_VERSION, "test")
    sessions: list[httpx.Client] = []
    try:
        with_login(installer)
        installer.preflight(None)
        installer.answer_access(False, f"hub.{e2e_install_id}.example.test", "Test workshop")
        installer.continue_preflight()
        view = installer.answer_components(
            {
                "database": NEED,
                "spoolman": NEED,
                "proxy": NEED,
                "openprinthq": NEED,
                "orcaslicer": ComponentChoice(choice="need", orcaslicer_desktops="per-person"),
            }
        )
        assert view["orcaslicer_desktops"]["per_person_allowed"], view["orcaslicer_desktops"]
        view = installer.start_apply(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
        plan = installer.load().plan
        assert comp.per_person(plan)
        assert installer.desktops.gate is not None and installer.desktops.gate.alive(), "the gate is up"
        hub_url = f"https://{plan.hostnames['hub']}"
        desktop = comp.orcaslicer_public_url(plan)
        trusting = ssl.create_default_context(cadata=installer.ca_certificate())
        client = docker.from_env()

        with httpx.Client(verify=trusting, follow_redirects=False, timeout=30) as http:
            # Not signed in: Authelia first, for the desktop and for the gate's calls alike.
            for path in ("/", "/_desktop/status", "/_desktop/page"):
                answer = http.get(desktop + path, headers={"Accept": "text/html", "Remote-User": OWNER})
                assert answer.status_code == 302, (path, answer.status_code)
                assert answer.headers["location"].startswith(f"{hub_url}/authelia/?rd="), answer.headers

        # The owner signs in: no desktop runs yet, so the proxy shows the gate's page.
        api = signed_in(create_app(installer.settings, installer))
        link = api.post("/api/v1/install/auth/password-link").json()["link"]
        choose_password(link, PASSWORD, trusting)
        owner = sign_in_forward(desktop, OWNER, PASSWORD, trusting)
        sessions.append(owner)
        page = owner.get(desktop + "/")
        assert page.status_code == 200 and "Starting your desktop" in page.text, page.text[:300]
        assert "nonce-" in page.headers["content-security-policy"]
        # Nothing starts without the page's header, nor from another site.
        assert owner.post(desktop + "/_desktop/start").status_code == 403
        cross = owner.post(desktop + "/_desktop/start", headers={**CHANGE, "Sec-Fetch-Site": "cross-site"})
        assert cross.status_code == 403
        assert not docker_driver.list_containers({DESKTOP_LABEL: OWNER, INSTALL_LABEL: plan.install_id})
        started = owner.post(desktop + "/_desktop/start", headers=CHANGE)
        assert started.status_code == 200 and started.json()["person"] == OWNER, started.text[:300]
        assert _ready(owner, desktop)["owner"] is True
        page = owner.get(desktop + "/")
        assert page.status_code == 200 and "ahi/ahi-dashboard.css" in page.text, page.text[:600]
        health = owner.get(desktop + "/api/health")
        assert health.status_code == 200 and health.text.strip() == "OK", health.text[:300]

        # Riley may use the desktop (People's group): a desktop of their own, whatever login they claim.
        directory = directory_client(installer.store.load_secrets())
        try:
            create_person(directory, RILEY, RILEY_PASSWORD, (authelia.USER_GROUP, authelia.ORCASLICER_GROUP))
        finally:
            directory.close()
        riley = sign_in_forward(desktop, RILEY, RILEY_PASSWORD, trusting)
        sessions.append(riley)
        forged = riley.post(desktop + "/_desktop/start", headers={**CHANGE, "Remote-User": OWNER})
        assert forged.status_code == 200 and forged.json()["person"] == RILEY, forged.text[:300]
        assert forged.json()["owner"] is False
        _ready(riley, desktop)
        page = riley.get(desktop + "/", headers={"Remote-User": OWNER})
        assert page.status_code == 200 and "ahi/ahi-dashboard.css" in page.text
        # Riley may not stop the owner's desktop, nor see or remove anyone's files.
        assert riley.post(f"{desktop}/_desktop/stop/{OWNER}", headers=CHANGE).status_code == 403
        assert riley.get(desktop + "/_desktop/homes").status_code == 403
        assert riley.delete(f"{desktop}/_desktop/homes/{OWNER}", headers=CHANGE).status_code == 403

        # Each desktop: alone with the proxy and the router on its own internal network.
        boxes = {uid: client.containers.get(desktops.container_name(plan, uid)) for uid in (OWNER, RILEY)}
        caddy_name = container_name(plan, "proxy", comp.CADDY_HOST)
        caddy = client.containers.get(caddy_name)
        pool = comp.orcaslicer_pool(installer.store.load_secrets())
        for uid, box in boxes.items():
            net = desktops.network_name(plan, uid)
            assert set(box.attrs["NetworkSettings"]["Networks"]) == {net}
            attrs = client.networks.get(net).attrs
            assert attrs["Internal"] is True
            members = sorted(m["Name"] for m in (attrs.get("Containers") or {}).values())
            # Beside the proxy, only the desktops' router (V2-ORCA-13) and the Link server (V2-ORCA-14).
            link_server = container_name(plan, "link", comp.LINK_HOST)
            assert members == sorted([box.name, caddy_name, desktops.router_container(plan), link_server]), (
                members
            )
            assert box.attrs["HostConfig"]["RestartPolicy"]["Name"] == "no"
            assert box.attrs["HostConfig"]["Memory"] == desktops.DESKTOP_LIMIT
            assert not box.attrs["HostConfig"].get("PortBindings")
            address = box.attrs["NetworkSettings"]["Networks"][net]["IPAddress"]
            assert ipaddress.ip_address(address) in ipaddress.ip_network(pool)
            # The hub's name is the proxy there.
            caddy.reload()
            caddy_ip = caddy.attrs["NetworkSettings"]["Networks"][net]["IPAddress"]
            _, resolved = _inside(box, f"getent hosts {plan.hostnames['hub']}")
            assert resolved.split()[0] == caddy_ip, resolved
        # Neither reaches the other, the manager's gate, or the internet.
        other_ip = boxes[OWNER].attrs["NetworkSettings"]["Networks"][desktops.network_name(plan, OWNER)][
            "IPAddress"
        ]
        gate_ip = installer.desktops.gate.address
        for host, port in (
            (f"orcaslicer-desk-{OWNER}", comp.ORCASLICER_PORT),
            (other_ip, comp.ORCASLICER_PORT),
            (comp.DESKTOP_GATE_HOST, comp.DESKTOP_GATE_PORT),
            (gate_ip, comp.DESKTOP_GATE_PORT),
        ):
            assert not _connects(boxes[RILEY], host, port), f"{host}:{port} answered Riley's desktop"
        # V2-ORCA-13: but the internet answers, through the router, and the LAN does not.
        for uid in (RILEY, OWNER):
            net = desktops.network_name(plan, uid)
            deadline = time.monotonic() + 120
            while not desktops.ensure_egress(plan, docker_driver, boxes[uid].name, net):
                assert time.monotonic() < deadline, f"{uid}'s desktop was never given its way out"
                time.sleep(2)
        assert _connects(boxes[RILEY], "1.1.1.1", 443), "the internet did not answer Riley's desktop"
        assert _status(boxes[RILEY], "https://example.com/").startswith(("2", "3"))
        lan_router = ".".join(("192", "168", "1", "1"))
        for host, port in (
            (other_ip, comp.ORCASLICER_PORT),
            (gate_ip, comp.DESKTOP_GATE_PORT),
            (lan_router, 80),
        ):
            assert not _connects(boxes[RILEY], host, port), f"{host}:{port} answered Riley's desktop"
        # The proxy refuses it everything on the hub's name but the print host, the desktops included.
        for path in (
            "/",
            "/authelia/",
            "/apps/orcaslicer/",
            "/apps/orcaslicer/_desktop/status",
            "/apps/farm/",
        ):
            assert _status(boxes[RILEY], hub_url + path, "-H 'Remote-User: owner'") == "403", path
        printhost = comp.ophq_printhost_desktop_url(plan)
        assert _status(boxes[RILEY], printhost + "/api/version", "-H 'X-Api-Key: nope'") == "401"

        # Each sees only its own folder of the outbox; the hub's worker reads them all.
        code, _ = _inside(boxes[RILEY], f"echo plate > '{dm.OUTBOX}/riley-test.txt'")
        assert code == 0
        _, owner_sees = _inside(boxes[OWNER], f"ls -A '{dm.OUTBOX}'")
        assert "riley-test.txt" not in owner_sees
        _, mode = _inside(boxes[RILEY], f"stat -c '%u' '{dm.OUTBOX}'")
        assert mode.strip() == comp.ORCASLICER_UID
        worker = client.containers.get(container_name(plan, "hub", "hub-worker"))
        _, people = _inside(worker, f"ls -A {dm.HUB_OUTBOX_PEOPLE}")
        assert {OWNER, RILEY} <= set(people.split()), people

        # Idle: once nobody is connected, a tick removes the desktop and keeps its files (the owner's too:
        # this test holds no connection open to it).
        riley.close()
        sessions.remove(riley)
        installer.desktops.idle_seconds = 0
        name = desktops.container_name(plan, RILEY)
        end = time.monotonic() + 240
        while time.monotonic() < end and docker_driver.inspect(name) is not None:
            installer.desktops.tick()
            time.sleep(5)
        assert docker_driver.inspect(name) is None, "the idle desktop stopped"
        assert desktops.network_name(plan, RILEY) not in {n.name for n in docker_driver.list_networks({})}
        assert RILEY in desktops.homes(plan, docker_driver)

        # The owner lists people's desktop files and removes Riley's.
        installer.desktops.idle_seconds = desktops.IDLE_SECONDS
        rows = owner.get(desktop + "/_desktop/homes").json()
        assert {r["person"]: (r["running"], r["current"]) for r in rows} == {
            OWNER: (False, True),
            RILEY: (False, True),
        }, rows
        assert owner.delete(f"{desktop}/_desktop/homes/{RILEY}").status_code == 403, "the page's header"
        left = owner.delete(f"{desktop}/_desktop/homes/{RILEY}", headers=CHANGE)
        assert left.status_code == 200 and [r["person"] for r in left.json()] == [OWNER]
        assert RILEY not in desktops.homes(plan, docker_driver)
    finally:
        for session in sessions:
            session.close()
        installer.desktops.stop_ticker()
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))

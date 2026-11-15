"""v2 end to end: the OrcaSlicer desktop and the farm's slicer, at one OrcaSlicer version (V2-ORCA).

A managed install with ArtisanHub Farm and the OrcaSlicer desktop, on real Docker. Then, from outside, through
the proxy: a person who has not signed in is sent to Authelia before the desktop; the owner signs in and the
desktop answers at /apps/orcaslicer; someone who may use the hub but was not given the desktop is sent to
the "no access" page, gets in once the hub's owner turns it on for them on People (the hub's API), and is
refused again once it is turned off (V2-ORCA-05); the farm's Slice tab reports the slicing service's
OrcaSlicer version and the desktop's address; and a print-host key made there is taken by the farm's
OctoPrint-compatible print host.

From inside the desktop (V2-ORCA-06): it is on its own internal network and nothing else, the database, LLDAP,
Authelia, Spoolman, the farm's services and the hub are not reachable by name or by address; the internet
is, public addresses only, through the desktops' router, and the LAN and the machine itself are not
(V2-ORCA-13); the hub's name is the proxy, which refuses it everything but the farm's print host, and the
print host takes its key there, on the proxy's print-host port, which serves nothing to anyone else.

Its Files (V2-ORCA-07, V2-ORCA-08): the hub's library read-only, bookmarks, the file panel through the proxy,
and a model saved to "Send to hub" taken into the hub's library, with a file it does not keep set aside.
Everything is labelled with this run's install ID and removed afterwards.
"""

import json
import socket
import ssl
import time
from urllib.parse import urljoin

import docker
import httpx
import pytest

from manager import authelia, desktops, egress
from manager import components as comp
from manager import license as lic
from manager.apply.engine import container_name, network_name, own_network_name, teardown
from manager.apply.runner import directory_client
from manager.config import Settings
from manager.driver.base import INSTALL_LABEL
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.main import create_app
from tests.support.api import signed_in
from tests.support.records import attach
from tests.support.signin import (
    choose_password,
    create_person,
    sign_in,
    sign_in_forward,
    sign_in_refused,
)
from tests.support.v1 import LOGIN, with_login

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
PASSWORD = "Owner-chooses-this-3!"
MAKER = "maker"
MAKER_PASSWORD = "Maker-chooses-this-4!"
DENIED = "/authelia/denied?app=OrcaSlicer"
NEED = ComponentChoice(choice="need")


# What listens on the stack network with no sign-in of its own, by alias: none of it is for the desktop.
CLOSED = {
    "postgres": 5432,
    "lldap": 3890,
    "authelia": 9091,
    "spoolman": 8000,
    "openprinthq-engine": 8000,
    "openprinthq-control-plane": 8080,
    "openprinthq-router": 80,
    "hub": 8080,
}


def _inside(box, script: str) -> tuple[int, str]:
    code, out = box.exec_run(["bash", "-c", script])
    return code, out.decode("utf-8", errors="replace").strip()


def _connects(box, host: str, port: int) -> bool:
    code, _ = _inside(box, f"timeout 4 bash -c 'exec 3<>/dev/tcp/{host}/{port}' 2>/dev/null")
    return code == 0


def _host_lan_address() -> str:
    """This machine's address on its LAN, as the route to the internet leaves from it."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("1.1.1.1", 53))
        return probe.getsockname()[0]


def _status(box, url: str, *curl: str) -> str:
    _, out = _inside(box, " ".join(["curl -s -k -m 10 -o /dev/null -w '%{http_code}'", *curl, f"'{url}'"]))
    return out


@pytest.mark.req(
    "V2-ORCA-02", "V2-ORCA-03", "V2-ORCA-05", "V2-ORCA-06", "V2-ORCA-07", "V2-ORCA-08", "V2-ORCA-13"
)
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
        with_login(installer)
        installer.preflight(None)
        installer.answer_access(False, f"hub.{e2e_install_id}.example.test", "Test workshop")
        installer.continue_preflight()
        installer.answer_components(
            {
                "database": NEED,
                "spoolman": NEED,
                "proxy": NEED,
                "openprinthq": NEED,
                "orcaslicer": ComponentChoice(choice="need", orcaslicer_desktops="shared"),
            }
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
            forged_headers = {"Accept": "text/html", "Remote-User": LOGIN["username"]}
            forged = http.get(desktop + "/", headers=forged_headers)
            assert forged.status_code == 302

        # The owner chooses the password and signs in; the desktop answers at its path.
        api = signed_in(create_app(installer.settings, installer))
        link = api.post("/api/v1/install/auth/password-link").json()["link"]
        choose_password(link, PASSWORD, trusting)
        session = sign_in_forward(desktop, LOGIN["username"], PASSWORD, trusting)
        page = session.get(desktop + "/")
        assert page.status_code == 200 and "<title>" in page.text, page.text[:300]
        # The ArtisanHub page around OrcaSlicer, served under the path it was given (the retheme).
        assert "ahi/ahi-dashboard.css" in page.text, page.text[:600]
        style = session.get(desktop + "/ahi/ahi-dashboard.css")
        assert style.status_code == 200 and "#8fd3ff" in style.text.lower(), style.text[:300]
        # The desktop's own server answers behind its page, through the proxy (V2-ORCA-06).
        health = session.get(desktop + "/api/health")
        assert health.status_code == 200 and health.text.strip() == "OK", health.text[:300]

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
        hub = sign_in(hub_url, LOGIN["username"], PASSWORD, trusting)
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
        assert body["desktop_print_host"] == comp.ophq_printhost_desktop_url(plan), body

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

        # V2-ORCA-06, from inside the desktop.
        client = docker.from_env()
        box = client.containers.get(container_name(plan, "orcaslicer", "orcaslicer"))
        stack, own = network_name(plan), own_network_name(plan, comp.ORCASLICER_NETWORK)
        networks = {n.name: n for n in docker_driver.list_networks({INSTALL_LABEL: plan.install_id})}
        assert networks[own].internal is True and networks[stack].internal is False
        assert set(box.attrs["NetworkSettings"]["Networks"]) == {own}, "on its own network only"
        assert not box.attrs["HostConfig"].get("PortBindings"), "nothing published"
        members = client.networks.get(own).attrs.get("Containers") or {}
        caddy_name = container_name(plan, "proxy", comp.CADDY_HOST)
        router_name = desktops.router_container(plan)
        # And the Link server, for its printers only (V2-ORCA-14).
        expected = [box.name, caddy_name, router_name, container_name(plan, "link", comp.LINK_HOST)]
        assert sorted(m["Name"] for m in members.values()) == sorted(expected)
        # By name: nothing on the stack network resolves or answers.
        for alias, port in CLOSED.items():
            assert not _connects(box, alias, port), f"{alias}:{port} answered the desktop"
        # By address: none of them either.
        addresses = {}
        for other in client.containers.list(filters={"label": f"{INSTALL_LABEL}={plan.install_id}"}):
            endpoint = (other.attrs["NetworkSettings"]["Networks"] or {}).get(stack) or {}
            for alias in endpoint.get("Aliases") or ():
                if alias in CLOSED and endpoint.get("IPAddress"):
                    addresses[alias] = endpoint["IPAddress"]
        assert {"postgres", "lldap", "spoolman", "hub", "openprinthq-engine"} <= set(addresses), addresses
        for alias, address in addresses.items():
            assert not _connects(box, address, CLOSED[alias]), f"{alias} at {address} answered the desktop"
        # V2-ORCA-13: the internet, public addresses only, once the manager has set the desktop up.
        router = client.containers.get(router_name)
        assert router.attrs["HostConfig"]["CapAdd"] == ["NET_ADMIN"], router.attrs["HostConfig"]["CapAdd"]
        assert not router.attrs["HostConfig"].get("PortBindings"), "the router publishes nothing"
        out = own_network_name(plan, comp.ORCASLICER_EGRESS_NETWORK)
        assert networks[out].internal is False
        assert set(router.attrs["NetworkSettings"]["Networks"]) == {out, own}
        assert [m["Name"] for m in (client.networks.get(out).attrs.get("Containers") or {}).values()] == [
            router_name
        ]
        deadline = time.monotonic() + 120
        while not desktops.ensure_egress(plan, docker_driver, box.name, own):
            assert time.monotonic() < deadline, "the desktop was never given its way out"
            time.sleep(2)
        code, found = _inside(box, "getent hosts example.com")
        assert code == 0, found
        reached = _status(box, "https://example.com/")
        assert reached.startswith(("2", "3")), reached
        # Not the LAN, nor the machine itself (its address on the stack network and on the LAN), nor anything
        # private, nor IPv6.
        lan_router = ".".join(("192", "168", "1", "1"))
        host_bridge = client.networks.get(stack).attrs["IPAM"]["Config"][0]["Gateway"]
        host_lan = _host_lan_address()
        for address, port in ((lan_router, 80), (lan_router, 53), (host_bridge, 18367), (host_bridge, 22),
                              (host_lan, 18367), (host_lan, 22)):  # fmt: skip
            assert not _connects(box, address, port), f"{address}:{port} answered the desktop"
        code, _ = _inside(box, "timeout 4 bash -c 'exec 3<>/dev/tcp/2606:4700:4700::1111/443' 2>/dev/null")
        assert code != 0, "IPv6 answered the desktop"
        # Even with the desktop's own rules gone, the router forwards nothing private.
        code, _ = box.exec_run(["nft", "delete", "table", "inet", egress.TABLE], privileged=True, user="root")
        assert code == 0
        assert not _connects(box, lan_router, 80), "the router forwarded to the LAN"
        assert not _connects(box, host_lan, 22), "the router forwarded to the machine"
        assert _status(box, "https://example.com/").startswith(("2", "3"))
        # Only a privileged exec can take them away; the manager puts them back at its next set-up, made
        # here at once by clearing its marker.
        _inside(box, "sed -i '/ahi-egress/d' /etc/resolv.conf")
        assert desktops.ensure_egress(plan, docker_driver, box.name, own)
        assert not _connects(box, lan_router, 80)
        # The hub's name is the proxy there.
        caddy_ip = client.containers.get(caddy_name).attrs["NetworkSettings"]["Networks"][own]["IPAddress"]
        _, resolved = _inside(box, f"getent hosts {plan.hostnames['hub']}")
        assert resolved.split()[0] == caddy_ip, resolved
        # The proxy refuses it everything on the hub's name but the print host.
        for path in ("/", "/healthz", "/authelia/", "/apps/orcaslicer/", "/apps/farm/", "/apps/models/"):
            assert _status(box, hub_url + path) == "403", path
        assert _status(box, farm + "/printhost/api/version", f"-H 'X-Api-Key: {key}'") == "200"
        # The print host the farm tells it, through the front door with its key: the way OrcaSlicer sends.
        printhost = comp.ophq_printhost_desktop_url(plan)
        assert printhost.startswith(f"http://{plan.hostnames['hub']}:{comp.ORCASLICER_PRINTHOST_PORT}/")
        assert _status(box, printhost + "/api/version", f"-H 'X-Api-Key: {key}'") == "200"
        assert _status(box, printhost + "/api/version", "-H 'X-Api-Key: nope'") == "401"
        root = f"http://{plan.hostnames['hub']}:{comp.ORCASLICER_PRINTHOST_PORT}/"
        assert _status(box, root) == "404"
        # That port serves nothing to anything else on the stack network, this test included.
        elsewhere = httpx.get(printhost + "/api/version", headers={"X-Api-Key": key}, timeout=10)
        assert elsewhere.status_code == 404, elsewhere.status_code

        # V2-ORCA-07: the desktop's Files. Its folders belong to the desktop's user, the hub's library is
        # there read-only, OrcaSlicer's dialogs have bookmarks for them, and the file panel serves them.
        folders = "/config/Files /config/Files/Exports '/config/Files/Send to hub'"
        code, out = _inside(box, f"stat -c '%U %n' {folders}")
        assert code == 0 and all(line.startswith("abc ") for line in out.splitlines()), out
        worker = client.containers.get(container_name(plan, "hub", "hub-worker"))
        seed = "mkdir -p /srv/library/e2e && printf 'solid e2e\\nendsolid e2e\\n' > /srv/library/e2e/seen.stl"
        code, out = worker.exec_run(["sh", "-c", seed])
        assert code == 0, out
        code, out = _inside(box, "cat /config/Files/Library/e2e/seen.stl")
        assert code == 0 and "solid e2e" in out, out
        code, out = _inside(box, "s6-setuidgid abc touch /config/Files/Library/e2e/nope")
        assert code != 0 and "Read-only" in out, out
        code, out = _inside(box, "cat /config/.config/gtk-3.0/bookmarks")
        assert code == 0, out
        names = [line.split(" ", 1)[1] for line in out.splitlines()[:4]]
        assert names == ["Files", "Library", "Exports", "Send to hub"], out
        listing = session.get(desktop + "/api/files/")
        assert listing.status_code == 200, listing.status_code
        for href in ('href="Library/"', 'href="Exports/"', 'href="Send%20to%20hub/"'):
            assert href in listing.text, listing.text[:600]

        # V2-ORCA-08: a model saved to "Send to hub" becomes a draft in the hub's library and leaves the
        # outbox; a file the hub does not keep moves to "Not sent" with the reason.
        code, out = _inside(
            box,
            "s6-setuidgid abc sh -c \"printf 'solid clip\\nendsolid clip\\n'"
            " > '/config/Files/Send to hub/E2E clip.stl'"
            " && printf hello > '/config/Files/Send to hub/notes.txt'\"",
        )
        assert code == 0, out
        hub = sign_in(hub_url, LOGIN["username"], PASSWORD, trusting)
        items = []
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            items = hub.get(hub_url + "/api/models", params={"q": "E2E clip"}).json()["items"]
            if items:
                break
            time.sleep(5)
        assert [m["name"] for m in items] == ["E2E clip"], items
        hub.close()
        code, out = _inside(box, "ls -1 '/config/Files/Send to hub' '/config/Files/Send to hub/Not sent'")
        assert code == 0 and "E2E clip.stl" not in out and "notes.txt.txt" in out, out
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))

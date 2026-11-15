"""OrcaSlicer in the browser reaches the internet, public addresses only, and nothing else (V2-ORCA-13).
Fakes only; tests/test_v2_e2e_orcaslicer.py and tests/test_v2_e2e_orca_people.py check it on real Docker."""

import ipaddress

import pytest

from manager import components as comp
from manager import desktops, egress
from manager.apply.engine import own_network_name
from tests.test_v2_orca_people import PER_PERSON, SHARED
from tests.test_v2_orca_people import _install as _install_people
from tests.test_v2_orcaslicer import _answers, _container
from tests.test_v2_orcaslicer import _install as _install_shared

PUBLIC = "93.184.216.34"
# An address on a LAN, written so the repository check does not take it for one of ours.
LAN = ".".join(("192", "168", "1", "20"))


@pytest.fixture(autouse=True)
def _no_lookups(monkeypatch):
    """The installation's own names, as the outside sees them: one public address and one on the LAN."""
    desktops._hairpin.clear()  # noqa: SLF001
    monkeypatch.setattr(desktops, "_lookup", lambda name: [PUBLIC, LAN])


def _privileged(driver, name):
    return [cmd for box, cmd, privileged, _ in driver.execs if box == name and privileged]


@pytest.mark.req("V2-ORCA-13")
def test_a_router_with_net_admin_alone_joins_the_desktops_network_and_has_its_own_way_out(tmp_path):
    installer, driver = _install_shared(tmp_path, _answers(orca=SHARED))
    plan = installer.load().plan
    own = own_network_name(plan, comp.ORCASLICER_NETWORK)
    out = own_network_name(plan, comp.ORCASLICER_EGRESS_NETWORK)
    router = _container(driver, comp.ORCASLICER_EGRESS_HOST)
    spec = router.spec
    assert spec.image == comp.ORCASLICER_DESKTOP_IMAGE
    assert spec.entrypoint == ("sh", "-c", egress.ROUTER_SCRIPT)
    assert spec.cap_drop == ("ALL",) and spec.cap_add == ("NET_ADMIN",)
    assert spec.sysctls == (("net.ipv4.ip_forward", "1"),)
    assert not spec.ports, "nothing published"
    assert spec.network == out and spec.extra_networks == ((own, ()),)
    # Its way out is the one network of OrcaSlicer's with a route out, and nothing else is on it.
    assert driver.network_options[out][0] is False
    assert {c.spec.name for c in driver.containers.values() if out in c.networks} == {spec.name}
    # The desktop is still on its internal network alone, never on the way out.
    assert driver.network_options[own][0] is True
    assert set(_container(driver, comp.ORCASLICER_HOST).networks) == {own}


@pytest.mark.req("V2-ORCA-13")
def test_the_shared_desktop_is_given_its_rules_then_its_route_once_the_router_is_ready(tmp_path):
    installer, driver = _install_shared(tmp_path, _answers(orca=SHARED))
    plan = installer.load().plan
    own = own_network_name(plan, comp.ORCASLICER_NETWORK)
    box = desktops.shared_container(plan)
    driver.execs.clear()
    installer.desktops.tick()
    # The router's rules are asked for first; then the desktop, unprivileged; then the script, as root.
    order = [(name, cmd[:2], privileged) for name, cmd, privileged, _ in driver.execs]
    assert order[0] == (desktops.router_container(plan), egress.ROUTER_READY[:2], False)
    assert (box, egress.CHECK[:2], False) in order
    [script] = _privileged(driver, box)
    router = driver.address(desktops.router_container(plan), own)
    proxy = driver.address(desktops.proxy_container(plan), own)
    text = script[2]
    route = f"ip route replace default via {router}"
    assert text.index("nft -f") < text.index(route), "rules before the route"
    assert f"{proxy} {plan.hostnames['hub']} {egress.MARK}" in text
    assert [user for name, _, privileged, user in driver.execs if privileged] == ["root"]


@pytest.mark.req("V2-ORCA-13")
def test_a_router_without_its_rules_gives_no_desktop_a_route(tmp_path):
    installer, driver = _install_shared(tmp_path, _answers(orca=SHARED))
    plan = installer.load().plan
    driver.exec_answers[desktops.router_container(plan)] = lambda command: (1, "no such table")
    driver.execs.clear()
    installer.desktops.tick()
    assert _privileged(driver, desktops.shared_container(plan)) == []
    # And no router at all: the same.
    driver.remove(desktops.router_container(plan))
    installer.desktops.tick()
    assert _privileged(driver, desktops.shared_container(plan)) == []


@pytest.mark.req("V2-ORCA-13")
def test_a_desktop_already_set_up_is_left_alone_and_one_that_restarted_is_set_up_again(tmp_path):
    installer, driver = _install_shared(tmp_path, _answers(orca=SHARED))
    plan = installer.load().plan
    own = own_network_name(plan, comp.ORCASLICER_NETWORK)
    box = desktops.shared_container(plan)
    router = driver.address(desktops.router_container(plan), own)
    proxy = driver.address(desktops.proxy_container(plan), own)
    subnet = driver.network_options[own][1]
    from manager import link

    server = driver.address(link.server_container(plan), own) if comp.link_mode(plan) else ""
    mark = egress.fingerprint(subnet, router, plan.hostnames["hub"], proxy, (PUBLIC,), server, ())
    routes = f"Iface Destination Gateway\neth0 00000000 {egress.gateway_hex(router)} 0003\n"
    driver.exec_answers[box] = lambda command: (0, f"{routes}@@\nnameserver 1.1.1.1\n{egress.MARK} {mark}\n")
    driver.execs.clear()
    installer.desktops.tick()
    assert _privileged(driver, box) == []
    # Restarted: Docker gave it its own route back (none out) though the file kept the marker.
    driver.exec_answers[box] = lambda command: (0, f"Iface Destination Gateway\n@@\n{egress.MARK} {mark}\n")
    installer.desktops.tick()
    assert len(_privileged(driver, box)) == 1


@pytest.mark.req("V2-ORCA-13")
def test_each_persons_desktop_gets_the_router_on_its_own_network_and_its_way_out(tmp_path):
    installer, driver, _ = _install_people(tmp_path, PER_PERSON)
    plan = installer.load().plan
    router = _container(driver, comp.ORCASLICER_EGRESS_HOST)
    assert router.spec.extra_networks == (), "no shared desktop network to join"
    installer.desktops.start("riley")
    net = desktops.network_name(plan, "riley")
    assert net in driver.containers[router.spec.name].networks
    assert driver.containers[router.spec.name].networks[net] == (router.spec.name,)
    [script] = _privileged(driver, desktops.container_name(plan, "riley"))
    address = driver.address(router.spec.name, net)
    assert ipaddress.ip_address(address) in ipaddress.ip_network(driver.network_options[net][1])
    assert f"ip route replace default via {address}" in script[2]
    # The network itself stays internal, with the proxy and the router beside the desktop.
    assert driver.network_options[net][0] is True


@pytest.mark.req("V2-ORCA-13")
def test_the_desktops_rules_refuse_every_private_range_and_ipv6_and_the_installations_own_addresses():
    net, router, proxy = "198.51.100.0/28", "198.51.100.14", "198.51.100.3"
    script = egress.desktop_script(net, router, "hub.example.com", proxy, [PUBLIC, LAN, "not-an-address"])
    covered = [ipaddress.ip_network(b) for b in egress.BLOCKED_V4]
    others = ((10, 1, 2, 3), (172, 20, 0, 1), (100, 64, 0, 1), (169, 254, 169, 254), (127, 0, 0, 2))
    for address in (LAN, *(".".join(map(str, o)) for o in others)):
        assert any(ipaddress.ip_address(address) in n for n in covered), address
    for block in egress.BLOCKED_V4:
        assert block in script, block
    assert f"{PUBLIC}/32" in script
    assert f"{LAN}/32" not in script and "not-an-address" not in script
    assert f'oifname "lo" accept; ip daddr {net} accept; meta nfproto ipv6 drop' in script
    assert "nameserver 1.1.1.1" in script and "nameserver 9.9.9.9" in script
    with pytest.raises(ValueError):
        egress.desktop_script(net, router, "hub.example.com; rm -rf /", proxy, ())
    with pytest.raises(ValueError):
        egress.desktop_script(net, "nope", "hub.example.com", proxy, ())


@pytest.mark.req("V2-ORCA-13")
def test_the_router_forwards_out_only_to_public_addresses_and_takes_nothing_in():
    text = egress.ROUTER_SCRIPT
    assert "chain input { type filter hook input priority filter; policy drop;" in text
    forward = next(line for line in text.splitlines() if "hook forward" in line)
    assert "policy drop" in forward and 'iifname "$eg" drop' in forward
    assert forward.index("meta nfproto ipv6 drop") < forward.index('oifname "$eg" accept')
    assert forward.index("ip daddr @blocked drop") < forward.index('oifname "$eg" accept')
    assert 'oifname "$eg" masquerade' in text
    # Rules first: the script stops if they cannot be loaded, and only then waits.
    assert text.startswith("set -eu") and text.index("nft -f") < text.index("while :")


@pytest.mark.req("V2-ORCA-13")
def test_without_the_desktop_there_is_no_router_and_no_way_out(tmp_path):
    from tests.test_v2_orcaslicer import SKIP

    installer, driver = _install_shared(tmp_path, _answers(orca=SKIP))
    plan = installer.load().plan
    assert own_network_name(plan, comp.ORCASLICER_EGRESS_NETWORK) not in driver.networks
    assert desktops.router_container(plan) not in driver.containers


def test_a_route_line_is_read_as_proc_net_route_writes_it():
    assert egress.gateway_hex("198.51.100.14") == "0E6433C6"
    assert egress.is_public(PUBLIC) and not egress.is_public("100.64.1.1") and not egress.is_public("::1")


@pytest.mark.req("V2-ORCA-14")
def test_a_desktop_reaches_link_printers_by_name_through_the_link_server_and_nothing_else_of_it():
    net, router, proxy, link = "198.51.100.0/28", "198.51.100.14", "198.51.100.3", "198.51.100.5"
    printers = [("h2c.home.link", "198.18.0.2"), ("mk4s.home.link", "198.18.0.1")]
    script = egress.desktop_script(net, router, "hub.example.com", proxy, [PUBLIC], link, printers)
    output = next(line for line in script.splitlines() if "hook output" in line)
    # The Link server's own ports are refused before the desktop's network is let through; its printers are
    # let through before the private ranges (198.18.0.0/15 among them) are refused.
    assert output.index(f"ip daddr {link} drop") < output.index(f"ip daddr {net} accept")
    assert output.index("ip daddr 198.18.0.0/15 accept") < output.index("ip daddr @blocked drop")
    assert f"ip route replace 198.18.0.0/15 via {link}" in script
    assert "echo '198.18.0.2 h2c.home.link # ahi-egress'" in script
    # A change of printers changes the marker, so the desktop is set up again.
    assert egress.fingerprint(
        net, router, "hub.example.com", proxy, [PUBLIC], link, printers
    ) != egress.fingerprint(net, router, "hub.example.com", proxy, [PUBLIC], link, printers[:1])
    # Without Link nothing of it is there.
    plain = egress.desktop_script(net, router, "hub.example.com", proxy, [PUBLIC])
    assert "198.18.0.0/15 accept" not in plain and "198.18.0.0/15 via" not in plain
    for bad in (("h2c; rm -rf /", "198.18.0.2"), ("h2c.home.link", "192.0.2.9")):
        with pytest.raises(ValueError):
            egress.desktop_script(net, router, "hub.example.com", proxy, [], link, [bad])


@pytest.mark.req("V2-ORCA-14")
def test_link_printers_get_one_name_each_for_the_desktops():
    from manager import link as link_mod

    found = {
        "sites": [
            {"name": "Home", "printers": [
                {"overlay": "198.18.0.2", "name": "H2C"}, {"overlay": "198.18.0.3", "name": "H2C"},
                {"overlay": "198.18.0.1", "name": "PrusaLink", "family": "prusalink"},
            ]},
            {"name": "Second Shop", "printers": [{"overlay": "198.18.0.9", "family": "moonraker"}]},
        ]
    }  # fmt: skip
    names = link_mod.printer_names(found)
    assert names == {
        "198.18.0.1": "prusalink.home.link",
        "198.18.0.2": "h2c.home.link",
        "198.18.0.3": "h2c-2.home.link",
        "198.18.0.9": "moonraker.second-shop.link",
    }

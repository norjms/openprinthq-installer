"""OrcaSlicer in the browser, a desktop for each person (V2-ORCA-09, V2-ORCA-10). Fakes only.

The interview offers it on a machine that can run it; each person's desktop runs on a network of its own from
one range the proxy refuses, with their own settings and their own folder of the outbox; the proxy picks the
desktop by Authelia's login and shows the gate's page when it is not running; the gate starts and stops
desktops for the login it is given alone; idle desktops stop; an apply leaves them be; the shared desktop's
settings become the owner's own; backups hold people's desktops; and the owner removes a person's files.
"""

import ipaddress
import re

import pytest
from fastapi.testclient import TestClient

from manager import authelia, backups, desktops
from manager import components as comp
from manager import desktop_mounts as dm
from manager.apply.engine import own_network_name
from manager.desktop_gate import create_gate_app
from manager.driver.base import DESKTOP_LABEL, HostInfo
from manager.driver.fake import DEFAULT_HOST
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from tests.support.v1 import LOGIN, FakeLldap, all_images_present, make_installer
from tests.test_v1_ophq import FakeControlPlane

NEED = ComponentChoice(choice="need")
PER_PERSON = ComponentChoice(choice="need", orcaslicer_desktops="per-person")
SHARED = ComponentChoice(choice="need", orcaslicer_desktops="shared")
HUB = "hub.workshop.lan"
# The owner's own login, as the tests' installs make it (V2-OWNER-01).
OWNER = LOGIN["username"]
GIB = 1024**3
LISTENING = (
    "  sl  local_address rem_address   st tx_queue rx_queue\n"
    "   0: 00000000:0BB8 00000000:0000 0A 00000000:00000000\n"
)
CONNECTED = LISTENING + "   1: 0201A8C0:0BB8 0301A8C0:D2F0 01 00000000:00000000\n"


def _answers(orca=PER_PERSON):
    return {"database": NEED, "proxy": NEED, "spoolman": NEED, "openprinthq": NEED, "orcaslicer": orca}


def _ready(installer, orca=PER_PERSON):
    installer.preflight(None)
    installer.answer_access(False, HUB, "Test workshop")
    installer.continue_preflight()
    return installer.answer_components(_answers(orca))


def _install(tmp_path, orca=PER_PERSON, host=None):
    driver = all_images_present()
    driver.images.add(comp.ORCASLICER_DESKTOP_IMAGE)
    if host is not None:
        driver.host = host
    lldap = FakeLldap()
    installer, driver, *_ = make_installer(tmp_path, driver=driver, auth=lldap)
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    driver.behaviour = _copying(driver.behaviour)
    _ready(installer, orca)
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    # People of the hub: Riley may use the desktop, Sam may use the hub only.
    for uid, groups in (
        ("riley", (authelia.USER_GROUP, authelia.ORCASLICER_GROUP)),
        ("sam", (authelia.USER_GROUP,)),
    ):
        lldap.users[uid] = f"{uid}@example.com"
        for group in groups:
            lldap.groups.setdefault(group, set()).add(uid)
    lldap.names.update({"riley": "Riley Chen", "sam": "Sam Ortiz", OWNER: "James Norman"})
    return installer, driver, lldap


def _copying(behaviour):
    """The copy of the shared desktop's settings runs `cp -a /from/. /to/` in a helper: done here as Docker
    would."""

    def run(spec, driver):
        if spec.name.endswith("-orcaslicer-desk-copy"):
            mounts = {m.target: m.volume for m in spec.mounts}
            files = driver.volume_files.get(mounts["/from"], {})
            driver.volume_files.setdefault(mounts["/to"], {}).update(dict(files))
            return (0, "")
        return behaviour(spec, driver)

    return run


def _plan(installer):
    return installer.load().plan


def _connected(driver, name, text=CONNECTED):
    driver.exec_answers[name] = lambda command: (0, text)


def _gate(installer):
    return TestClient(create_gate_app(installer.desktops))


def _as(uid, changing=True):
    headers = {"Remote-User": uid}
    if changing:
        headers["X-AHI-Desktop"] = "1"
    return headers


# The interview


@pytest.mark.req("V2-ORCA-09")
def test_a_machine_that_can_run_them_gives_each_person_a_desktop_unless_asked_not_to(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = _ready(installer, NEED)
    assert view["orcaslicer_desktops"]["per_person_allowed"] is True
    assert view["orcaslicer_desktops"]["default"] == "per-person"
    assert view["components"]["answers"]["orcaslicer"]["orcaslicer_desktops"] == "per-person"
    view = installer.answer_components(_answers(SHARED))
    assert view["components"]["answers"]["orcaslicer"]["orcaslicer_desktops"] == "shared"
    # Not installed: nothing about desktops is kept.
    view = installer.answer_components(_answers(ComponentChoice(choice="skip", orcaslicer_desktops="shared")))
    assert "orcaslicer_desktops" not in view["components"]["answers"]["orcaslicer"]


@pytest.mark.req("V2-ORCA-09")
@pytest.mark.parametrize(
    ("host", "code"),
    [
        (
            HostInfo("27.3.1", "x86_64", "Ubuntu", "/var/lib/docker", 4 * 1000**3),
            "ORCASLICER_PER_PERSON_NEEDS_MEMORY",
        ),
        (
            HostInfo("25.0.5", "x86_64", "Ubuntu", "/var/lib/docker", 16 * 1000**3),
            "ORCASLICER_PER_PERSON_NEEDS_DOCKER",
        ),
    ],
)
def test_a_machine_that_cannot_run_them_shares_one_and_refuses_one_each(tmp_path, host, code):
    driver = all_images_present()
    driver.host = host
    installer, *_ = make_installer(tmp_path, driver=driver)
    view = _ready(installer, NEED)
    assert view["orcaslicer_desktops"]["per_person_allowed"] is False
    assert view["orcaslicer_desktops"]["refused"]["code"] == code
    assert view["components"]["answers"]["orcaslicer"]["orcaslicer_desktops"] == "shared"
    with pytest.raises(InstallerError) as refused:
        installer.answer_components(_answers(PER_PERSON))
    assert refused.value.code == code


@pytest.mark.req("V2-ORCA-09")
def test_capacity_is_what_the_machine_has_beyond_the_stack():
    assert desktops.capacity(DEFAULT_HOST) == 3  # 8 GB: about 7.45 GiB, less 2 GiB, at 1.5 GiB each
    assert desktops.capacity(HostInfo("27", "x86_64", "", "", 32 * GIB)) == 20
    assert desktops.capacity(HostInfo("27", "x86_64", "", "", 1 * GIB)) == 1


# The plan and the proxy


@pytest.mark.req("V2-ORCA-09")
def test_with_one_each_there_is_no_shared_desktop_and_a_gate_network_only_the_proxy_shares(tmp_path):
    installer, driver, _ = _install(tmp_path)
    plan = _plan(installer)
    assert plan.components["orcaslicer"].options == {"desktops": "per-person"}
    assert comp.per_person(plan)
    names = {c.spec.name for c in driver.containers.values()}
    assert f"ahi-{plan.install_id}-orcaslicer-orcaslicer" not in names
    gate = own_network_name(plan, comp.ORCASLICER_GATE_NETWORK)
    assert driver.network_options[gate][0] is True, "the gate network is internal"
    on_gate = {c.spec.name for c in driver.containers.values() if gate in c.networks}
    assert on_gate == {desktops.proxy_container(plan)}
    hub = next(c.spec for c in driver.containers.values() if c.spec.name.endswith("-hub-hub"))
    assert hub.env_dict()["HUB_ORCASLICER_DESKTOPS"] == "per-person"
    # A plan from before, or one shared desktop, says nothing.
    shared, *_ = _install(tmp_path / "shared", orca=SHARED)
    assert _plan(shared).components["orcaslicer"].options == {}
    assert not comp.per_person(_plan(shared))


@pytest.mark.req("V2-ORCA-09")
def test_the_proxy_picks_the_desktop_by_authelias_login_and_shows_the_gate_otherwise(tmp_path):
    from manager import caddy

    installer, _, _ = _install(tmp_path)
    plan = _plan(installer)
    secrets = installer.store.load_secrets()
    text = caddy.caddyfile(plan, secrets)
    path, gate = comp.ORCASLICER_PATH, comp.DESKTOP_GATE_PATH
    desk = text[text.index(f"@apps_orcaslicer path {path} {path}/*") :]
    desk = desk[: desk.index("\n\t}\n")]
    # The browser's login headers go before Authelia is asked, and Authelia's answer sets them.
    for header in ("Remote-User", "Remote-Groups", "Remote-Email", "Remote-Name"):
        assert desk.index(f"request_header -{header}") < desk.index("forward_auth")
    assert "copy_headers Remote-User" in desk
    assert "route {" in desk, "in the order written"
    assert f"@desk header_regexp Remote-User {caddy.DESK_LOGIN}" in desk
    assert (
        f"reverse_proxy @desk orcaslicer-desk-{{http.request.header.Remote-User}}:{comp.ORCASLICER_PORT}"
        in desk
    )
    assert desk.index("reverse_proxy @desk") < desk.index(f"rewrite * {gate}/page")
    assert f"reverse_proxy {comp.DESKTOP_GATE_HOST}:{comp.DESKTOP_GATE_PORT}" in desk
    # The gate's own calls, after the same check.
    calls = text[text.index(f"@orcaslicer_gate path {gate} {gate}/*") :]
    calls = calls[: calls.index("\n\t}\n")]
    assert calls.index("request_header -Remote-User") < calls.index("forward_auth")
    assert f"reverse_proxy {comp.DESKTOP_GATE_HOST}:{comp.DESKTOP_GATE_PORT}" in calls
    # A desktop that is not running: the gate's page, for the desktop's path only.
    errors = text[text.index("handle_errors 502 503 504") :]
    assert f"@desk_down path {path} {path}/*" in errors
    assert errors.index("@starting") < errors.index("@desk_down") < errors.index("\t\thandle {")
    # No login picks a desktop it should not: only lower-case letters, digits, dots, dashes and underscores.
    login = re.compile(caddy.DESK_LOGIN)
    assert all(login.match(u) for u in ("owner", "riley", "a.b", "bob_x", "sam-2"))
    assert not any(login.match(u) for u in ("", "Riley", "../hub", "hub:8080", "a b", "x/y", "_x"))


@pytest.mark.req("V2-ORCA-09")
def test_the_proxy_refuses_every_persons_range_as_it_refuses_the_shared_network(tmp_path):
    from manager import caddy

    installer, *_ = _install(tmp_path)
    plan = _plan(installer)
    secrets = installer.store.load_secrets()
    pool = comp.orcaslicer_pool(secrets)
    assert pool and ipaddress.ip_network(pool).prefixlen == 20
    text = caddy.caddyfile(plan, secrets)
    subnet = comp.orcaslicer_subnet(secrets)
    assert f"\t@from_orcaslicer {{\n\t\tremote_ip {subnet} {pool}\n" in text
    printhost = text[text.index(f":{comp.ORCASLICER_PRINTHOST_PORT} {{") :]
    assert f"remote_ip {subnet} {pool}" in printhost


@pytest.mark.req("V2-ORCA-09")
def test_the_range_avoids_every_network_here_and_this_machines_own(tmp_path):
    first, second = desktops.POOL_CANDIDATES[:2]
    assert desktops.choose_pool([]) == first
    inside = str(next(ipaddress.ip_network(first).hosts()))
    assert desktops.choose_pool([f"{inside}/24"]) == second
    # This machine's own network, taken as its /16: none of that range.
    chosen = ipaddress.ip_network(desktops.choose_pool([], host_address=inside))
    assert not chosen.overlaps(ipaddress.ip_network(f"{inside}/16", strict=False))
    with pytest.raises(InstallerError) as full:
        desktops.choose_pool(list(desktops.POOL_CANDIDATES))
    assert full.value.code == "ORCASLICER_DESKTOP_POOL_UNAVAILABLE"
    subnets = [desktops.person_subnet(first, i) for i in range(256)]
    assert len(set(subnets)) == 256
    assert all(ipaddress.ip_network(s).subnet_of(ipaddress.ip_network(first)) for s in subnets)
    with pytest.raises(InstallerError):
        desktops.person_subnet(first, 256)


@pytest.mark.req("V2-ORCA-09")
def test_the_range_is_kept_while_free_and_chosen_again_when_something_takes_it(tmp_path):
    installer, driver, _ = _install(tmp_path)
    plan = _plan(installer)
    secrets = installer.store.load_secrets()
    pool = comp.orcaslicer_pool(secrets)
    assert desktops.record_pool(plan, driver, secrets) is False
    driver.create_network("someone-else", {}, subnet=desktops.person_subnet(pool, 3))
    assert desktops.record_pool(plan, driver, secrets) is True
    assert comp.orcaslicer_pool(secrets) != pool
    shared, *_ = _install(tmp_path / "shared", orca=SHARED)
    assert not shared.store.load_secrets().has(comp.ORCASLICER_POOL)


# Starting a person's desktop


@pytest.mark.req("V2-ORCA-09")
def test_a_persons_desktop_is_theirs_alone_on_a_network_of_its_own(tmp_path):
    installer, driver, _ = _install(tmp_path)
    plan = _plan(installer)
    secrets = installer.store.load_secrets()
    state = installer.desktops.start("riley")
    assert state["state"] in ("starting", "ready")
    name = desktops.container_name(plan, "riley")
    spec = driver.containers[name].spec
    net = desktops.network_name(plan, "riley")
    assert spec.network == net and spec.aliases == ("orcaslicer-desk-riley",)
    assert spec.label_dict()[DESKTOP_LABEL] == "riley"
    assert spec.restart == "no", "started by the manager, never by Docker on its own"
    assert spec.memory == desktops.DESKTOP_LIMIT and spec.shm_size == desktops.SHM_SIZE
    assert spec.ports == () and spec.extra_networks == ()
    mounts = {m.target: m for m in spec.mounts}
    assert mounts[dm.CONFIG].volume == f"ahi-{plan.install_id}-orcaslicer-home-riley"
    assert mounts[dm.LIBRARY].read_only
    outbox = mounts[dm.OUTBOX]
    assert outbox.volume == f"ahi-{plan.install_id}-orcaslicer-outbox-people" and outbox.subpath == "riley"
    assert ("copy_to", f"ahi-{plan.install_id}-orcaslicer-outbox-folder:/o") in driver.calls
    # Its network: internal, labelled, from the range, with the proxy as the hub's name.
    internal, subnet = driver.network_options[net]
    assert internal is True and driver.networks[net][DESKTOP_LABEL] == "riley"
    assert ipaddress.ip_network(subnet).subnet_of(ipaddress.ip_network(comp.orcaslicer_pool(secrets)))
    proxy = driver.containers[desktops.proxy_container(plan)]
    assert proxy.networks[net] == (proxy.spec.name, HUB)
    on_net = {n for n, c in driver.containers.items() if net in c.networks}
    # Beside the proxy, only the desktops' router, under no name (V2-ORCA-13).
    # And, with OpenPrintHQ Link, the Link server, for its printers only (V2-ORCA-14).
    from manager import link

    assert on_net - {link.server_container(plan)} == {name, proxy.spec.name, desktops.router_container(plan)}
    # The owner's desktop is another, on another network.
    installer.desktops.start(OWNER)
    other = desktops.network_name(plan, OWNER)
    assert other != net and driver.network_options[other][1] != subnet
    assert {n for n, c in driver.containers.items() if other in c.networks} - {
        link.server_container(plan)
    } == {
        desktops.container_name(plan, OWNER),
        proxy.spec.name,
        desktops.router_container(plan),
    }


@pytest.mark.req("V2-ORCA-09")
def test_a_desktop_is_given_the_hubs_shared_folders_and_starts_without_them_when_the_hub_cannot_answer(
    tmp_path, monkeypatch, caplog
):
    installer, driver, _ = _install(tmp_path)
    hub = installer._hub  # noqa: SLF001
    hub.share_list = [{"slug": "production", "name": "Production", "read_group": "share-production-read",
                       "write_group": "share-production-write", "deleting": False}]  # fmt: skip
    seen = []
    real = dm.desktop_mounts

    def spy(plan, secrets, person, groups, shares=()):
        seen.append((person, list(shares)))
        return real(plan, secrets, person, groups, shares=shares)

    monkeypatch.setattr(dm, "desktop_mounts", spy)
    installer.desktops.start("riley")
    assert seen[-1] == ("riley", hub.share_list) and hub.shares_calls == 1
    # The hub cannot be asked: the desktop starts all the same, without shared folders, and says why.
    plan = _plan(installer)
    installer.desktops.stop("riley")
    hub.shares_error = "HUB_UNREACHABLE"
    with caplog.at_level("WARNING", logger="manager.desktops"):
        state = installer.desktops.start("riley")
    assert state["state"] in ("starting", "ready")
    assert driver.containers[desktops.container_name(plan, "riley")].running
    assert seen[-1] == ("riley", [])
    assert "HUB_UNREACHABLE" in caplog.text


def test_the_hub_client_reads_shares_and_an_older_hub_has_none():
    import httpx

    from manager.hubclient import HubClient

    def client(status, body):
        def handler(request):
            assert request.url.path == "/api/platform/shares"
            assert request.headers["authorization"] == "Bearer k"
            return httpx.Response(status, json=body)

        return lambda: httpx.Client(transport=httpx.MockTransport(handler))

    one = {"slug": "production", "name": "Production", "read_group": "share-production-read",
           "write_group": "share-production-write", "deleting": False}  # fmt: skip
    assert HubClient("http://hub", client(200, {"shares": [one, {"name": "no slug"}]})).shares("k") == [one]
    assert HubClient("http://hub", client(404, {"detail": "Not Found"})).shares("k") == []
    with pytest.raises(InstallerError) as err:
        HubClient("http://hub", client(500, {})).shares("k")
    assert err.value.code == "HUB_BAD_RESPONSE"


@pytest.mark.req("V2-ORCA-09")
def test_only_people_given_the_desktop_get_one(tmp_path):
    installer, driver, _ = _install(tmp_path)
    for uid in ("sam", "nobody", "", "Riley", "../riley"):
        with pytest.raises(InstallerError) as refused:
            installer.desktops.start(uid)
        assert refused.value.code == "ORCASLICER_DESKTOP_NOT_ALLOWED"
    assert not any(DESKTOP_LABEL in c.spec.label_dict() for c in driver.containers.values())


@pytest.mark.req("V2-ORCA-09")
def test_a_desktop_that_listens_but_does_not_serve_its_page_yet_is_still_starting(tmp_path):
    installer, driver, _ = _install(tmp_path)
    installer.desktops.start("riley")
    name = desktops.container_name(_plan(installer), "riley")
    page = {"code": 22}  # curl -f: the web server answers 404 while the desktop sets up

    def answer(command):
        return (page["code"], "") if command == desktops.SERVING else (0, LISTENING)

    driver.exec_answers[name] = answer
    assert installer.desktops.status("riley")["state"] == "starting"
    page["code"] = 0
    assert installer.desktops.status("riley")["state"] == "ready"
    page["code"] = 127  # an image without curl: listening is all there is to go on
    assert installer.desktops.status("riley")["state"] == "ready"


@pytest.mark.req("V2-ORCA-09")
def test_ready_once_it_listens_and_a_full_machine_says_who_is_using_it(tmp_path):
    installer, driver, lldap = _install(tmp_path)
    plan = _plan(installer)
    installer.desktops.start("riley")
    name = desktops.container_name(plan, "riley")
    driver.exec_answers[name] = lambda command: (0, "")
    assert installer.desktops.status("riley")["state"] == "starting"
    _connected(driver, name, LISTENING)
    assert installer.desktops.status("riley")["state"] == "ready"
    for uid in ("p1", "p2"):
        lldap.users[uid] = f"{uid}@example.com"
        lldap.groups[authelia.ORCASLICER_GROUP].add(uid)
        installer.desktops.start(uid)
    busy = installer.desktops.start(OWNER)
    assert busy["state"] == "busy" and busy["owner"] is True
    assert [p["name"] for p in busy["running"]] == ["p1", "p2", "Riley Chen"]
    assert desktops.container_name(plan, OWNER) not in driver.containers
    # Riley's own is still theirs to open.
    assert installer.desktops.start("riley")["state"] == "ready"


@pytest.mark.req("V2-ORCA-09")
def test_people_stop_their_own_and_only_the_owner_stops_anyone_elses(tmp_path):
    installer, driver, lldap = _install(tmp_path)
    plan = _plan(installer)
    lldap.users["p1"] = "p1@example.com"
    lldap.groups[authelia.ORCASLICER_GROUP].add("p1")
    installer.desktops.start("riley")
    installer.desktops.start("p1")
    with pytest.raises(InstallerError):
        installer.desktops.stop("p1", by="riley")
    installer.desktops.stop("riley", by="riley")
    installer.desktops.stop("p1", by=OWNER)
    assert not any(DESKTOP_LABEL in c.spec.label_dict() for c in driver.containers.values())
    assert not any(DESKTOP_LABEL in labels for labels in driver.networks.values())
    # Their files stay.
    assert f"ahi-{plan.install_id}-orcaslicer-home-riley" in driver.volumes


# Keeping up


@pytest.mark.req("V2-ORCA-09")
def test_a_desktop_nobody_is_connected_to_stops_after_the_idle_time(tmp_path):
    installer, driver, _ = _install(tmp_path)
    plan = _plan(installer)
    now = [1000.0]
    installer.desktops.clock = lambda: now[0]
    installer.desktops.start("riley")
    name = desktops.container_name(plan, "riley")
    _connected(driver, name)
    now[0] += 3 * desktops.IDLE_SECONDS
    installer.desktops.tick()
    assert name in driver.containers, "connected: kept"
    _connected(driver, name, LISTENING)
    now[0] += desktops.IDLE_SECONDS - 60
    installer.desktops.tick()
    assert name in driver.containers
    now[0] += 120
    installer.desktops.tick()
    assert name not in driver.containers
    assert desktops.network_name(plan, "riley") not in driver.networks
    assert f"ahi-{plan.install_id}-orcaslicer-home-riley" in driver.volumes


@pytest.mark.req("V2-ORCA-09")
def test_a_desktop_that_stopped_on_its_own_is_taken_away_and_starts_again_with_todays_groups(tmp_path):
    installer, driver, _ = _install(tmp_path)
    plan = _plan(installer)
    installer.desktops.start("riley")
    name = desktops.container_name(plan, "riley")
    driver.stop(name)  # the machine restarted, say: the desktop does not come back on its own
    installer.desktops.tick()
    assert name not in driver.containers
    installer.desktops.start("riley")
    assert driver.containers[name].running


@pytest.mark.req("V2-ORCA-09")
def test_an_apply_leaves_running_desktops_and_the_proxy_joins_them_again(tmp_path):
    installer, driver, _ = _install(tmp_path)
    plan = _plan(installer)
    installer.desktops.start("riley")
    name, net = desktops.container_name(plan, "riley"), desktops.network_name(plan, "riley")
    proxy = desktops.proxy_container(plan)
    driver.remove(proxy)  # an apply that makes the proxy again
    installer.store.save_apply({})
    state = installer.load()
    state.stage = state.stage.APPLY
    installer.save(state)
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    assert driver.containers[name].running
    assert net in driver.networks
    assert driver.containers[proxy].networks[net] == (proxy, HUB)


# Changing it after the install


@pytest.mark.req("V2-ORCA-09")
def test_the_owner_switches_between_one_each_and_one_shared_and_nobodys_files_go(tmp_path):
    installer, driver, _ = _install(tmp_path, orca=SHARED)
    plan = _plan(installer)
    shared_name = f"ahi-{plan.install_id}-orcaslicer-orcaslicer"
    driver.write_file(shared_name, "/config/printers.json", b"{}")
    view = installer.change_desktops("per-person", background=False)
    assert view["apply"]["state"] == "done"
    plan = _plan(installer)
    assert comp.per_person(plan) and shared_name not in driver.containers
    owner_home = f"ahi-{plan.install_id}-orcaslicer-home-{OWNER}"
    assert "printers.json" in driver.volume_files[owner_home], "the shared settings became the owner's own"
    assert f"ahi-{plan.install_id}-orcaslicer-config" in driver.volumes, "kept until a backup holds the copy"
    installer.desktops.start("riley")
    view = installer.change_desktops("shared", background=False)
    assert view["apply"]["state"] == "done"
    assert not comp.per_person(_plan(installer))
    assert not any(DESKTOP_LABEL in c.spec.label_dict() for c in driver.containers.values())
    assert owner_home in driver.volumes and f"ahi-{plan.install_id}-orcaslicer-home-riley" in driver.volumes
    assert shared_name in driver.containers


@pytest.mark.req("V2-ORCA-09")
def test_one_each_after_the_install_needs_a_machine_that_can_run_them(tmp_path):
    installer, driver, _ = _install(tmp_path, orca=SHARED)
    driver.host = HostInfo("27.3.1", "x86_64", "Ubuntu", "/var/lib/docker", 4 * 1000**3)
    with pytest.raises(InstallerError) as refused:
        installer.change_desktops("per-person", background=False)
    assert refused.value.code == "ORCASLICER_PER_PERSON_NEEDS_MEMORY"
    assert not comp.per_person(_plan(installer))


# The gate


@pytest.mark.req("V2-ORCA-09")
def test_the_gate_answers_for_the_login_it_is_given_alone(tmp_path):
    installer, driver, _ = _install(tmp_path)
    plan = _plan(installer)
    gate = _gate(installer)
    base = comp.DESKTOP_GATE_PATH
    # Nothing changes without the header a page on another site cannot send, nor from another site.
    assert gate.post(f"{base}/start", headers=_as("riley", changing=False)).status_code == 403
    cross = {**_as("riley"), "Sec-Fetch-Site": "cross-site"}
    assert gate.post(f"{base}/start", headers=cross).status_code == 403
    assert desktops.container_name(plan, "riley") not in driver.containers
    # No login, or one not given the desktop: refused.
    assert gate.post(f"{base}/start", headers={"X-AHI-Desktop": "1"}).status_code == 403
    assert gate.post(f"{base}/start", headers=_as("sam")).status_code == 403
    started = gate.post(f"{base}/start", headers=_as("riley"))
    assert started.status_code == 200 and started.json()["person"] == "riley"
    assert gate.get(f"{base}/status", headers=_as("riley", False)).json()["state"] in ("starting", "ready")
    # Someone else's desktop: only the owner may stop it, or see and remove people's files.
    assert gate.post(f"{base}/stop/riley", headers=_as(OWNER)).status_code == 200
    assert gate.get(f"{base}/homes", headers=_as("riley", False)).status_code == 403
    assert gate.delete(f"{base}/homes/riley", headers=_as("riley")).status_code == 403


@pytest.mark.req("V2-ORCA-09")
def test_the_gate_shows_its_page_for_any_desktop_address_with_its_script_alone_allowed(tmp_path):
    installer, *_ = _install(tmp_path)
    gate = _gate(installer)
    page = gate.get(f"{comp.DESKTOP_GATE_PATH}/page", headers=_as("riley", False))
    assert page.status_code == 200 and "Starting your desktop" in page.text
    assert "All desktops are in use" in page.text
    csp = page.headers["content-security-policy"]
    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    assert f'<script nonce="{nonce}">' in page.text and "default-src 'none'" in csp
    # Shown inside the hub's page for the app (the hub's docs/apps.md), never on another site's.
    assert "frame-ancestors 'self'" in csp and page.headers["cache-control"] == "no-store"
    assert "\u2014" not in page.text
    again = gate.get(f"{comp.DESKTOP_GATE_PATH}/page", headers=_as("riley", False))
    assert re.search(r"'nonce-([^']+)'", again.headers["content-security-policy"]).group(1) != nonce
    direct = gate.get(comp.DESKTOP_GATE_PATH, headers=_as("riley", False), follow_redirects=False)
    assert direct.status_code == 303 and direct.headers["location"] == f"{comp.ORCASLICER_PATH}/"
    # Names reach the page as text only: the busy list is built with textContent.
    assert "innerHTML" not in page.text


@pytest.mark.req("V2-ORCA-09")
def test_with_one_shared_desktop_the_gate_starts_nothing(tmp_path):
    installer, *_ = _install(tmp_path, orca=SHARED)
    r = _gate(installer).post(f"{comp.DESKTOP_GATE_PATH}/start", headers=_as(OWNER))
    assert r.status_code == 404 and r.json()["error"]["code"] == "ORCASLICER_DESKTOP_NOT_PER_PERSON"


@pytest.mark.req("V2-ORCA-09")
def test_a_desktops_connections_are_read_from_its_own_tables():
    assert desktops.parse_tcp(LISTENING, 3000) == (True, 0)
    assert desktops.parse_tcp(CONNECTED, 3000) == (True, 1)
    assert desktops.parse_tcp(CONNECTED, 8080) == (False, 0)
    assert desktops.parse_tcp("garbage\n  0: zz:zz yy 01", 3000) == (False, 0)


# People's desktop files (V2-ORCA-10)


@pytest.mark.req("V2-ORCA-10")
def test_the_owner_sees_peoples_desktop_files_and_removes_those_of_someone_who_left(tmp_path):
    installer, driver, lldap = _install(tmp_path)
    plan = _plan(installer)
    gate = _gate(installer)
    base = comp.DESKTOP_GATE_PATH
    installer.desktops.start("riley")
    installer.desktops.stop("riley", by="riley")
    installer.desktops.start(OWNER)
    del lldap.users["riley"]  # Riley has left the hub
    rows = gate.get(f"{base}/homes", headers=_as(OWNER, False)).json()
    assert rows == [
        {"person": OWNER, "name": "James Norman", "current": True, "running": True},
        {"person": "riley", "name": "riley", "current": False, "running": False},
    ]
    assert gate.delete(f"{base}/homes/riley", headers=_as(OWNER, False)).status_code == 403
    left = gate.delete(f"{base}/homes/riley", headers=_as(OWNER))
    assert left.status_code == 200 and [r["person"] for r in left.json()] == [OWNER]
    assert f"ahi-{plan.install_id}-orcaslicer-home-riley" not in driver.volumes
    assert gate.delete(f"{base}/homes/riley", headers=_as(OWNER)).status_code == 404


@pytest.mark.req("V2-ORCA-10")
def test_removing_a_running_desktops_files_stops_it_first(tmp_path):
    installer, driver, _ = _install(tmp_path)
    plan = _plan(installer)
    installer.desktops.start("riley")
    installer.desktops.remove_home("riley", by=OWNER)
    assert desktops.container_name(plan, "riley") not in driver.containers
    assert f"ahi-{plan.install_id}-orcaslicer-home-riley" not in driver.volumes


@pytest.mark.req("V2-ORCA-10")
def test_a_full_backup_holds_every_persons_desktop_and_then_the_shared_settings_go(tmp_path):
    installer, driver, _ = _install(tmp_path, orca=SHARED)
    installer.change_desktops("per-person", background=False)
    installer.desktops.start("riley")
    plan = _plan(installer)
    names = [i.name for i in backups.items(plan, "full", homes=(OWNER, "riley"))]
    assert f"data/orcaslicer-home-{OWNER}.tar" in names and "data/orcaslicer-home-riley.tar" in names
    assert "data/orcaslicer-outbox-people.tar" in names and "data/orcaslicer-config.tar" in names
    assert "data/orcaslicer-home-riley.tar" not in [i.name for i in backups.items(plan, "databases")]
    item = next(i for i in backups.items(plan, "full", homes=("riley",)) if i.volume == "home-riley")
    assert backups.volume_name(plan, item) == desktops.home_volume(plan, "riley")
    assert desktops.homes(plan, driver) == [OWNER, "riley"]
    # After a full backup that holds the owner's copy, the shared settings go, and are not backed up again.
    assert installer.desktops.after_backup("databases") is False
    assert installer.desktops.after_backup("full") is True
    assert desktops.shared_config_volume(plan) not in driver.volumes
    without = [i.name for i in backups.items(plan, "full", homes=(OWNER,), shared_config=False)]
    assert "data/orcaslicer-config.tar" not in without
    assert installer.desktops.after_backup("full") is False


@pytest.mark.req("V2-ORCA-10")
def test_with_one_shared_desktop_backups_hold_no_peoples_desktops(tmp_path):
    installer, *_ = _install(tmp_path, orca=SHARED)
    names = [i.name for i in backups.items(_plan(installer), "full", homes=("riley",))]
    assert not any("home-" in n or "outbox-people" in n for n in names)
    assert "data/orcaslicer-config.tar" in names


@pytest.mark.req("V2-ORCA-09")
def test_the_hubs_worker_reads_every_persons_outbox_folder(tmp_path):
    installer, driver, _ = _install(tmp_path)
    plan = _plan(installer)
    worker = next(c.spec for c in driver.containers.values() if c.spec.name.endswith("-hub-hub-worker"))
    mounts = {m.target: m for m in worker.mounts}
    assert mounts[dm.HUB_OUTBOX_PEOPLE].volume == f"ahi-{plan.install_id}-orcaslicer-outbox-people"
    assert mounts[dm.HUB_OUTBOX_PEOPLE].subpath == "" and not mounts[dm.HUB_OUTBOX_PEOPLE].read_only
    assert dm.HUB_OUTBOX_SHARED in mounts


@pytest.mark.req("V2-ORCA-09")
def test_the_gates_page_is_kept_as_a_golden_file_for_the_screen_checks():
    from manager import desktop_gate
    from tests.support.samples import check_golden

    check_golden("pages/desktop-gate.html", desktop_gate.page("golden-nonce"))

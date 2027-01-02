"""OpenPrintHQ Link for printers on another network (B33): the Link server with the farm, its path under the
hub's name, the farm's routes to it, the pairing code and the step that checks a site (V2-LINK). Fakes
only."""

import json

import httpx
import pytest

from manager import backups, caddy, link, proxyconf
from manager import components as comp
from manager import interview as iv
from manager.apply.engine import network_name
from manager.driver.base import COMPONENT_LABEL
from manager.errors import InstallerError
from manager.steps.base import StepContext, evaluate_step
from tests.support.v1 import FakeLldap, make_installer
from tests.test_v1_ophq import FakeControlPlane, _answers, _ready

HUB = "beta-hub.example.test"


def _install(tmp_path):
    installer, driver, *_ = make_installer(tmp_path, auth=FakeLldap())
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    _ready(installer)
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    return installer, driver, view


def _spec(driver, component):
    found = [
        c.spec for c in driver.containers.values() if c.spec.label_dict().get(COMPONENT_LABEL) == component
    ]
    assert len(found) == 1, found
    return found[0]


def _link_api(sites, made):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == comp.LINK_HOST and request.url.port == comp.LINK_API_PORT
        assert (
            request.headers["authorization"].startswith("Bearer ")
            and len(request.headers["authorization"]) > 40
        )
        if request.url.path == "/api/pairing-codes":
            assert request.method == "POST"
            made.append(json.loads(request.content or b"{}"))
            return httpx.Response(200, json={"code": "KX7P-29QD-MV4A", "expires_at": "2026-11-15T00:30:00Z"})
        assert request.url.path == "/api/status"
        return httpx.Response(200, json={"overlay": comp.LINK_PREFIX, "sites": sites})

    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


@pytest.mark.req("V2-LINK-01")
def test_link_comes_with_the_farm_and_its_step_comes_before_adding_printers(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = _ready(installer)
    plan = iv.build_plan(installer.load())
    assert plan.components["link"].mode.value == "managed"
    ids = [s["id"] for s in view["steps"]]
    assert "openprinthq.printers" not in ids  # printers are added from the Printers page (B41)
    step = next(s for s in view["steps"] if s["id"] == "link.site")
    assert step["optional"] is True and step["after_apply"] is True

    other, *_ = make_installer(tmp_path / "no-farm")
    answers = _answers(ophq_choice="have")
    view = _ready(other, answers)
    assert "link" not in iv.build_plan(other.load()).components
    assert "link.site" not in [s["id"] for s in view["steps"]]


@pytest.mark.req("V2-LINK-02")
def test_the_link_server_runs_pinned_with_net_admin_alone_and_is_reached_at_link(tmp_path):
    installer, driver, _ = _install(tmp_path)
    spec = _spec(driver, "link")
    assert spec.image == comp.LINK_SERVER_IMAGE and "@sha256:" in spec.image
    assert spec.cap_drop == ("ALL",) and spec.cap_add == ("NET_ADMIN",)
    assert spec.ports == () and spec.aliases[0] == comp.LINK_HOST
    assert {m.target for m in spec.mounts} == {"/data"}
    token = installer.store.load_secrets().get(comp.LINK_ADMIN_TOKEN)
    assert spec.env_dict()["LINK_ADMIN_TOKEN"] == token and len(token) >= 32
    # And the read-only key the farm lists Link's printers with (B48), another secret.
    status = installer.store.load_secrets().get(comp.LINK_STATUS_TOKEN)
    assert spec.env_dict()["LINK_STATUS_TOKEN"] == status and len(status) >= 32 and status != token
    assert spec.env_dict()["LINK_PREFIX"] == "198.18.0.0/15"
    plan = installer.load().plan
    text = caddy.caddyfile(plan, installer.store.load_secrets())
    assert "@link path /link /link/*" in text
    assert f"reverse_proxy {comp.LINK_HOST}:{comp.LINK_PORT}" in text
    assert comp.LINK_PATH not in comp.guarded_paths(plan)  # The Link server checks each site's key itself


@pytest.mark.req("V2-LINK-02")
def test_an_existing_proxy_gets_link_on_a_host_port(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _ready(installer, _answers(proxy="have"))
    plan = iv.build_plan(installer.load())
    assert ("artisanhub-link", "/link") in [(n, p) for n, _, p, _ in proxyconf.apps(plan)]
    assert proxyconf.link_upstream(plan) == f"http://127.0.0.1:{comp.DEFAULT_LINK_HOST_PORT}"


@pytest.mark.req("V2-LINK-03")
def test_the_farms_printer_services_route_the_link_range_to_the_link_server_and_keep_it(tmp_path):
    installer, driver, _ = _install(tmp_path)
    plan = installer.load().plan
    via = driver.address(link.server_container(plan), network_name(plan))
    assert via
    routed = {
        name for name, cmd, privileged, _ in driver.execs if privileged and "ip route replace" in cmd[-1]
    }
    assert routed == set(link.consumers(plan))
    # The Link server's address can move when containers come and go: the check puts each route through where
    # it is now, as root, with a privileged exec of its own.
    driver.execs.clear()
    assert sorted(link.keep_routes(plan, driver)) == sorted(routed)
    for _name, cmd, privileged, user in driver.execs:
        if privileged:
            assert cmd == ("sh", "-c", f"ip route replace 198.18.0.0/15 via {via}") and user == "root"
    # In place: nothing more is done.
    for name in routed:
        driver.exec_answers[name] = lambda cmd, via=via: (0, f"198.18.0.0/15 via {via} dev eth0 \n")
    assert link.keep_routes(plan, driver) == []
    # A restarted container has lost it: put back.
    engine = link.consumers(plan)[0]
    driver.exec_answers[engine] = lambda cmd: (0, "")
    assert link.keep_routes(plan, driver) == [engine]
    assert not link.route_in_place("198.18.0.0/15 via 192.0.2.9 dev eth0", via)


@pytest.mark.req("V2-LINK-04")
def test_a_pairing_code_comes_with_the_hubs_address_and_the_docker_command(tmp_path):
    installer, _, _ = _install(tmp_path)
    made: list = []
    plain = installer._step_context  # noqa: SLF001

    def ctx(inst):
        base = plain(inst)
        base.http = _link_api([], made)
        return base

    installer._step_context = ctx  # noqa: SLF001
    got = installer.link_pairing_code()
    assert got["key"] == "KX7P-29QD-MV4A" and got["hub"] == f"https://{HUB}"
    assert got["expires_in_minutes"] == 30 and made
    command = got["command"]
    assert "--network host" in command and f"LINK_HUB=https://{HUB}" in command
    assert "LINK_PAIR_CODE=KX7P-29QD-MV4A" in command and command.endswith(comp.LINK_SITE_IMAGE)
    ways = {w["id"]: w for w in got["commands"]}
    assert list(ways) == ["windows", "mac", "docker"] and ways["docker"]["command"] == command
    assert ways["mac"]["command"] == f"sudo openprinthq-link connect https://{HUB} KX7P-29QD-MV4A"
    # Link's service on Windows reads these two from its settings file, and pairs again without site.json.
    for part in (f"'hub=https://{HUB}'", "'code=KX7P-29QD-MV4A'", "site.json", "Restart-Service"):
        assert part in ways["windows"]["command"]
    view = installer.view()
    assert [s["id"] for s in view["printer_sites"]] == ["link.site"]  # offered on the summary, optional
    assert "link.site" not in view["pending"]["later"]
    step = view["printer_sites"][0]
    assert step["action"]["path"] == "link/pairing-code"
    assert step["act"]["link"] == comp.LINK_RELEASES_URL


@pytest.mark.req("V2-LINK-05")
def test_the_step_passes_once_a_site_is_connected_and_lists_each_printers_address(tmp_path):
    installer, _, _ = _install(tmp_path)
    sites: list = []
    ctx = StepContext(
        data_dir=installer.settings.data_dir,
        secrets=installer.store.load_secrets(),
        http=_link_api(sites, []),
        plan=installer.load().plan,
    )
    result = evaluate_step("link.site", {}, ctx)
    assert not result.ok and result.error_code == "LINK_NO_SITE"
    sites.append({"id": "a1", "name": "Home", "connected": True, "printers": []})
    result = evaluate_step("link.site", {}, ctx)
    assert not result.ok and result.error_code == "LINK_NO_PRINTERS"
    sites[0]["printers"] = [
        {"overlay": "198.18.0.1", "ip": "192.0.2.60", "family": "bambu", "name": "P1S", "online": True},
        {"overlay": "198.18.0.2", "ip": "192.0.2.61", "family": "moonraker", "online": False},
    ]
    result = evaluate_step("link.site", {}, ctx)
    assert result.ok
    assert "P1S at Home" in result.detail and "192.0.2.60" not in result.detail
    assert "198.18" not in result.detail  # never shown (B43)


@pytest.mark.req("V2-LINK-08")
def test_a_lost_site_is_removed_by_its_id_and_its_printers_stay_in_the_farm(tmp_path):
    installer, _, _ = _install(tmp_path)
    sites = [
        {"id": "a1", "name": "Home", "connected": True, "paired_at": "2026-12-01T10:00:00Z",
         "printers": [{"overlay": "198.18.0.1", "ip": "192.0.2.60", "family": "bambu", "online": True}]},
        {"id": "b2", "name": "Garage", "connected": False, "printers": []},
    ]  # fmt: skip
    asked: list[str] = []
    farm_up = True

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host != comp.LINK_HOST:
            assert request.method == "GET"  # the farm's printers are left alone
            row = {"id": 4, "name": "P1S", "ip_address": "198.18.0.1", "connection_type": "bambu"}
            return httpx.Response(200, json=[row]) if farm_up else httpx.Response(502)
        token = installer.store.load_secrets().get(comp.LINK_ADMIN_TOKEN)
        assert request.headers["authorization"] == f"Bearer {token}"
        if request.method == "DELETE":
            asked.append(request.url.path)
            gone = request.url.path.rsplit("/", 1)[1]
            if gone not in [s["id"] for s in sites]:
                return httpx.Response(404, json={"error": "no such site"})
            sites[:] = [s for s in sites if s["id"] != gone]
            return httpx.Response(200, json={"removed": True})
        return httpx.Response(200, json={"sites": sites})

    plain = installer._step_context  # noqa: SLF001

    def ctx(inst):
        base = plain(inst)
        base.http = lambda: httpx.Client(transport=httpx.MockTransport(handler))
        return base

    installer._step_context = ctx  # noqa: SLF001
    view = installer.printers_view()
    assert view["sites_known"] is True
    assert [(s["id"], s["name"], s["in_farm"]) for s in view["sites"]] == [
        ("a1", "Home", ["P1S"]),
        ("b2", "Garage", []),
    ]
    got = installer.remove_link_site("a1")
    assert asked == ["/api/sites/a1"] and got["removed"] == {"id": "a1"}
    assert [s["id"] for s in got["printers"]["sites"]] == ["b2"]
    assert [p["name"] for p in got["printers"]["farm"]] == ["P1S"]  # still in the farm
    # One already gone counts as removed, and so does one removed while the farm does not answer.
    assert installer.remove_link_site("a1")["removed"] == {"id": "a1"}
    farm_up = False
    assert installer.remove_link_site("b2") == {"removed": {"id": "b2"}, "printers": None}
    assert sites == []
    asked.clear()
    for wrong in ("../pairing-codes", "a1/..", "", "A1", "a1\n"):
        with pytest.raises(InstallerError) as refused:
            installer.remove_link_site(wrong)
        assert refused.value.code == "LINK_SITE_UNKNOWN"
    assert asked == []


@pytest.mark.req("V2-LINK-06")
def test_a_full_backup_keeps_link_hubs_key_and_sites(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _ready(installer)
    plan = iv.build_plan(installer.load())
    assert "data/link-data.tar" in [i.name for i in backups.items(plan, "full")]


@pytest.mark.req("V2-LINK-07")
def test_the_farm_reads_links_printers_with_the_read_only_key_alone(tmp_path):
    installer, driver, _ = _install(tmp_path)
    secrets = installer.store.load_secrets()
    control = next(c.spec for c in driver.containers.values() if c.spec.aliases[0] == comp.OPHQ_CONTROL_HOST)
    env = control.env_dict()
    assert env["OPHQ_LINK_URL"] == comp.link_api_url()
    assert env["OPHQ_LINK_TOKEN"] == secrets.get(comp.LINK_STATUS_TOKEN)
    assert secrets.get(comp.LINK_ADMIN_TOKEN) not in env.values()

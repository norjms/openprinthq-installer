"""OrcaSlicer (round 30): the farm's one slicer, and the optional OrcaSlicer desktop in the browser, kept at
one version (V2-ORCA). Fakes only."""

import re

import pytest

from manager import authelia, backups
from manager import components as comp
from manager.apply.engine import network_name, own_network_name
from manager.driver.base import COMPONENT_LABEL, INSTALL_LABEL
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from tests.support.v1 import FakeLldap, make_installer, seeded
from tests.test_v1_ophq import FakeControlPlane

NEED = ComponentChoice(choice="need")
# One desktop everyone shares: what these tests check. A desktop per person is tests/test_v2_orca_people.py.
SHARED = ComponentChoice(choice="need", orcaslicer_desktops="shared")
SKIP = ComponentChoice(choice="skip")
HUB = "hub.workshop.lan"


def _answers(orca=SHARED, proxy=NEED, farm="need"):
    answers = {
        "database": NEED,
        "proxy": proxy,
        "spoolman": NEED,
        "openprinthq": ComponentChoice(choice=farm),
    }
    if orca is not None:
        answers["orcaslicer"] = orca
    return answers


def _ready(installer, answers):
    installer.preflight(None)
    installer.answer_access(False, HUB, "Test workshop")
    installer.continue_preflight()
    return installer.answer_components(answers)


def _install(tmp_path, answers=None):
    installer, driver, *_ = make_installer(tmp_path, auth=FakeLldap())
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    _ready(installer, answers or _answers())
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    return installer, driver


def _specs(driver, component):
    return {
        c.spec.aliases[0]: c.spec
        for c in driver.containers.values()
        if c.spec.label_dict().get(COMPONENT_LABEL) == component
    }


@pytest.mark.req("V2-ORCA-01")
def test_the_desktop_is_an_optional_question_left_unanswered_it_is_not_installed(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = _ready(installer, _answers(orca=None))
    question = next(q for q in view["components"]["questions"] if q["name"] == "orcaslicer")
    assert question["choices"] == ["need", "skip"]
    assert question["recommended"] is False
    assert "slices on the server" in question["skip_consequence"]
    assert view["components"]["answers"]["orcaslicer"]["choice"] == "skip"
    # Asked whichever the farm is: it is a slicer for anyone.
    installer2, *_ = make_installer(tmp_path / "w")
    installer2.preflight(None)
    installer2.answer_access(False, HUB, "Test workshop")
    installer2.continue_preflight()
    names = [q["name"] for q in installer2.view()["components"]["questions"]]
    assert "orcaslicer" in names


@pytest.mark.req("V2-ORCA-01")
def test_the_desktop_needs_the_proxy_the_installer_runs(tmp_path):
    installer, *_ = make_installer(tmp_path)
    with pytest.raises(InstallerError) as refused:
        _ready(installer, _answers(proxy=ComponentChoice(choice="have")))
    assert refused.value.code == "ORCASLICER_NEEDS_MANAGED_PROXY"


@pytest.mark.req("V2-ORCA-02")
def test_the_desktop_runs_pinned_under_the_hubs_name_and_publishes_nothing(tmp_path):
    installer, driver = _install(tmp_path)
    desktop = _specs(driver, "orcaslicer")["orcaslicer"]
    assert desktop.image == comp.ORCASLICER_DESKTOP_IMAGE and "@sha256:" in desktop.image
    env = desktop.env_dict()
    assert env["SUBFOLDER"] == "/apps/orcaslicer/"
    assert (env["PUID"], env["PGID"]) == ("1000", "1000")
    # In the OpenPrintHQ look, and hardened: it is reachable from the web.
    assert desktop.image.startswith("ghcr.io/norjms/openprinthq-orcaslicer:")
    assert env["DASHBOARD"] == "artisanhub-dashboard"
    assert env["HARDEN_DESKTOP"] == "true"
    assert "NO_DECOR" not in env, "OrcaSlicer keeps the web desktop's title bar, as upstream shows it"
    assert not desktop.ports, "reached only through the proxy"
    assert desktop.shm_size == 1024**3
    assert [m.target for m in desktop.mounts][0] == "/config"
    assert all("docker.sock" not in m.volume for m in desktop.mounts)


@pytest.mark.req("V2-ORCA-02")
def test_the_proxy_asks_authelia_before_the_desktop_and_only_owners_and_its_group_get_in(tmp_path):
    installer, driver = _install(tmp_path)
    text = seeded(driver, "proxy-config")["Caddyfile"]
    block = text.split("@apps_orcaslicer path /apps/orcaslicer /apps/orcaslicer/*\n")[1].split("\n\t}\n")[0]
    assert "forward_auth authelia:9091" in block
    assert "uri /authelia/api/authz/forward-auth" in block
    assert block.index("forward_auth") < block.index("reverse_proxy orcaslicer:3000")
    # The path goes to it whole, as SUBFOLDER expects: nothing strips it.
    assert "uri strip_prefix" not in block and "handle_path" not in block
    # The farm keeps its own forward-auth at its router, so the proxy only forwards to it.
    farm = text.split("@apps_farm path /apps/farm /apps/farm/*\n")[1].split("\n\t}\n")[0]
    assert "forward_auth" not in farm
    rules = authelia.configuration(installer.load().plan, installer.store.load_secrets()).split(
        "access_control:"
    )[1]
    assert "default_policy: deny" in rules
    orca = rules.split("^/apps/orcaslicer")[1].split("policy:")[0]
    subjects = orca.split("subject:\n")[1].split()
    assert " ".join(subjects) == (
        '- "group:hub-admins" - "group:openprinthq-owners" - ["group:orcaslicer-users", "group:hub-users"]'
    ), "who has it on People, for as long as they are in the hub"
    # The group is the desktop's alone: it opens nothing else.
    farm_rule = rules.split("^/apps/farm")[1].split("policy:")[0]
    assert "orcaslicer-users" not in farm_rule


def _existing_directory():
    """LLDAP as an installation from before V2-ORCA-05 left it: every group but the desktop's."""
    fake = FakeLldap()
    for group in ("hub-admins", "hub-users", "openprinthq-owners", "openprinthq-users"):
        fake.groups[group] = set()
    fake.groups["hub-admins"].add("owner")
    return fake


@pytest.mark.req("V2-ORCA-05")
def test_the_desktop_has_a_group_of_its_own_made_on_every_apply(tmp_path):
    from manager.apply.runner import run_apply

    fake = _existing_directory()
    installer, driver, *_ = make_installer(tmp_path, auth=fake)
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    _ready(installer, _answers())
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    assert authelia.ORCASLICER_GROUP == "orcaslicer-users"
    assert "group orcaslicer-users" in fake.changes
    # Nobody is put in it: the owners get in through their own groups, anyone else when the hub's owner
    # says.
    assert fake.groups["orcaslicer-users"] == set()
    assert "owner" not in fake.groups["orcaslicer-users"]
    # Applying again changes nothing, and keeps whoever the hub's owner added.
    fake.groups["orcaslicer-users"].add("riley")
    fake.changes.clear()
    assert run_apply(installer.load().plan, installer.apply_env(), None)["state"] == "done"
    assert fake.changes == [] and fake.groups["orcaslicer-users"] == {"riley"}


@pytest.mark.req("V2-ORCA-05")
def test_the_hub_is_told_the_group_only_with_the_desktop(tmp_path):
    def hub_env(driver):
        return next(c.spec for c in driver.containers.values() if c.spec.aliases[0] == "hub").env_dict()

    for name in ("with", "without"):
        (tmp_path / name).mkdir()
    _, driver = _install(tmp_path / "with")
    assert hub_env(driver)["HUB_ORCASLICER_GROUP"] == "orcaslicer-users"
    _, driver = _install(tmp_path / "without", _answers(orca=SKIP))
    assert "HUB_ORCASLICER_GROUP" not in hub_env(driver)


@pytest.mark.req("V2-ORCA-02")
def test_without_the_desktop_nothing_of_it_is_installed_or_routed(tmp_path):
    installer, driver = _install(tmp_path, _answers(orca=SKIP))
    assert _specs(driver, "orcaslicer") == {}
    assert "orcaslicer" not in seeded(driver, "proxy-config")["Caddyfile"]
    farm = _specs(driver, "openprinthq")["openprinthq-control-plane"].env_dict()
    assert "OPHQ_ORCASLICER_DESKTOP_URL" not in farm


@pytest.mark.req("V2-ORCA-03", "V2-ORCA-06")
def test_the_farm_shows_the_desktop_and_takes_its_plates_through_the_proxy(tmp_path):
    installer, driver = _install(tmp_path)
    farm = _specs(driver, "openprinthq")["openprinthq-control-plane"].env_dict()
    assert farm["OPHQ_ORCASLICER_DESKTOP_URL"] == f"https://{HUB}/apps/orcaslicer"
    # Through the proxy at the hub's name, on the proxy's print-host port, in plain HTTP so the
    # installation's own certificate authority never matters to the desktop; never past the proxy.
    assert farm["OPHQ_ORCASLICER_PRINTHOST_URL"] == f"http://{HUB}:8480/apps/farm/printhost"
    assert "openprinthq-router" not in farm["OPHQ_ORCASLICER_PRINTHOST_URL"]
    # And the farm slices with the same OrcaSlicer.
    slicer = _specs(driver, "openprinthq")["openprinthq-slicer"]
    assert slicer.image == comp.OPHQ_SLICER_IMAGE


@pytest.mark.req("V2-ORCA-03")
def test_the_full_backup_keeps_the_desktops_settings(tmp_path):
    installer, _ = _install(tmp_path)
    plan = installer.load().plan
    assert "data/orcaslicer-config.tar" not in [i.name for i in backups.items(plan, "databases")]
    assert "data/orcaslicer-config.tar" in [i.name for i in backups.items(plan, "full")]


def _version(image: str) -> str:
    # The desktop is tagged after the linuxserver.io release it is built from: <version>-ls<build>.
    match = re.match(r"^[^@]+:([0-9][0-9.]*)(?:-ls[0-9]+)?@sha256:[0-9a-f]{64}$", image)
    assert match, f"{image} is not pinned by version and digest"
    return match.group(1)


@pytest.mark.req("V2-ORCA-04")
def test_both_orcaslicer_images_are_one_version():
    assert _version(comp.OPHQ_SLICER_IMAGE) == comp.ORCASLICER_VERSION
    assert _version(comp.ORCASLICER_DESKTOP_IMAGE) == comp.ORCASLICER_VERSION
    assert comp.OPHQ_SLICER_IMAGE.startswith("ghcr.io/norjms/openprinthq-farm-slicer:")
    assert comp.ORCASLICER_DESKTOP_IMAGE.startswith("ghcr.io/norjms/openprinthq-orcaslicer:")


def _arm_installer(tmp_path):
    from manager.driver.base import HostInfo
    from tests.support.v1 import all_images_present

    driver = all_images_present()
    driver.host = HostInfo(
        engine_version="27.3.1",
        arch="aarch64",
        os="Linux",
        root_dir="/var/lib/docker",
        memory_bytes=4 * 1000**3,
    )
    installer, *_ = make_installer(tmp_path, driver=driver)
    return installer


@pytest.mark.req("V2-ORCA-01")
def test_the_farm_installs_on_arm_now_that_its_slicer_is_built_for_it(tmp_path):
    installer = _arm_installer(tmp_path)
    view = _ready(installer, _answers(orca=None))
    assert view["components"]["answers"]["openprinthq"]["choice"] == "need"
    arch = next(c for c in installer.view()["preflight"]["checks"] if c["id"] == "preflight.arch")
    assert "arm64" in str(arch) and "PRE_ARCH_ARM_NO_FARM" not in str(arch)


@pytest.mark.req("V2-ORCA-01")
def test_on_arm_the_desktop_is_offered_and_installs_like_anywhere_else(tmp_path):
    installer = _arm_installer(tmp_path)
    installer.preflight(None)
    arch = next(c for c in installer.view()["preflight"]["checks"] if c["id"] == "preflight.arch")
    assert "arm64" in str(arch) and "PRE_ARCH_ARM_NO_ORCASLICER" not in str(arch)
    installer.answer_access(False, HUB, "Test workshop")
    installer.continue_preflight()
    names = [q["name"] for q in installer.view()["components"]["questions"]]
    assert "orcaslicer" in names and "openprinthq" in names
    view = installer.answer_components(_answers(orca=SHARED))
    assert view["components"]["answers"]["orcaslicer"]["choice"] == SHARED.choice


@pytest.mark.req("V2-ORCA-01")
def test_on_amd64_the_desktop_is_offered_and_preflight_says_nothing_of_arm(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = _ready(installer, _answers(orca=None))
    assert "orcaslicer" in [q["name"] for q in view["components"]["questions"]]
    arch = next(c for c in installer.view()["preflight"]["checks"] if c["id"] == "preflight.arch")
    assert "PRE_ARCH_ARM_NO_ORCASLICER" not in str(arch)


@pytest.mark.req("V2-ORCA-04")
def test_the_bump_tool_moves_the_version_and_both_digests_together(monkeypatch, tmp_path):
    import orcaslicer_bump as bump

    text = comp_source = (bump.COMPONENTS).read_text(encoding="utf-8")
    farm, desktop = "a" * 64, "b" * 64
    after = bump.rewrite(text, "2.6.0", farm, desktop, "3")
    assert 'ORCASLICER_VERSION = "2.6.0"' in after
    assert f"openprinthq-farm-slicer:{{ORCASLICER_VERSION}}@sha256:{farm}" in after
    assert f"openprinthq-orcaslicer:{{ORCASLICER_VERSION}}-ls3@sha256:{desktop}" in after
    assert comp_source.count("\n") == after.count("\n"), "only the pins change"

    # A version only one of the two images has is refused, and nothing is written.
    target = tmp_path / "components.py"
    target.write_text(text, encoding="utf-8")
    monkeypatch.setattr(bump, "COMPONENTS", target)
    monkeypatch.setattr(bump, "desktop_build", lambda version: None)
    monkeypatch.setattr(bump, "digest", lambda repo, tag: farm)
    assert bump.main(["--version", "2.6.0", "--write"]) == 2
    assert target.read_text(encoding="utf-8") == text
    # Both published: both move.
    asked = []
    monkeypatch.setattr(bump, "desktop_build", lambda version: "3")
    monkeypatch.setattr(
        bump,
        "digest",
        lambda repo, tag: asked.append((repo, tag)) or (farm if repo == bump.FARM_REPO else desktop),
    )
    assert bump.main(["--version", "2.6.0", "--write"]) == 0
    assert 'ORCASLICER_VERSION = "2.6.0"' in target.read_text(encoding="utf-8")
    assert "openprinthq-orcaslicer:{ORCASLICER_VERSION}-ls3@" in target.read_text(encoding="utf-8")
    assert (bump.DESKTOP_REPO, "2.6.0-ls3") in asked


@pytest.mark.req("V2-SIGN-03")
def test_someone_authelia_refuses_at_the_desktop_is_sent_to_the_no_access_page(tmp_path):
    installer, driver = _install(tmp_path)
    text = seeded(driver, "proxy-config")["Caddyfile"]
    block = text.split("@apps_orcaslicer path /apps/orcaslicer /apps/orcaslicer/*\n")[1].split("\n\t}\n")[0]
    auth = block.split("forward_auth authelia:9091 {")[1].split("\n\t\t}")[0]
    assert "@denied status 403" in auth
    assert "handle_response @denied {" in auth
    assert "redir * /authelia/denied?app=OrcaSlicer 302" in auth


def _networks(driver, installer):
    plan = installer.load().plan
    return network_name(plan), own_network_name(plan, comp.ORCASLICER_NETWORK)


def _container(driver, alias):
    return next(c for c in driver.containers.values() if c.spec.aliases[0] == alias)


@pytest.mark.req("V2-ORCA-06")
def test_the_desktop_is_on_an_internal_network_of_its_own_which_only_the_proxy_joins(tmp_path):
    installer, driver = _install(tmp_path)
    stack, own = _networks(driver, installer)
    assert own == f"ahi-{installer.load().plan.install_id}-orcaslicer-net"
    # Made and labelled like the stack network, and internal: no route out of the machine.
    assert driver.networks[own] == driver.networks[stack]
    assert driver.network_options[own][0] is True
    assert driver.network_options[stack][0] is False
    desktop = _container(driver, "orcaslicer")
    assert desktop.spec.network == own and desktop.spec.extra_networks == ()
    assert set(desktop.networks) == {own}, "off the stack network"
    assert not desktop.spec.ports, "nothing published on the host"
    # Only the proxy joins it, where the hub's name is the proxy, and the router to the internet, under no
    # name (V2-ORCA-13).
    members = {c.spec.aliases[0] for c in driver.containers.values() if own in c.networks}
    # And, with OpenPrintHQ Link, the Link server, for its printers only (V2-ORCA-14).
    assert members - {comp.LINK_HOST} == {"orcaslicer", "caddy", comp.ORCASLICER_EGRESS_HOST}
    caddy = _container(driver, "caddy")
    assert caddy.spec.network == stack
    assert caddy.spec.extra_networks == ((own, (HUB,)),)
    assert caddy.networks[own] == (caddy.spec.name, HUB)
    # Nothing that listens without a sign-in of its own is on it.
    for alias in ("postgres", "lldap", "spoolman", "hub", "authelia", "openprinthq-engine",
                  "openprinthq-router", "openprinthq-control-plane"):  # fmt: skip
        assert own not in _container(driver, alias).networks, alias


@pytest.mark.req("V2-ORCA-06")
def test_the_desktop_streams_over_the_websocket_and_offers_no_webrtc(tmp_path):
    _, driver = _install(tmp_path)
    env = _container(driver, "orcaslicer").spec.env_dict()
    assert env["SELKIES_MODE"] == "websockets"
    assert env["SELKIES_ENABLE_DUAL_MODE"] == "false"


@pytest.mark.req("V2-ORCA-06")
def test_the_proxy_refuses_the_desktops_network_all_but_the_farms_print_host(tmp_path):
    installer, driver = _install(tmp_path)
    _, own = _networks(driver, installer)
    subnet = driver.network_options[own][1]
    assert comp.orcaslicer_subnet(installer.store.load_secrets()) == subnet
    text = seeded(driver, "proxy-config")["Caddyfile"]
    hub_site = text.split(f"https://{HUB} {{\n")[1].split("\n", 1)[1]  # after its certificate
    while hub_site.startswith("\trequest_header -"):  # what a request says about who sent it (V2-SIGN-05)
        hub_site = hub_site.split("\n", 1)[1]
    # First in the hub's site: from the desktop's network, everything but the print host is refused.
    refusal = f"\t@from_orcaslicer {{\n\t\tremote_ip {subnet}\n\t\tnot path /apps/farm/printhost/*\n\t}}\n"
    assert hub_site.startswith(refusal + "\thandle @from_orcaslicer {\n\t\trespond 403\n\t}\n"), hub_site[
        :400
    ]
    # The print host for the desktop: plain HTTP at the hub's name on a port of its own, the print host only,
    # only to the desktop's network, to the farm's router (which checks the print host's key).
    site = text.split(f"http://{HUB}:8480 {{\n")[1].split("\n}\n")[0]
    assert f"remote_ip {subnet}" in site and "path /apps/farm/printhost/*" in site
    assert "reverse_proxy openprinthq-router:80" in site
    assert site.rstrip().endswith("handle {\n\t\trespond 404\n\t}")
    # Q9: the farm's API for the OrcaSlicer add-on, from the desktop's network and only with a farm key.
    api = site.split("@farm_api {\n")[1].split("\t}\n")[0]
    assert f"remote_ip {subnet}" in api and "path /apps/farm/api/*" in api
    assert 'header Authorization "Bearer ophqk_*"' in api
    assert "handle @farm_api {\n\t\treverse_proxy openprinthq-router:80" in site
    # Never published on the host.
    assert _container(driver, "caddy").spec.ports == ((80, 80), (443, 443))


@pytest.mark.req("V2-ORCA-06")
def test_without_the_farm_the_desktops_network_is_refused_everything(tmp_path):
    installer, driver, *_ = make_installer(tmp_path, auth=FakeLldap())
    installer.preflight(None)
    installer.answer_access(False, HUB, "Test workshop")
    installer.continue_preflight()
    installer.answer_components({"database": NEED, "proxy": NEED, "spoolman": NEED, "orcaslicer": SHARED})
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    _, own = _networks(driver, installer)
    subnet = driver.network_options[own][1]
    text = seeded(driver, "proxy-config")["Caddyfile"]
    assert f"\t@from_orcaslicer {{\n\t\tremote_ip {subnet}\n\t}}\n" in text
    assert ":8480" not in text


@pytest.mark.req("V2-ORCA-06")
def test_an_existing_desktop_on_the_stack_network_is_moved_onto_its_own(tmp_path):
    from dataclasses import replace

    from manager.apply.runner import run_apply

    installer, driver = _install(tmp_path)
    stack, own = _networks(driver, installer)
    plan = installer.load().plan
    secrets = installer.store.load_secrets()
    # As an installation from before V2-ORCA-06 left it: the desktop on the stack network, the proxy on that
    # alone, no network of the desktop's own, and no subnet recorded.
    for alias in ("orcaslicer", "caddy"):
        old = _container(driver, alias)
        spec = replace(old.spec, network=stack, extra_networks=()).with_spec_label()
        driver.remove(old.spec.name)
        driver.create_container(spec)
        driver.start(spec.name)
    # Nor the desktops' router, which came later (V2-ORCA-13).
    driver.remove(_container(driver, comp.ORCASLICER_EGRESS_HOST).spec.name)
    for c in list(driver.containers.values()):
        if own in c.networks:
            driver.disconnect(own, c.spec.name)  # the Link server, which joins it for its printers (B46)
    driver.remove_network(own)
    secrets.discard(comp.ORCASLICER_SUBNET)
    installer.store.save_secrets(secrets)
    assert set(_container(driver, "orcaslicer").networks) == {stack}

    assert run_apply(plan, installer.apply_env(), None)["state"] == "done"
    desktop = _container(driver, "orcaslicer")
    assert set(desktop.networks) == {own} and driver.network_options[own][0] is True
    caddy = _container(driver, "caddy")
    assert set(caddy.networks) == {stack, own}
    subnet = driver.network_options[own][1]
    assert comp.orcaslicer_subnet(installer.store.load_secrets()) == subnet
    assert f"remote_ip {subnet}" in seeded(driver, "proxy-config")["Caddyfile"]

    # Applying again changes nothing.
    before = {name: (c.spec.spec_hash(), tuple(sorted(c.networks))) for name, c in driver.containers.items()}
    driver.calls.clear()
    assert run_apply(plan, installer.apply_env(), None)["state"] == "done"
    after = {name: (c.spec.spec_hash(), tuple(sorted(c.networks))) for name, c in driver.containers.items()}
    assert after == before
    assert not [call for call in driver.calls if call[0] in ("create_network", "remove_network", "remove")
                and "-seed" not in call[1]]  # fmt: skip


@pytest.mark.req("V2-ORCA-06")
def test_a_desktop_with_the_right_spec_but_on_the_stack_network_is_replaced(tmp_path):
    from manager.apply.runner import run_apply

    installer, driver = _install(tmp_path)
    stack, own = _networks(driver, installer)
    desktop = _container(driver, "orcaslicer")
    driver.connect(stack, desktop.spec.name)
    assert run_apply(installer.load().plan, installer.apply_env(), None)["state"] == "done"
    assert set(_container(driver, "orcaslicer").networks) == {own}


@pytest.mark.req("V2-ORCA-06")
def test_a_subnet_from_an_older_backup_is_replaced_by_the_networks_own(tmp_path):
    from manager.apply.runner import run_apply

    installer, driver = _install(tmp_path)
    _, own = _networks(driver, installer)
    secrets = installer.store.load_secrets()
    secrets.put(comp.ORCASLICER_SUBNET, "203.0.113.0/24")
    installer.store.save_secrets(secrets)
    assert run_apply(installer.load().plan, installer.apply_env(), None)["state"] == "done"
    subnet = driver.network_options[own][1]
    assert comp.orcaslicer_subnet(installer.store.load_secrets()) == subnet
    text = seeded(driver, "proxy-config")["Caddyfile"]
    assert "203.0.113.0/24" not in text and f"remote_ip {subnet}" in text


@pytest.mark.req("V2-ORCA-06")
def test_a_network_made_with_a_route_out_is_made_again_internal(tmp_path):
    from manager.apply.runner import run_apply

    installer, driver = _install(tmp_path)
    _, own = _networks(driver, installer)
    driver.network_options[own] = (False, driver.network_options[own][1])
    assert run_apply(installer.load().plan, installer.apply_env(), None)["state"] == "done"
    assert driver.network_options[own][0] is True
    assert set(_container(driver, "orcaslicer").networks) == {own}
    assert own in _container(driver, "caddy").networks


@pytest.mark.req("V2-ORCA-06")
def test_without_the_desktop_there_is_no_network_of_its_own_and_no_subnet(tmp_path):
    installer, driver = _install(tmp_path, _answers(orca=SKIP))
    plan = installer.load().plan
    assert own_network_name(plan, comp.ORCASLICER_NETWORK) not in driver.networks
    assert [n.name for n in driver.list_networks({INSTALL_LABEL: plan.install_id})] == [network_name(plan)]
    assert _container(driver, "caddy").spec.extra_networks == ()
    assert not installer.store.load_secrets().has(comp.ORCASLICER_SUBNET)


@pytest.mark.req("V2-ORCA-06")
def test_an_unreadable_subnet_stops_the_apply_with_its_own_code(tmp_path):
    from manager.apply.runner import run_apply

    installer, driver = _install(tmp_path)
    _, own = _networks(driver, installer)
    driver.network_options[own] = (True, "")
    result = run_apply(installer.load().plan, installer.apply_env(), None)
    assert result["state"] == "failed"
    assert "ORCASLICER_NETWORK_UNREADABLE" in str(result)


def _hub_spec(driver, alias):
    return next(c.spec for c in driver.containers.values() if c.spec.aliases[0] == alias)


@pytest.mark.req("V2-ORCA-07")
def test_the_desktop_has_the_library_read_only_and_its_files_under_the_file_panel(tmp_path):
    installer, driver = _install(tmp_path)
    plan = installer.load().plan
    desktop = _specs(driver, "orcaslicer")["orcaslicer"]
    base = f"ahi-{plan.install_id}"
    mounts = {m.target: m for m in desktop.mounts}
    assert set(mounts) == {
        "/config",
        "/config/Files/Library",
        "/config/Files/Send to hub",
        "/config/Files/From the farm",
    }
    # Its settings stay where they were, so an existing desktop keeps its printers and profiles.
    assert mounts["/config"].volume == f"{base}-orcaslicer-config" and not mounts["/config"].read_only
    # The hub's library, the one GyroidHub reads: hub and GyroidHub files both, and never written to.
    library = mounts["/config/Files/Library"]
    assert library.volume == f"{base}-hub-library" and library.read_only
    models = _specs(driver, "models")["models"]
    assert library.volume in [m.volume for m in models.mounts]
    outbox = mounts["/config/Files/Send to hub"]
    assert outbox.volume == f"{base}-orcaslicer-outbox" and not outbox.read_only
    # Selkies' file panel serves the same folder: uploads from the browser land there, downloads come from it.
    assert desktop.env_dict()["FILE_MANAGER_PATH"] == "/config/Files"
    # Nothing else of the stack: no database, no hub data, no socket.
    assert all(m.volume.startswith(base) for m in desktop.mounts)
    assert not any(m.volume.endswith(("-hub-data", "-database-data")) for m in desktop.mounts)


@pytest.mark.req("V2-ORCA-08")
def test_only_the_hubs_worker_mounts_the_outbox_and_is_told_where_it_is(tmp_path):
    installer, driver = _install(tmp_path)
    plan = installer.load().plan
    outbox = f"ahi-{plan.install_id}-orcaslicer-outbox"
    worker = _hub_spec(driver, "hub-worker")
    found = [m for m in worker.mounts if m.volume == outbox]
    assert [(m.target, m.read_only) for m in found] == [("/srv/orcaslicer-outbox/shared", False)]
    assert worker.env_dict()["HUB_ORCASLICER_OUTBOX"] == "/srv/orcaslicer-outbox"
    # The hub's web server does not take files in, so it has no reason to hold the outbox.
    assert outbox not in [m.volume for m in _hub_spec(driver, "hub").mounts]
    # Nor does anything else.
    holders = {
        c.spec.aliases[0] for c in driver.containers.values() if outbox in [m.volume for m in c.spec.mounts]
    }
    assert holders == {"orcaslicer", "hub-worker"}


@pytest.mark.req("V2-ORCA-08")
def test_without_the_desktop_there_is_no_outbox(tmp_path):
    installer, driver = _install(tmp_path, _answers(orca=SKIP))
    worker = _hub_spec(driver, "hub-worker")
    assert not any("orcaslicer" in m.volume for m in worker.mounts)
    assert "HUB_ORCASLICER_OUTBOX" not in worker.env_dict()
    assert not any("orcaslicer" in v for v in driver.volumes)


@pytest.mark.req("V2-ORCA-08")
def test_the_full_backup_keeps_what_is_waiting_in_the_outbox(tmp_path):
    installer, _ = _install(tmp_path)
    plan = installer.load().plan
    assert "data/orcaslicer-outbox.tar" not in [i.name for i in backups.items(plan, "databases")]
    assert "data/orcaslicer-outbox.tar" in [i.name for i in backups.items(plan, "full")]


@pytest.mark.req("V2-ORCA-15")
def test_the_farm_writes_to_the_desktops_inbox_which_the_desktop_reads(tmp_path):
    from manager import desktop_mounts as dm

    installer, driver = _install(tmp_path)
    plan = installer.load().plan
    base = f"ahi-{plan.install_id}"
    desktop = _specs(driver, "orcaslicer")["orcaslicer"]
    inbox = {m.target: m for m in desktop.mounts}["/config/Files/From the farm"]
    control = _specs(driver, "openprinthq")[comp.OPHQ_CONTROL_HOST]
    farm = {m.target: m for m in control.mounts}
    assert farm[dm.FARM_INBOX_SHARED].volume == inbox.volume == f"{base}-orcaslicer-inbox"
    assert not farm[dm.FARM_INBOX_SHARED].read_only and not inbox.read_only
    env = control.env_dict()
    assert env["OPHQ_ORCASLICER_INBOX"] == dm.FARM_INBOX
    assert "OPHQ_ORCASLICER_DESKTOPS" not in env  # one desktop everyone shares
    # The inbox is all the farm gets of the desktop: no settings, no library, no outbox.
    assert {m.volume for m in control.mounts} == {f"{base}-orcaslicer-inbox"}


@pytest.mark.req("V2-ORCA-15")
def test_with_a_desktop_each_the_farm_has_the_peoples_inbox_and_says_so(tmp_path, monkeypatch):
    from manager import desktop_mounts as dm

    installer, _ = _install(tmp_path)
    plan = installer.load().plan
    monkeypatch.setattr(comp, "per_person", lambda plan: True)
    mounts = {m.target: m.source for m in dm.farm_inbox_mounts(plan, None)}
    assert mounts == {dm.FARM_INBOX_SHARED: dm.SRC_INBOX, dm.FARM_INBOX_PEOPLE: dm.SRC_INBOX_PEOPLE}
    assert comp._ophq_control_env(plan)["OPHQ_ORCASLICER_DESKTOPS"] == comp.DESKTOPS_PER_PERSON  # noqa: SLF001

"""Desktop apps (V2-APPS): one engine, OrcaSlicer's, and a catalog of the apps it runs (manager.desktop_apps,
decisions 214 to 217). OrcaSlicer keeps every name it had; Bambu Studio is the second app, asked, installed,
guarded and given desktops per person the same way, each app apart from the other. Fakes only."""

import ipaddress

import pytest
from fastapi.testclient import TestClient

from manager import authelia, caddy, desktops
from manager import components as comp
from manager import desktop_mounts as dm
from manager.apply.engine import own_network_name
from manager.desktop_apps import CATALOG
from manager.desktop_gate import create_gate_app
from manager.driver.base import COMPONENT_LABEL, DESKTOP_LABEL
from manager.errors import InstallerError
from manager.interview import ComponentChoice, ExpressAnswers
from tests.support.v1 import FakeLldap, all_images_present, make_installer
from tests.test_v1_ophq import FakeControlPlane

NEED = ComponentChoice(choice="need")
SKIP = ComponentChoice(choice="skip")
PER_PERSON = ComponentChoice(choice="need", orcaslicer_desktops="per-person")
SHARED = ComponentChoice(choice="need", orcaslicer_desktops="shared")
HUB = "hub.workshop.lan"
BAMBU = CATALOG["bambustudio"]
ORCA = CATALOG["orcaslicer"]


def _answers(bambu=SHARED, orca=SKIP, proxy=NEED):
    return {"database": NEED, "proxy": proxy, "spoolman": NEED, "openprinthq": NEED, "orcaslicer": orca,
            "bambustudio": bambu}  # fmt: skip


def _install(tmp_path, bambu=SHARED, orca=SKIP):
    driver = all_images_present()
    driver.images.update({comp.ORCASLICER_DESKTOP_IMAGE, comp.BAMBUSTUDIO_IMAGE})
    lldap = FakeLldap()
    installer, driver, *_ = make_installer(tmp_path, driver=driver, auth=lldap)
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    installer.preflight(None)
    installer.answer_access(False, HUB, "Test workshop")
    installer.continue_preflight()
    installer.answer_components(_answers(bambu, orca))
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    lldap.users["riley"] = "riley@example.com"
    for group in (authelia.USER_GROUP, BAMBU.group):
        lldap.groups.setdefault(group, set()).add("riley")
    lldap.users["sam"] = "sam@example.com"
    lldap.groups.setdefault(authelia.USER_GROUP, set()).add("sam")
    return installer, driver, lldap


@pytest.mark.req("V2-APPS-01")
def test_orcaslicer_keeps_every_name_it_had():
    assert ORCA.path == comp.ORCASLICER_PATH and ORCA.gate_path == comp.DESKTOP_GATE_PATH
    assert ORCA.host == comp.ORCASLICER_HOST and ORCA.network == comp.ORCASLICER_NETWORK
    assert ORCA.gate_network == comp.ORCASLICER_GATE_NETWORK
    assert (ORCA.egress_host, ORCA.egress_network) == (
        comp.ORCASLICER_EGRESS_HOST,
        comp.ORCASLICER_EGRESS_NETWORK,
    )
    assert ORCA.desk_alias == comp.ORCASLICER_DESK_ALIAS and ORCA.group == authelia.ORCASLICER_GROUP
    assert (ORCA.subnet_ref, ORCA.pool_ref) == (comp.ORCASLICER_SUBNET, comp.ORCASLICER_POOL)
    assert desktops.gate_alias(ORCA) == comp.DESKTOP_GATE_HOST
    assert comp._desktop_env(ORCA)["TITLE"] == "OrcaSlicer"  # noqa: SLF001


@pytest.mark.req("V2-APPS-01")
def test_each_app_is_a_question_left_out_unless_chosen_and_not_in_an_express_install(tmp_path):
    for app in CATALOG.values():
        info = comp.COMPONENTS[app.id]
        assert info.choices == ("need", "skip") and not info.recommended
        assert app.id in comp.CATALOGUE
    installer, *_ = make_installer(tmp_path)
    installer.preflight(None)
    installer.answer_access(False, HUB, "Test workshop")
    installer.continue_preflight()
    view = installer.answer_components(
        {"database": NEED, "proxy": NEED, "spoolman": NEED, "openprinthq": NEED}
    )
    assert view["components"]["answers"]["bambustudio"]["choice"] == "skip"
    express = ExpressAnswers(shop_name="x", hub_hostname=HUB, store_hostname="s.example.org", username="o",
                             name="O", email="o@example.org", password="p").components()  # fmt: skip
    assert express["bambustudio"].choice == "skip" and express["orcaslicer"].choice == "need"


@pytest.mark.req("V2-APPS-01")
def test_an_app_needs_the_proxy_the_installer_runs(tmp_path):
    installer, *_ = make_installer(tmp_path)
    installer.preflight(None)
    installer.answer_access(False, HUB, "Test workshop")
    installer.continue_preflight()
    have = ComponentChoice(choice="have")
    with pytest.raises(InstallerError) as caught:
        installer.answer_components(_answers(proxy=have))
    assert caught.value.code == "DESKTOP_APP_NEEDS_MANAGED_PROXY"


@pytest.mark.req("V2-APPS-02")
def test_a_shared_app_desktop_runs_alone_on_its_own_network_behind_the_sign_in(tmp_path):
    installer, driver, lldap = _install(tmp_path)
    plan = installer.load().plan
    secrets = installer.store.load_secrets()
    box = driver.containers[f"ahi-{plan.install_id}-bambustudio-bambustudio"].spec
    assert box.image == comp.BAMBUSTUDIO_IMAGE and box.ports == ()
    env = box.env_dict()
    assert env["SUBFOLDER"] == "/apps/bambustudio/" and env["TITLE"] == "Bambu Studio"
    assert env["HARDEN_DESKTOP"] == "true"
    net = own_network_name(plan, BAMBU.network)
    assert box.network == net and driver.network_options[net][0] is True, "internal"
    mounts = {m.target: m for m in box.mounts}
    assert mounts[dm.CONFIG].volume == f"ahi-{plan.install_id}-bambustudio-config"
    assert mounts[dm.LIBRARY].read_only and dm.INBOX not in mounts, "the farm opens files in OrcaSlicer alone"
    assert mounts[dm.OUTBOX].volume == f"ahi-{plan.install_id}-orcaslicer-outbox", "one outbox for every app"
    router = driver.containers[f"ahi-{plan.install_id}-bambustudio-bambustudio-egress"].spec
    assert router.image == comp.BAMBUSTUDIO_IMAGE and router.cap_add == ("NET_ADMIN",)
    # Nothing of OrcaSlicer's without it.
    assert not any("-orcaslicer-orcaslicer" in n for n in driver.containers)
    # The proxy: its path behind Authelia, and everything from its network refused.
    text = caddy.caddyfile(plan, secrets)
    route = text[text.index("@apps_bambustudio path /apps/bambustudio /apps/bambustudio/*") :]
    route = route[: route.index("\n\t}\n")]
    assert "forward_auth" in route and "reverse_proxy bambustudio:3000" in route
    subnet = comp.app_subnet(secrets, BAMBU)
    assert subnet and f"@from_bambustudio remote_ip {subnet}\n" in text
    # LLDAP has its group, which Authelia lets in with the owners, and no one else.
    assert BAMBU.group in lldap.groups
    config = authelia.configuration(plan, secrets)
    rule = config[config.index("^/apps/bambustudio") :]
    rule = rule[: rule.index("policy:")]
    for owners in (authelia.ADMIN_GROUP, authelia.OPHQ_OWNER_GROUP):
        assert f'        - "group:{owners}"\n' in rule
    assert f'        - ["group:{BAMBU.group}", "group:hub-users"]\n' in rule, "both, not either"
    assert rule.count("        - ") == 3, "nobody else"
    hub = next(c.spec for c in driver.containers.values() if c.spec.name.endswith("-hub-hub"))
    assert hub.env_dict()["HUB_ORCASLICER_OUTBOX"] == dm.HUB_OUTBOX


@pytest.mark.req("V2-APPS-03")
def test_per_person_desktops_of_each_app_are_their_own(tmp_path):
    installer, driver, _ = _install(tmp_path, bambu=PER_PERSON, orca=PER_PERSON)
    plan = installer.load().plan
    secrets = installer.store.load_secrets()
    bambu = installer.app_desktops["bambustudio"]
    assert bambu.app is BAMBU and installer.desktops.app is ORCA
    # Each app's people come from a range of its own.
    pools = comp.app_pool(secrets, BAMBU), comp.app_pool(secrets, ORCA)
    assert all(pools) and not ipaddress.ip_network(pools[0]).overlaps(ipaddress.ip_network(pools[1]))
    state = bambu.start("riley")
    assert state["state"] in ("starting", "ready")
    name = desktops.container_name(plan, "riley", BAMBU)
    assert name == f"ahi-{plan.install_id}-bambustudio-desk-riley"
    spec = driver.containers[name].spec
    assert spec.image == comp.BAMBUSTUDIO_IMAGE and spec.aliases == ("bambustudio-desk-riley",)
    assert spec.label_dict()[COMPONENT_LABEL] == "bambustudio" and spec.label_dict()[DESKTOP_LABEL] == "riley"
    mounts = {m.target: m.volume for m in spec.mounts}
    assert mounts[dm.CONFIG] == f"ahi-{plan.install_id}-bambustudio-home-riley"
    net = desktops.network_name(plan, "riley", BAMBU)
    assert ipaddress.ip_network(driver.network_options[net][1]).subnet_of(ipaddress.ip_network(pools[0]))
    assert desktops.router_container(plan, BAMBU) in {
        n for n, c in driver.containers.items() if net in c.networks
    }
    # OrcaSlicer's manager neither sees nor stops it; Riley has no OrcaSlicer desktop.
    assert installer.desktops.running(plan, driver) == {}
    installer.desktops.tick()
    assert name in driver.containers
    with pytest.raises(InstallerError):
        installer.desktops.start("riley")
    # Only the owners and its own group: Sam may not.
    with pytest.raises(InstallerError) as caught:
        bambu.start("sam")
    assert caught.value.code == "ORCASLICER_DESKTOP_NOT_ALLOWED"
    # The proxy sends each app to its own gate.
    text = caddy.caddyfile(plan, secrets)
    calls = text[text.index(f"@bambustudio_gate path {BAMBU.gate_path} {BAMBU.gate_path}/*") :]
    calls = calls[: calls.index("\n\t}\n")]
    assert f"reverse_proxy {comp.DESKTOP_GATE_HOST}-bambustudio:{comp.DESKTOP_GATE_PORT}" in calls
    assert f"rewrite * {BAMBU.gate_path}/page" in text and f"@desk_down_bambustudio path {BAMBU.path}" in text
    # The gate's page names the app and sends a person back to its path.
    gate = TestClient(create_gate_app(bambu))
    page = gate.get(f"{BAMBU.gate_path}/page", headers={"Remote-User": "riley"})
    assert "Bambu Studio is starting for you" in page.text
    back = gate.get(BAMBU.gate_path, headers={"Remote-User": "riley"}, follow_redirects=False)
    assert back.headers["location"] == f"{BAMBU.path}/"
    bambu.stop("riley", by="riley")
    assert name not in driver.containers


@pytest.mark.req("V2-APPS-04")
def test_the_summary_adds_and_takes_away_apps_keeping_their_files(tmp_path):
    installer, driver, _ = _install(tmp_path, bambu=SKIP, orca=SHARED)
    plan = installer.load().plan
    view = installer.view(installer.load())
    apps = {a["id"]: a for a in view["apps"]}
    assert apps["bambustudio"]["installed"] is False and apps["orcaslicer"]["desktops"] == "shared"
    box = f"ahi-{plan.install_id}-bambustudio-bambustudio"
    assert box not in driver.containers
    view = installer.change_apps({"orcaslicer": "shared", "bambustudio": "shared"}, background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    assert box in driver.containers
    apps = {a["id"]: a for a in view["apps"]}
    assert (
        apps["bambustudio"]["installed"] and apps["bambustudio"]["url"] == f"https://{HUB}/apps/bambustudio/"
    )
    # Taken away: its containers go, its settings stay.
    view = installer.change_apps({"orcaslicer": "shared"}, background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    assert box not in driver.containers
    assert f"ahi-{plan.install_id}-bambustudio-config" in {v for v in driver.volumes}
    for wrong in ({"nope": "shared"}, {"bambustudio": "everyone"}):
        with pytest.raises(InstallerError) as caught:
            installer.change_apps(wrong, background=False)
        assert caught.value.code == "INTERVIEW_ANSWER_INVALID"


@pytest.mark.req("V2-APPS-04")
def test_apps_change_only_once_installed(tmp_path):
    installer, *_ = make_installer(tmp_path)
    with pytest.raises(InstallerError) as caught:
        installer.change_apps({"bambustudio": "shared"}, background=False)
    assert caught.value.code == "INTERVIEW_WRONG_STAGE"


@pytest.mark.req("V2-APPS-05")
def test_the_hub_is_told_the_apps_at_every_apply(tmp_path):
    driver = all_images_present()
    driver.images.update({comp.ORCASLICER_DESKTOP_IMAGE, comp.BAMBUSTUDIO_IMAGE})
    installer, driver, hub, _ = make_installer(tmp_path, driver=driver, auth=FakeLldap())
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    installer.preflight(None)
    installer.answer_access(False, HUB, "Test workshop")
    installer.continue_preflight()
    installer.answer_components(_answers(bambu=SHARED, orca=SHARED))
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    assert hub.apps == [
        {"id": "orcaslicer", "title": "OrcaSlicer", "craft": "3d_printing", "path": "/apps/orcaslicer",
         "experimental": False, "shared": True},
        {"id": "bambustudio", "title": "Bambu Studio", "craft": "3d_printing", "path": "/apps/bambustudio",
         "experimental": False, "shared": True},
    ]  # fmt: skip
    installer.change_apps({"orcaslicer": "shared"}, background=False)
    assert hub.app_changes[-1] == ["orcaslicer"]


@pytest.mark.req("V2-APPS-01")
def test_every_app_has_a_pinned_image_and_arm_machines_are_offered_only_what_runs_there():
    for app in CATALOG.values():
        image = comp.app_image(None, app.id)
        assert "@sha256:" in image and len(image.rsplit(":", 1)[1]) == 64, app.id
    on_arm = comp.components_for(arm=True)
    assert "prusaslicer" in on_arm and "orcaslicer" in on_arm and "bambustudio" not in on_arm
    assert {"prusaslicer", "bambustudio"} <= set(comp.components_for(arm=False))


@pytest.mark.req("V2-APPS-04")
@pytest.mark.req("V2-APPS-06")
def test_the_summary_says_when_an_apps_craft_is_not_turned_on(tmp_path):
    installer, *_ = _install(tmp_path, bambu=SKIP, orca=SHARED)
    apps = {a["id"]: a for a in installer.view(installer.load())["apps"]}
    # 3D printing is always part of the hub; the Wine apps are in crafts the owner turns on.
    assert apps["orcaslicer"]["craft_on"] is True
    assert apps["bambusuite"]["craft"] == "laser" and apps["bambusuite"]["craft_on"] is False
    assert apps["eufymakestudio"]["craft"] == "graphic_art" and apps["eufymakestudio"]["experimental"] is True
    state = installer.load()
    state.crafts = ["graphic_art"]
    installer.save(state)
    apps = {a["id"]: a for a in installer.view(installer.load())["apps"]}
    assert apps["eufymakestudio"]["craft_on"] is True and apps["bambusuite"]["craft_on"] is False
    assert {CATALOG[a].kind for a in ("bambusuite", "xtoolstudio", "eufymakestudio")} == {"wine"}
    assert apps["xtoolstudio"]["craft"] == "laser" and apps["xtoolstudio"]["experimental"] is True
    # Desktops reach public addresses only (V2-ORCA-13), and xTool's machines answer on the local network.
    assert "can't reach a laser on your own network" in apps["xtoolstudio"]["about"]

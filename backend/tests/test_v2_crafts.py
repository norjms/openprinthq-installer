"""Crafts (V2-CRAFT): what the shop makes. 3D printing always; Laser Crafting, Sublimation and Graphic Art
chosen with the components, sent to the hub, and changed from the summary. Laser Crafting installs OpenPrintHQ
Laser at /apps/laser behind the proxy's sign-in. Fakes only."""

import pytest

from manager import authelia
from manager import components as comp
from manager.driver.base import COMPONENT_LABEL
from manager.errors import InstallerError
from manager.interview import ComponentChoice, ExpressAnswers
from tests.support.v1 import FakeHub, FakeLldap, make_installer, seeded
from tests.test_v1_ophq import FakeControlPlane

NEED = ComponentChoice(choice="need")
HUB = "hub.workshop.lan"


def _answers(proxy=NEED):
    return {"database": NEED, "proxy": proxy, "spoolman": NEED, "openprinthq": NEED}


def _ready(installer, crafts=None, answers=None):
    installer.preflight(None)
    installer.answer_access(False, HUB, "Test workshop")
    installer.continue_preflight()
    return installer.answer_components(answers or _answers(), crafts)


def _install(tmp_path, crafts=None, hub=None):
    installer, driver, hub, _ = make_installer(tmp_path, auth=FakeLldap(), hub=hub)
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    _ready(installer, crafts)
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    return installer, driver, hub


def _laser(driver):
    return [c.spec for c in driver.containers.values() if c.spec.label_dict().get(COMPONENT_LABEL) == "laser"]


@pytest.mark.req("V2-CRAFT-01")
def test_the_crafts_are_asked_with_the_components_and_none_is_chosen_until_picked(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = _ready(installer)
    crafts = view["components"]["crafts"]
    assert [(c["name"], c["title"], c["chosen"]) for c in crafts] == [
        ("laser", "Laser Crafting", False),
        ("sublimation", "Sublimation", False),
        ("graphic_art", "Graphic Art", False),
    ]
    assert "/apps/laser" in crafts[0]["about"]
    assert view["access"]["laser_url"] is None
    assert installer.load().crafts == []


@pytest.mark.req("V2-CRAFT-01")
def test_chosen_crafts_are_kept_in_order_and_an_answer_without_crafts_keeps_them(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = _ready(installer, ["graphic_art", "laser"])
    assert [c["name"] for c in view["components"]["crafts"] if c["chosen"]] == ["laser", "graphic_art"]
    assert view["access"]["laser_url"] == f"https://{HUB}/apps/laser/"
    # A client from before crafts sends none: what was chosen stays.
    view = installer.answer_components(_answers())
    assert installer.load().crafts == ["laser", "graphic_art"]
    with pytest.raises(InstallerError) as bad:
        installer.answer_components(_answers(), ["laser", "pottery"])
    assert bad.value.code == "INTERVIEW_ANSWER_INVALID"
    assert installer.load().crafts == ["laser", "graphic_art"]


@pytest.mark.req("V2-CRAFT-03")
def test_laser_crafting_needs_the_proxy_the_installer_runs(tmp_path):
    installer, *_ = make_installer(tmp_path)
    with pytest.raises(InstallerError) as refused:
        _ready(installer, ["laser"], _answers(proxy=ComponentChoice(choice="have")))
    assert refused.value.code == "LASER_NEEDS_MANAGED_PROXY"
    # The crafts without tools to install need nothing of the proxy.
    installer2, *_ = make_installer(tmp_path / "b")
    view = _ready(installer2, ["sublimation"], _answers(proxy=ComponentChoice(choice="have")))
    assert [c["name"] for c in view["components"]["crafts"] if c["chosen"]] == ["sublimation"]


@pytest.mark.req("V2-CRAFT-03")
def test_without_laser_crafting_nothing_of_it_is_installed_or_routed(tmp_path):
    installer, driver, hub = _install(tmp_path)
    plan = installer.load().plan
    assert "laser" not in plan.components
    assert not any(k.startswith("craft_") for k in plan.features)
    assert _laser(driver) == []
    text = seeded(driver, "proxy-config")["Caddyfile"]
    assert "/apps/laser" not in text
    assert "/apps/laser" not in authelia.configuration(plan, installer.store.load_secrets())
    assert hub.crafts_on == []


@pytest.mark.req("V2-CRAFT-03")
def test_laser_crafting_installs_openprinthq_laser_pinned_behind_the_proxys_sign_in(tmp_path):
    installer, driver, hub = _install(tmp_path, ["laser", "sublimation"])
    plan = installer.load().plan
    assert plan.features["craft_laser"] and plan.features["craft_sublimation"]
    assert "craft_graphic_art" not in plan.features
    (spec,) = _laser(driver)
    assert spec.image == comp.LASER_IMAGE and "@sha256:" in spec.image
    assert spec.image.startswith("ghcr.io/norjms/openprinthq-laser:")
    assert not spec.ports, "reached only through the proxy"
    assert not spec.mounts, "it keeps nothing"
    text = seeded(driver, "proxy-config")["Caddyfile"]
    block = text.split("@apps_laser path /apps/laser /apps/laser/*\n")[1].split("\n\t}\n")[0]
    assert "forward_auth authelia:9091" in block
    assert block.index("forward_auth") < block.index("reverse_proxy laser:80")
    assert "handle_path" not in block and "strip_prefix" not in block, "the path goes to it whole"
    # The hub's people may use it, and no other login (V2-SIGN-06).
    rules = authelia.configuration(plan, installer.store.load_secrets()).split("access_control:")[1]
    laser = rules.split('"^/apps/laser([/?].*)?$"')[1].split("    - domain:")[0]
    assert laser.split() == [
        "subject:", "-", '"group:hub-admins"', "-", '"group:hub-users"', "policy:", "one_factor"
    ]  # fmt: skip


@pytest.mark.req("V2-CRAFT-02")
def test_the_hubs_first_setup_turns_the_chosen_crafts_on(tmp_path):
    installer, driver, hub = _install(tmp_path, ["laser", "graphic_art"])
    assert hub.initialize_calls == 1
    assert hub.crafts_on == ["laser", "graphic_art"]
    assert hub.craft_changes == [], "set at first setup, nothing to change after"


@pytest.mark.req("V2-CRAFT-02")
def test_on_a_hub_set_up_before_the_plans_crafts_are_turned_on_and_the_owners_kept(tmp_path):
    hub = FakeHub(complete=True, farm="openprinthq", crafts_on=["graphic_art"])
    installer, driver, _ = make_installer(tmp_path, auth=FakeLldap(), hub=hub)[:3]
    store = installer.store.load_secrets()
    store.put(comp.HUB_API_KEY, hub.key)
    installer.store.save_secrets(store)
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    _ready(installer, ["laser"])
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    assert hub.initialize_calls == 0
    # Laser Crafting on; Graphic Art, which the owner turned on in the hub, stays on.
    assert hub.crafts_on == ["laser", "graphic_art"]
    assert len(hub.craft_changes) == 1


@pytest.mark.req("V2-CRAFT-04")
def test_crafts_change_from_the_summary_and_laser_crafting_comes_and_goes(tmp_path):
    installer, driver, hub = _install(tmp_path)
    with pytest.raises(InstallerError) as early:
        make_installer(tmp_path / "x")[0].change_crafts(["laser"], background=False)
    assert early.value.code == "INTERVIEW_WRONG_STAGE"

    view = installer.change_crafts(["laser"], background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    assert len(_laser(driver)) == 1
    assert hub.crafts_on == ["laser"]
    assert view["stage"] == "summary"
    assert [c["name"] for c in view["components"]["crafts"] if c["chosen"]] == ["laser"]

    same = installer.change_crafts(["laser"], background=False)
    assert same["stage"] == "summary"

    view = installer.change_crafts(["sublimation"], background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    plan = installer.load().plan
    assert "laser" not in plan.components and plan.features.get("craft_sublimation")
    assert _laser(driver) == [], "taken out with the craft"
    assert "/apps/laser" not in seeded(driver, "proxy-config")["Caddyfile"]


@pytest.mark.req("V2-CRAFT-01")
def test_the_express_install_takes_the_crafts(tmp_path):
    fields = {
        "shop_name": "Test workshop",
        "hub_hostname": HUB,
        "away_from_home": False,
        "store_hostname": "shop.workshop.lan",
        "username": "owner",
        "name": "Owner",
        "email": "owner@workshop.lan",
        "password": "a long password here",
    }
    assert ExpressAnswers(**fields).crafts == []
    assert ExpressAnswers(**fields, crafts=["laser"]).crafts == ["laser"]
    with pytest.raises(ValueError):
        ExpressAnswers(**fields, crafts=["pottery"])

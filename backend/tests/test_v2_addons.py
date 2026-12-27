"""The hub's companions, handed off from the summary (V2-ADD-01 to V2-ADD-03), against the fake hub."""

import json

import pytest

from manager.errors import InstallerError
from tests.support.v1 import make_installer
from tests.test_v1_proxy import _answer


def _companion(view, step_id):
    return next(s for s in view["companions"] if s["id"] == step_id)


def _installed(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _answer(installer, away=True, host="hub.example.org")
    assert installer.start_apply(background=False)["stage"] == "summary"
    return installer, hub


@pytest.mark.req("V2-ADD-01")
def test_the_summary_offers_each_companion_and_nothing_before(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _answer(installer, away=True, host="hub.example.org")
    assert installer.view()["companions"] == []
    installer.start_apply(background=False)
    view = installer.view()
    assert [s["id"] for s in view["companions"]] == ["addon.orca", "addon.browser", "addon.phone"]
    orca = _companion(view, "addon.orca")
    assert orca["optional"] and orca["after_apply"] and orca["action"]["path"] == "addons/orca/key"
    assert "https://hub.example.org" in orca["explain"]
    browser = _companion(view, "addon.browser")
    assert browser["action"] is None and browser["act"]["link"] == "https://hub.example.org/add-on"
    # Companions are not the install's own steps, and never pending.
    assert not [s for s in view["steps"] if s["id"].startswith("addon.")]
    assert not [s for s in view["pending"]["later"] if s.startswith("addon.")]


@pytest.mark.req("V2-ADD-01", "V2-ADD-02")
def test_a_key_is_made_with_its_scopes_shown_once_and_the_step_passes_on_first_use(tmp_path):
    installer, hub = _installed(tmp_path)
    made = installer.addon_key("phone")
    assert made == {"key": "ahk_app_100", "hub": "https://hub.example.org", "name": "Phone app"}
    assert hub.app_keys[0]["scopes"] == ["read", "write"]
    assert hub.app_keys[0]["instance"] == "binds on first use"
    # The key itself is not kept anywhere the installer shows.
    assert "ahk_app_100" not in json.dumps(installer.view())
    view = installer.verify_step("addon.phone", {})
    assert _companion(view, "addon.phone")["result"]["error"]["code"] == "ADDON_NOT_USED_YET"
    hub.use_key(100)
    view = installer.verify_step("addon.phone", {})
    result = _companion(view, "addon.phone")["result"]
    assert result["status"] == "passed" and "2026-11-10 12:00 UTC" in result["detail"]


@pytest.mark.req("V2-ADD-02")
def test_making_the_key_again_replaces_and_revokes_the_last(tmp_path):
    installer, hub = _installed(tmp_path)
    installer.addon_key("orca")
    installer.addon_key("orca")
    assert [(k["id"], k["revoked"]) for k in hub.app_keys] == [(100, True), (101, False)]
    hub.use_key(100)
    view = installer.verify_step("addon.orca", {})
    assert _companion(view, "addon.orca")["result"]["error"]["code"] == "ADDON_NOT_USED_YET"
    hub.use_key(101)
    view = installer.verify_step("addon.orca", {})
    assert _companion(view, "addon.orca")["result"]["status"] == "passed"


@pytest.mark.req("V2-ADD-01", "V2-ADD-02")
def test_the_browser_add_on_passes_once_a_clip_key_made_in_the_hub_is_used(tmp_path):
    installer, hub = _installed(tmp_path)
    view = installer.verify_step("addon.browser", {})
    assert _companion(view, "addon.browser")["result"]["error"]["code"] == "ADDON_KEY_NOT_MADE"
    hub.app_keys.append({"id": 7, "scopes": ["clip"], "revoked": False, "last_used_at": None})
    view = installer.verify_step("addon.browser", {})
    assert _companion(view, "addon.browser")["result"]["error"]["code"] == "ADDON_NOT_USED_YET"
    hub.use_key(7)
    view = installer.verify_step("addon.browser", {})
    assert _companion(view, "addon.browser")["result"]["status"] == "passed"


@pytest.mark.req("V2-ADD-01")
def test_keys_wait_for_the_hub_and_only_known_companions_get_one(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _answer(installer, away=True, host="hub.example.org")
    with pytest.raises(InstallerError) as excinfo:
        installer.addon_key("orca")
    assert excinfo.value.code == "STEP_NOT_YET"
    installer.start_apply(background=False)
    with pytest.raises(InstallerError) as excinfo:
        installer.addon_key("browser")
    assert excinfo.value.code == "ADDON_UNKNOWN"


@pytest.mark.req("V2-ADD-03")
def test_the_hub_knows_the_phone_app_and_keeps_its_download_across_updates(tmp_path):
    installer, driver, *_ = make_installer(tmp_path)
    _answer(installer, away=True, host="hub.example.org")
    assert installer.start_apply(background=False)["stage"] == "summary"
    hub = next(c.spec for c in driver.containers.values() if c.spec.aliases[0] == "hub")
    env = hub.env_dict()
    assert env["HUB_APP_ID"] == "com.openprinthq.app"
    assert len(env["HUB_ANDROID_CERT_SHA256"].split(":")) == 32
    # In the hub's data volume, which an update keeps, and not in its container, which an update replaces.
    folder = env["HUB_ANDROID_APK_DIR"]
    assert folder == "/data/phone-app"
    assert any(m.target == "/data" for m in hub.mounts)

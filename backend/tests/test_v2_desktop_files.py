"""Files between people's computers and the desktops (V2-APPS-09): asked with the desktop apps, upload and
download by default, always set on every desktop (HARDEN_DESKTOP turns them off otherwise), changed on the
summary or in the hub's Settings, and kept the same in both. Fakes only."""

from types import SimpleNamespace

import pytest

from manager import components as comp
from manager.errors import InstallerError
from tests.support.api import signed_in
from tests.test_v2_apps import HUB, SHARED, SKIP, _answers, _install


def _env(driver, plan, app="bambustudio"):
    return dict(driver.containers[f"ahi-{plan.install_id}-{app}-{app}"].spec.env)


@pytest.mark.req("V2-APPS-09")
def test_the_choice_and_what_it_sets_on_a_desktop():
    assert comp.desktop_files(None) == "both"
    for value, transfers, panel in (
        ("both", "upload,download", "true"),
        ("download", "download", "true"),
        ("upload", "upload", "true"),
        ("off", "", "false"),
    ):
        features = comp.with_desktop_files({"away_from_home": False}, value)
        assert features["away_from_home"] is False
        env = comp.files_env(value)
        assert env == {"SELKIES_FILE_TRANSFERS": transfers, "SELKIES_UI_SIDEBAR_SHOW_FILES": panel}
        # A plan that refuses nothing writes nothing down, so plans from before have both.
        assert (value == "both") == (not ({comp.FILES_NO_UPLOAD, comp.FILES_NO_DOWNLOAD} & set(features)))
        # Each choice reads back as itself, and replaces the one before.
        replaced = comp.with_desktop_files(comp.with_desktop_files({}, "off"), value)
        assert comp.desktop_files(SimpleNamespace(features=replaced)) == value  # type: ignore[arg-type]
    with pytest.raises(InstallerError):
        comp.with_desktop_files({}, "sometimes")


@pytest.mark.req("V2-APPS-09")
def test_a_new_install_lets_people_upload_and_download_on_every_desktop(tmp_path):
    installer, driver, _ = _install(tmp_path, orca=SHARED)
    plan = installer.load().plan
    assert comp.desktop_files(plan) == "both"
    for app in ("bambustudio", "orcaslicer"):
        env = _env(driver, plan, app)
        assert env["HARDEN_DESKTOP"] == "true"
        assert env["SELKIES_FILE_TRANSFERS"] == "upload,download"
        assert env["SELKIES_UI_SIDEBAR_SHOW_FILES"] == "true"
    assert installer.view(installer.load())["desktop_files"] == "both"


@pytest.mark.req("V2-APPS-09")
def test_the_interview_asks_it_and_the_plan_keeps_the_answer(tmp_path):
    from tests.support.v1 import FakeLldap, all_images_present, make_installer
    from tests.test_v1_ophq import FakeControlPlane

    driver = all_images_present()
    driver.images.update({comp.ORCASLICER_DESKTOP_IMAGE, comp.BAMBUSTUDIO_IMAGE})
    installer, driver, *_ = make_installer(tmp_path, driver=driver, auth=FakeLldap())
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    installer.preflight(None)
    installer.answer_access(False, HUB, "Test workshop")
    installer.continue_preflight()
    with pytest.raises(InstallerError):
        installer.answer_components(_answers(SHARED, SKIP), None, "sometimes")
    installer.answer_components(_answers(SHARED, SKIP), None, "download")
    assert installer.load().desktop_files == "download"
    # Left out, as an older screen sends it, the answer stays.
    installer.answer_components(_answers(SHARED, SKIP))
    assert installer.load().desktop_files == "download"
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    plan = installer.load().plan
    assert comp.desktop_files(plan) == "download"
    assert _env(driver, plan)["SELKIES_FILE_TRANSFERS"] == "download"


@pytest.mark.req("V2-APPS-09")
def test_the_owner_changes_it_on_the_summary_and_the_hub_is_told(tmp_path):
    installer, driver, _ = _install(tmp_path)
    hub = installer._hub  # noqa: SLF001
    # The hub has no choice yet: it is told the plan's.
    assert installer.sync_desktop_files() == "told" and hub.files == "both"
    assert installer.sync_desktop_files() == "same"
    view = installer.change_desktop_files("off", background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    plan = installer.load().plan
    env = _env(driver, plan)
    assert env["SELKIES_FILE_TRANSFERS"] == "" and env["SELKIES_UI_SIDEBAR_SHOW_FILES"] == "false"
    # Changed here since they last matched: the hub is told, not the other way round.
    assert installer.sync_desktop_files() == "told" and hub.files == "off"
    # The same choice again changes nothing.
    assert installer.change_desktop_files("off", background=False)["stage"] == "summary"


@pytest.mark.req("V2-APPS-09")
def test_a_change_in_the_hubs_settings_reaches_the_desktops(tmp_path):
    installer, driver, _ = _install(tmp_path)
    hub = installer._hub  # noqa: SLF001
    assert installer.sync_desktop_files() == "told"
    hub.files = "upload"  # the owner, in the hub's Settings
    assert installer.sync_desktop_files() == "applied"
    plan = installer.load().plan
    assert comp.desktop_files(plan) == "upload"
    assert _env(driver, plan)["SELKIES_FILE_TRANSFERS"] == "upload"
    assert hub.files_told == ["both"]
    assert installer.sync_desktop_files() == "same"


@pytest.mark.req("V2-APPS-09")
def test_nothing_to_keep_the_same_before_the_install_or_without_desktops(tmp_path):
    from tests.support.v1 import make_installer

    fresh, *_ = make_installer(tmp_path / "fresh")
    assert fresh.sync_desktop_files() is None
    with pytest.raises(InstallerError) as caught:
        fresh.change_desktop_files("off", background=False)
    assert caught.value.code == "INTERVIEW_WRONG_STAGE"
    installer, *_ = _install(tmp_path / "none", bambu=SKIP)
    assert installer.sync_desktop_files() is None


@pytest.mark.req("V2-APPS-09")
def test_the_owner_changes_it_through_the_api_once_installed(tmp_path):
    from manager.main import create_app

    installer, *_ = _install(tmp_path)
    app = create_app(installer.settings, installer=installer)
    with signed_in(app) as client:
        assert client.put("/api/v1/install/desktop-files", json={"files": "nope"}).status_code == 422
        put = client.put("/api/v1/install/desktop-files", json={"files": "download"})
    assert put.status_code == 202
    installer.wait()
    assert comp.desktop_files(installer.load().plan) == "download"

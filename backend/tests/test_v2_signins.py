"""Shared web sign-ins for the desktops' Firefox (V2-APPS-08, OPHQ-163): a person's desktops mount their own
folder, the shared desktops one folder only when the owner chooses. Fakes only."""

import pytest

from manager import components as comp
from manager import desktop_mounts as dm
from manager.errors import InstallerError
from tests.support.api import signed_in
from tests.test_v2_apps import _install


def _browser(mounts):
    return [m for m in mounts if m.target == dm.BROWSER]


@pytest.mark.req("V2-APPS-08")
def test_a_persons_desktops_share_their_own_sign_ins_and_nobody_elses(tmp_path):
    installer, *_ = _install(tmp_path)
    plan = installer.load().plan
    for app in ("orcaslicer", "bambustudio", "xtoolstudio"):
        riley = _browser(dm.desktop_mounts(plan, None, "riley", frozenset(), app_id=app))
        assert riley == [dm.DesktopMount(dm.SRC_BROWSER_PEOPLE, dm.BROWSER, read_only=False, subpath="riley")]
    sam = _browser(dm.desktop_mounts(plan, None, "sam", frozenset(), app_id="bambustudio"))
    assert sam[0].subpath == "sam"
    assert dm.volume_name(plan, dm.SRC_BROWSER_PEOPLE) == f"ahi-{plan.install_id}-desktops-browser-people"
    with pytest.raises(InstallerError):
        dm.desktop_mounts(plan, None, "../riley", frozenset(), app_id="bambustudio")


@pytest.mark.req("V2-APPS-08")
def test_the_shared_desktops_share_sign_ins_only_when_the_owner_chooses(tmp_path):
    installer, driver, _ = _install(tmp_path)
    plan = installer.load().plan
    assert not comp.shared_signins(plan)
    assert _browser(dm.desktop_mounts(plan, None, None, frozenset(), app_id="bambustudio")) == []
    assert installer.view(installer.load())["signins"] == {"shared": False}
    view = installer.change_signins(True, background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    plan = installer.load().plan
    assert comp.shared_signins(plan) and installer.view(installer.load())["signins"] == {"shared": True}
    shared = dm.desktop_mounts(plan, None, None, frozenset(), app_id="bambustudio", shared_signins=True)
    assert _browser(shared) == [dm.DesktopMount(dm.SRC_BROWSER, dm.BROWSER, read_only=False)]
    # The shared desktop itself, as applied, has the folder.
    box = driver.containers[f"ahi-{plan.install_id}-bambustudio-bambustudio"]
    assert any(m.target == dm.BROWSER for m in box.spec.mounts), box.spec.mounts
    # The same choice again changes nothing; turning it off applies again without the folder.
    assert installer.change_signins(True, background=False)["stage"] == "summary"
    installer.change_signins(False, background=False)
    box = driver.containers[f"ahi-{installer.load().plan.install_id}-bambustudio-bambustudio"]
    assert not any(m.target == dm.BROWSER for m in box.spec.mounts)


@pytest.mark.req("V2-APPS-08")
def test_the_owner_changes_it_through_the_api_once_installed(tmp_path):
    from manager.main import create_app
    from tests.support.v1 import make_installer

    fresh, *_ = make_installer(tmp_path / "fresh")
    with pytest.raises(InstallerError) as caught:
        fresh.change_signins(True, background=False)
    assert caught.value.code == "INTERVIEW_WRONG_STAGE"
    installer, *_ = _install(tmp_path / "done")
    app = create_app(installer.settings, installer=installer)
    with signed_in(app) as client:
        put = client.put("/api/v1/install/signins", json={"shared": True})
    assert put.status_code == 202
    assert comp.shared_signins(installer.load().plan)

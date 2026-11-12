"""Shared folders for OrcaSlicer in the browser (V2-ORCA-11, V2-ORCA-12). Fakes only.

The hub keeps the shared folders and who may use them (LLDAP groups share-<slug>-read and share-<slug>-write);
the manager reads the list with its hub key when it starts a person's desktop, makes each folder's volume the
first time anyone needs it, and mounts what that login may use, read-only or read and write, under Files,
Shared. One shared desktop gets none. Backups hold the folders' files. Their files are removed only from
the installer's summary, after typing the folder's name, and only for a folder the hub marked for removal or
no longer lists; an apply never removes them.
"""

import pytest

from manager import authelia, backups, desktops
from manager import desktop_mounts as dm
from manager.errors import InstallerError
from tests.test_v2_orca_people import SHARED, _install, _plan


def _share(slug, name, deleting=False):
    return {
        "slug": slug,
        "name": name,
        "read_group": f"share-{slug}-read",
        "write_group": f"share-{slug}-write",
        "deleting": deleting,
    }


def _setup(tmp_path, orca=None):
    installer, driver, lldap = _install(tmp_path) if orca is None else _install(tmp_path, orca=orca)
    hub = installer._hub  # noqa: SLF001
    hub.share_list = [_share("production", "Production"), _share("jigs", "Jigs"), _share("old", "Old", True)]
    lldap.groups.setdefault("share-production-write", set()).add("riley")
    lldap.groups.setdefault("share-jigs-read", set()).add("riley")
    lldap.groups.setdefault("share-old-write", set()).add("riley")
    return installer, driver, lldap, hub


def _mounts(driver, plan, uid):
    return {m.target: m for m in driver.containers[desktops.container_name(plan, uid)].spec.mounts}


# What a desktop mounts (V2-ORCA-11)


@pytest.mark.req("V2-ORCA-11")
def test_a_person_gets_the_shares_their_groups_give_read_only_or_read_and_write(tmp_path):
    installer, driver, _, _ = _setup(tmp_path)
    plan = _plan(installer)
    installer.desktops.start("riley")
    mounts = _mounts(driver, plan, "riley")
    prod = mounts[f"{dm.SHARED}/Production"]
    jigs = mounts[f"{dm.SHARED}/Jigs"]
    assert prod.volume == f"ahi-{plan.install_id}-share-production" and not prod.read_only
    assert jigs.volume == f"ahi-{plan.install_id}-share-jigs" and jigs.read_only
    assert prod.subpath == jigs.subpath == dm.SHARE_FILES, "the folder its desktop's user owns"
    assert f"{dm.SHARED}/Old" not in mounts, "a folder marked for removal is mounted for nobody"
    # Each volume is made, with the folder desktops mount owned by the desktop's user.
    assert {f"ahi-{plan.install_id}-share-production", f"ahi-{plan.install_id}-share-jigs"} <= set(
        driver.volumes
    )
    assert f"ahi-{plan.install_id}-share-old" not in driver.volumes
    # Sam has no OrcaSlicer at all; the owner writes to every folder not marked for removal.
    installer.desktops.start(authelia.OWNER)
    owner = _mounts(driver, plan, authelia.OWNER)
    assert not owner[f"{dm.SHARED}/Production"].read_only and not owner[f"{dm.SHARED}/Jigs"].read_only
    assert f"{dm.SHARED}/Old" not in owner


@pytest.mark.req("V2-ORCA-11")
def test_a_change_of_groups_or_names_takes_effect_at_the_next_start(tmp_path):
    installer, driver, lldap, hub = _setup(tmp_path)
    plan = _plan(installer)
    installer.desktops.start("riley")
    installer.desktops.stop("riley")
    lldap.groups["share-production-write"].discard("riley")
    lldap.groups.setdefault("share-production-read", set()).add("riley")
    hub.share_list[0]["name"] = "Customer jobs"
    installer.desktops.start("riley")
    mounts = _mounts(driver, plan, "riley")
    assert mounts[f"{dm.SHARED}/Customer jobs"].read_only
    assert mounts[f"{dm.SHARED}/Customer jobs"].volume == f"ahi-{plan.install_id}-share-production"
    assert f"{dm.SHARED}/Production" not in mounts


@pytest.mark.req("V2-ORCA-11")
def test_the_hubs_answer_cannot_reach_outside_the_shared_folder_or_another_kind_of_group():
    owner = frozenset({authelia.ADMIN_GROUP})
    bad = [
        {"slug": "../etc", "name": "Etc"},
        {"slug": "Upper", "name": "Upper"},
        {"slug": "x", "name": "../../config", "deleting": False},
        {"slug": "y", "name": "a/b"},
        {"slug": "z", "name": ".."},
    ]
    mounts = dm.share_mounts(owner, bad)
    assert sorted((m.source, m.target) for m in mounts) == [
        ("share:x", f"{dm.SHARED}/x"),
        ("share:y", f"{dm.SHARED}/y"),
        ("share:z", f"{dm.SHARED}/z"),
    ]
    # Groups come from the slug, never from the hub's answer.
    trick = [{"slug": "p", "name": "P", "read_group": authelia.ORCASLICER_GROUP}]
    assert dm.share_mounts(frozenset({authelia.ORCASLICER_GROUP}), trick) == []
    # Two folders whose names are one apart by case each get their own.
    two = [{"slug": "a", "name": "Jobs"}, {"slug": "b", "name": "jobs"}]
    assert sorted(m.target for m in dm.share_mounts(owner, two)) == [
        f"{dm.SHARED}/Jobs",
        f"{dm.SHARED}/jobs (b)",
    ]


@pytest.mark.req("V2-ORCA-11")
def test_one_shared_desktop_mounts_no_shared_folder():
    from manager.plan.models import Plan  # noqa: F401  (desktop_mounts needs no plan for this)

    class P:
        install_id = "t1"

    shares = [{"slug": "production", "name": "Production"}]
    shared = dm.desktop_mounts(P(), None, None, frozenset({authelia.ADMIN_GROUP}), shares=shares)
    assert not any(m.source.startswith("share:") for m in shared)
    own = dm.desktop_mounts(P(), None, "owner", frozenset({authelia.ADMIN_GROUP}), shares=shares)
    assert [m.source for m in own if m.source.startswith("share:")] == ["share:production"]


@pytest.mark.req("V2-ORCA-11")
def test_a_full_backup_holds_every_shared_folder(tmp_path):
    installer, driver, _, _ = _setup(tmp_path)
    installer.desktops.start("riley")
    plan = _plan(installer)
    assert desktops.share_volumes(plan, driver) == ["jigs", "production"]
    items = backups.items(plan, "full", homes=("riley",), shares=("jigs", "production"))
    item = next(i for i in items if i.name == "data/share-production.tar")
    assert backups.volume_name(plan, item) == f"ahi-{plan.install_id}-share-production"
    assert "data/share-jigs.tar" not in [i.name for i in backups.items(plan, "databases", shares=("jigs",))]


# Removing a folder's files (V2-ORCA-12)


@pytest.mark.req("V2-ORCA-12")
def test_an_apply_never_removes_a_shared_folders_files(tmp_path):
    installer, driver, _, hub = _setup(tmp_path)
    installer.desktops.start("riley")
    plan = _plan(installer)
    installer.desktops.stop("riley")
    hub.share_list = [_share("production", "Production", True)]
    installer.store.save_apply({})
    state = installer.load()
    state.stage = state.stage.APPLY
    installer.save(state)
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done"
    assert f"ahi-{plan.install_id}-share-production" in driver.volumes
    assert f"ahi-{plan.install_id}-share-jigs" in driver.volumes, "not listed by the hub any more: still kept"
    assert hub.forgotten == []


@pytest.mark.req("V2-ORCA-12")
def test_the_summary_lists_folders_and_which_files_may_be_removed(tmp_path):
    installer, driver, _, hub = _setup(tmp_path)
    installer.desktops.start("riley")
    installer.desktops.stop("riley")
    hub.share_list = [_share("production", "Production"), _share("jigs", "Jigs", True)]
    hub.share_list.append(_share("never", "Never used", True))
    view = installer.desktops.shares_view()
    assert view["error"] is None
    rows = {r["slug"]: r for r in view["shares"]}
    assert rows["production"] == {
        "slug": "production",
        "name": "Production",
        "deleting": False,
        "known": True,
        "files": True,
    }
    assert rows["jigs"]["deleting"] and rows["jigs"]["files"]
    assert rows["never"]["deleting"] and not rows["never"]["files"]
    # A folder the hub no longer lists, with files here, can be removed too.
    hub.share_list = [_share("production", "Production")]
    rows = {r["slug"]: r for r in installer.desktops.shares_view()["shares"]}
    assert rows["jigs"] == {"slug": "jigs", "name": "jigs", "deleting": True, "known": False, "files": True}
    # The hub can't be asked: the error says so, and nothing is offered for removal.
    hub.shares_error = "HUB_UNREACHABLE"
    view = installer.desktops.shares_view()
    assert view["error"]["code"] == "ORCASLICER_SHARES_UNAVAILABLE" and view["error"]["message"]
    assert view["shares"] == []


@pytest.mark.req("V2-ORCA-12")
def test_the_owner_removes_a_marked_folders_files_by_typing_its_name_and_the_hub_forgets_it(tmp_path):
    installer, driver, _, hub = _setup(tmp_path)
    installer.desktops.start("riley")
    plan = _plan(installer)
    volume = f"ahi-{plan.install_id}-share-jigs"

    def refused(slug, typed):
        with pytest.raises(InstallerError) as err:
            installer.desktops.remove_share(slug, typed)
        return err.value.code

    # Still in use on the hub: refused, whatever is typed.
    assert refused("jigs", "Jigs") == "ORCASLICER_SHARE_NOT_MARKED"
    hub.share_list[1]["deleting"] = True
    assert refused("jigs", "jigs") == "ORCASLICER_SHARE_NAME_MISMATCH"
    assert refused("jigs", "") == "ORCASLICER_SHARE_NAME_MISMATCH"
    # Riley's desktop has it open: Docker keeps the volume.
    assert refused("jigs", "Jigs") == "ORCASLICER_SHARE_IN_USE"
    assert volume in driver.volumes and hub.forgotten == []
    installer.desktops.stop("riley")
    view = installer.desktops.remove_share("jigs", "  Jigs ")
    assert volume not in driver.volumes and hub.forgotten == ["jigs"]
    assert "jigs" not in {r["slug"] for r in view["shares"]}
    assert refused("jigs", "Jigs") == "ORCASLICER_SHARE_NOT_FOUND"
    assert refused("../x", "x") == "ORCASLICER_NAME_INVALID"


@pytest.mark.req("V2-ORCA-12")
def test_files_removed_but_the_hub_not_told_is_finished_by_trying_again(tmp_path):
    installer, driver, _, hub = _setup(tmp_path)
    installer.desktops.start("riley")
    installer.desktops.stop("riley")
    plan = _plan(installer)
    hub.share_list[1]["deleting"] = True
    real = hub.forget_share

    def down(key, slug):
        raise InstallerError("HUB_UNREACHABLE", "DELETE /api/platform/shares/jigs: ConnectError")

    hub.forget_share = down
    with pytest.raises(InstallerError) as err:
        installer.desktops.remove_share("jigs", "Jigs")
    assert err.value.code == "ORCASLICER_SHARE_HUB_NOT_TOLD"
    assert f"ahi-{plan.install_id}-share-jigs" not in driver.volumes
    row = next(r for r in installer.desktops.shares_view()["shares"] if r["slug"] == "jigs")
    assert row["deleting"] and row["known"] and not row["files"]
    hub.forget_share = real
    installer.desktops.remove_share("jigs", "Jigs")
    assert hub.forgotten == ["jigs"]


@pytest.mark.req("V2-ORCA-12")
def test_the_install_api_lists_and_removes_and_one_shared_desktop_has_none(tmp_path):
    from manager.main import create_app

    installer, driver, _, hub = _setup(tmp_path)
    installer.desktops.start("riley")
    installer.desktops.stop("riley")
    hub.share_list[1]["deleting"] = True
    from tests.support.api import signed_in

    client = signed_in(create_app(installer.settings, installer))
    headers = {"x-installer": "1"}
    listed = client.get("/api/v1/install/orcaslicer/shares", headers=headers)
    assert listed.status_code == 200, listed.text
    assert {r["slug"] for r in listed.json()["shares"]} >= {"jigs", "production"}
    wrong = client.post(
        "/api/v1/install/orcaslicer/shares/jigs/remove", json={"name": "Nope"}, headers=headers
    )
    assert wrong.status_code >= 400 and wrong.json()["error"]["code"] == "ORCASLICER_SHARE_NAME_MISMATCH"
    done = client.post(
        "/api/v1/install/orcaslicer/shares/jigs/remove", json={"name": "Jigs"}, headers=headers
    )
    assert done.status_code == 200, done.text
    assert hub.forgotten == ["jigs"]

    shared, *_ = _install(tmp_path / "shared", orca=SHARED)
    with pytest.raises(InstallerError) as err:
        shared.desktops.shares_view()
    assert err.value.code == "ORCASLICER_DESKTOP_NOT_PER_PERSON"

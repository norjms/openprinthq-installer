"""The model files in the backups (V1-BACK-09), free space (V1-BACK-10), the owner told of a failure
(V1-BACK-11) and backups of a newer version (V1-BACK-12), against the fakes. The e2e suite
runs restic itself."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from manager import archive, backups, library, remote, trains
from manager.driver.fake import FakeFile
from manager.errors import InstallerError
from tests.support.backup import put_files
from tests.support.samples import FIXED_TIME
from tests.support.v1 import FakeHub, all_images_present, make_installer
from tests.test_v1_backup import (
    FOLDER,
    PASS,
    _backup,
    _drop_databases_with_their_volume,
    _install,
    _set_up_backups,
    _volume,
    _with_data,
)


@pytest.fixture
def shop(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    plan = _with_data(installer, driver, pg)
    _set_up_backups(installer)
    return installer, driver, hub, pg, plan


def _at(installer, minutes=0, days=0):
    installer._apply_overrides["clock"] = lambda: FIXED_TIME + timedelta(days=days, minutes=minutes)


def _copies(driver, plan, folder=FOLDER):
    start = f"{library.place(plan.install_id)}/snapshots/"
    return sorted(n for n in driver.host_files[folder] if n.startswith(start))


def _library(driver, plan, files):
    put_files(driver, f"ahi-{plan.install_id}-hub-library", files)


@pytest.mark.req("V1-BACK-09")
def test_the_model_files_are_copied_every_night_unless_turned_off(shop):
    installer, driver, hub, pg, plan = shop
    view = installer.backup_view()["models"]
    assert view == {"on": True, "last": None, "last_success": None}
    _backup(installer)
    view = installer.backup_view()
    assert view["running"] is None
    assert (view["models"]["last"]["state"], view["models"]["last"]["files"]) == ("done", 1)
    assert len(_copies(driver, plan)) == 1
    # They are beside the backups, sealed with a key made from the backup key, not with that key itself.
    sealed = driver.host_files[FOLDER][f"{library.place(plan.install_id)}/config"].data.decode()
    assert sealed and sealed != installer.store.load_secrets().get(backups.BACKUP_KEY)
    assert installer.set_backup_models(False)["models"]["on"] is False
    _at(installer, days=1)
    _backup(installer)
    # The choice is part of the installation, and comes back with a restore.
    assert installer.load().outputs["backup.setup"]["models"] == "off"
    assert installer.backup_view()["models"]["on"] is False
    assert len(_copies(driver, plan)) == 1
    # A databases backup by hand leaves them out; the owner can ask for them all the same.
    assert installer.set_backup_models(True)["models"]["on"] is True
    _backup(installer, "databases")
    assert len(_copies(driver, plan)) == 1


@pytest.mark.req("V1-BACK-09")
def test_a_restore_on_the_same_machine_brings_back_the_files_of_that_night_and_keeps_newer_ones(shop):
    installer, driver, hub, pg, plan = shop
    _library(driver, plan, {"library/benchy.stl": b"as it was"})
    name = _backup(installer)
    _library(driver, plan, {"library/benchy.stl": b"changed since", "library/new.stl": b"added since"})
    del driver.volume_files[f"ahi-{plan.install_id}-hub-library"]["library/huge.stl"]
    check = installer.restore_check(FOLDER, name, PASS)
    assert check["model_files"] == "restored" and check["models"]["files"] == 2
    assert f"ahi-{plan.install_id}-hub-library" not in check["keeps"]
    assert f"volume ahi-{plan.install_id}-hub-library" not in check["replaces"]
    _drop_databases_with_their_volume(driver, pg)
    hub.reach.clear()
    view = installer.restore(FOLDER, name, PASS, confirm=True, background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    assert _volume(driver, plan, "hub-library") == {
        "library/benchy.stl": b"as it was",
        "library/huge.stl": b"x" * 64,
        "library/new.stl": b"added since",
    }


@pytest.mark.req("V1-BACK-09")
def test_an_older_copy_only_fills_gaps(shop):
    """The model files were turned off months ago: that copy never overwrites what is here now."""
    installer, driver, hub, pg, plan = shop
    _library(driver, plan, {"library/benchy.stl": b"long ago"})
    _backup(installer)
    installer.set_backup_models(False)
    _library(driver, plan, {"library/benchy.stl": b"today"})
    del driver.volume_files[f"ahi-{plan.install_id}-hub-library"]["library/huge.stl"]
    _at(installer, days=60)
    name = _backup(installer)
    _drop_databases_with_their_volume(driver, pg)
    hub.reach.clear()
    installer.restore(FOLDER, name, PASS, confirm=True, background=False)
    assert _volume(driver, plan, "hub-library") == {
        "library/benchy.stl": b"today",
        "library/huge.stl": b"x" * 64,
    }


@pytest.mark.req("V1-BACK-09")
def test_a_backup_is_matched_with_the_first_copy_after_it_else_the_last_before():
    at = datetime(2026, 12, 1, 9, tzinfo=UTC)
    nights = [library.Copy(str(n), at + timedelta(days=n, minutes=9)) for n in range(5)]
    assert library.choose(nights, at + timedelta(days=2)).id == "2"
    assert library.choose(nights, at + timedelta(days=9)).id == "4"
    assert library.choose([], at) is None
    assert library.belongs(nights[2], at + timedelta(days=2))
    assert not library.belongs(nights[4], at + timedelta(days=9))
    assert not library.belongs(nights[4], at)
    # What retention keeps: the newest, and the one each kept backup is matched with.
    gone = library.to_forget(nights, [at + timedelta(days=1), at + timedelta(days=3)])
    assert [c.id for c in gone] == ["0", "2"]
    assert library.to_forget([], [at]) == []
    assert library._when("2026-12-31T03:12:44.123456789Z") == datetime(2026, 12, 31, 3, 12, 44, 123456, UTC)
    assert library._when("2026-12-31T03:12:44Z") == datetime(2026, 12, 31, 3, 12, 44, tzinfo=UTC)


@pytest.mark.req("V1-BACK-09")
def test_the_copies_go_with_the_backups_they_belong_to(shop):
    installer, driver, hub, pg, plan = shop
    for day in range(12):
        _at(installer, days=day)
        _backup(installer)
    left = [n for n in driver.host_files[FOLDER] if n.endswith(".ahbackup")]
    assert len(_copies(driver, plan)) == len(left) < 12


@pytest.mark.req("V1-BACK-09")
def test_copies_that_vanished_are_not_quietly_started_again(shop):
    installer, driver, hub, pg, plan = shop
    _backup(installer)
    # The share is not mounted: the folder is there and empty, on the hub's own disk.
    kept = dict(driver.host_files[FOLDER])
    driver.host_files[FOLDER].clear()
    _at(installer, days=1)
    _backup(installer)
    last = installer.backup_view()["models"]["last"]
    assert last["state"] == "failed" and last["error"]["code"] == "BACKUP_MODELS_GONE"
    assert _copies(driver, plan) == []
    # It is there again: nothing to do. Gone for good: off and on again starts a new one.
    driver.host_files[FOLDER].update(kept)
    _at(installer, days=2)
    _backup(installer)
    assert installer.backup_view()["models"]["last"]["state"] == "done"
    driver.host_files[FOLDER].clear()
    installer.set_backup_models(False)
    installer.set_backup_models(True)
    _at(installer, days=3)
    _backup(installer)
    assert installer.backup_view()["models"]["last"]["state"] == "done" and len(_copies(driver, plan)) == 1


@pytest.mark.req("V1-BACK-09")
def test_copies_that_cannot_be_read_are_said_before_a_restore_and_can_be_left_out(shop):
    installer, driver, hub, pg, plan = shop
    name = _backup(installer)
    driver.host_files[FOLDER][f"{library.place(plan.install_id)}/config"] = FakeFile(b"another key")
    check = installer.restore_check(FOLDER, name, PASS)
    assert check["models_error"]["code"] == "BACKUP_MODELS_KEY" and check["model_files"] == "kept"
    before = dict(driver.volumes)
    with pytest.raises(InstallerError) as exc:
        installer.restore(FOLDER, name, PASS, confirm=True, background=False)
    assert exc.value.code == "BACKUP_MODELS_KEY" and driver.volumes == before
    _drop_databases_with_their_volume(driver, pg)
    hub.reach.clear()
    view = installer.restore(FOLDER, name, PASS, confirm=True, background=False, without_models=True)
    assert view["apply"]["state"] == "done", view["apply"]
    assert _volume(driver, plan, "hub-library")


@pytest.mark.req("V1-BACK-07", "V1-BACK-09")
def test_the_copies_move_with_the_backups_and_a_bucket_asks_for_its_keys(shop):
    installer, driver, hub, pg, plan = shop
    _backup(installer)
    installer.change_backup_folder("/mnt/nas/backups", move=True)
    assert len(_copies(driver, plan, "/mnt/nas/backups")) == 1 and _copies(driver, plan) == []
    _at(installer, days=1)
    _backup(installer)
    assert installer.backup_view()["models"]["last"]["state"] == "done"
    # Left behind: the new place gets a first copy of its own.
    installer.change_backup_folder("/srv/elsewhere", move=False)
    _at(installer, days=2)
    _backup(installer)
    assert len(_copies(driver, plan, "/srv/elsewhere")) == 1
    with pytest.raises(InstallerError) as exc:
        installer.change_backup_folder("s3://my-bucket/hub", move=False)
    assert exc.value.code == "BACKUP_KEYS_MISSING" and exc.value.detail == "access key, secret key"
    keys = {"access_key": "AKIA", "secret_key": "s3cret", "password": ""}
    assert installer.change_backup_folder("s3://my-bucket/hub", False, keys)["folder"] == "s3://my-bucket/hub"
    secrets = installer.store.load_secrets()
    assert (secrets.get(remote.S3_ACCESS_KEY), secrets.get(remote.S3_SECRET_KEY)) == ("AKIA", "s3cret")


@pytest.mark.req("V1-BACK-10")
def test_a_backup_or_restore_that_would_fill_the_disk_is_refused_first(shop, monkeypatch):
    installer, driver, hub, pg, plan = shop
    name = _backup(installer)
    installer._apply_overrides["free_bytes"] = lambda path: 500 * 1000**2
    _at(installer, days=1)
    installer.start_backup("full", background=False)
    last = installer.backup_view()["last"]
    assert last["state"] == "failed" and last["error"]["code"] == "BACKUP_NO_ROOM"
    assert not list((installer.settings.data_dir / "scratch").glob("*.ahbackup"))
    # The model files need no room here, so they are copied all the same.
    assert last["models"]["state"] == "done"
    title, message = hub.backup_notices[-1][1:]
    assert title == "The hub's backup failed" and "1 GB free on this machine" in message
    # A restore whose model files do not fit is refused before anything is removed.
    found = library.Copy("c", FIXED_TIME + timedelta(minutes=1), 10, 50 * 1000**3)
    monkeypatch.setattr(library, "copies", lambda *a, **k: [found])
    for call in (installer.restore_check, installer.restore):
        with pytest.raises(InstallerError) as exc:
            call(FOLDER, name, PASS, **({"confirm": True} if call == installer.restore else {}))
        assert exc.value.code == "RESTORE_NO_ROOM" and "50 GB more" in exc.value.detail
    assert driver.containers[f"ahi-{plan.install_id}-hub-hub"].running


@pytest.mark.req("V1-BACK-11")
def test_the_owner_hears_of_a_backup_that_failed_and_of_the_next_good_one(shop):
    installer, driver, hub, pg, plan = shop
    night = datetime(2026, 11, 10, 4, tzinfo=UTC)
    driver.fail_on("start", f"ahi-{plan.install_id}-backup-dump")
    hub.deaf = True  # the hub is down too: told when it answers
    assert installer.run_schedule_once(night) is True
    assert hub.backup_notices == [] and installer.tell_backup() is False
    hub.deaf = False
    assert installer.tell_backup() is True and installer.tell_backup() is False
    ok, title, message = hub.backup_notices.pop()
    assert (ok, title) == (False, "The hub's backup failed") and "no good one yet" in message
    assert installer.run_schedule_once(night + timedelta(days=1)) is True
    assert hub.backup_notices.pop()[0] is True
    # The model files alone.
    start = f"{library.place(plan.install_id)}/config"
    driver.host_files[FOLDER][start] = FakeFile(b"another key")
    assert installer.run_schedule_once(night + timedelta(days=2)) is True
    ok, title, message = hub.backup_notices.pop()
    assert (ok, title) == (False, "The model files were not backed up") and "rest of the backup" in message
    # One cut off by a restart, and one that could not start.
    journal = installer._backup_journal()
    journal["current"] = {"state": "running", "tier": "full", "started": night.isoformat()}
    installer._save_backup_journal(journal)
    installer.recover_interrupted_backup()
    assert installer.tell_backup() and hub.backup_notices.pop()[0] is False


@pytest.mark.req("V1-BACK-12")
def test_a_backup_of_a_newer_version_is_refused_before_anything_changes(shop, tmp_path, monkeypatch):
    installer, driver, hub, pg, plan = shop
    monkeypatch.setenv(trains.NUMBER_ENV, "300")
    monkeypatch.setenv(trains.VERSION_ENV, "2027.01.05-300")
    name = _backup(installer)
    d2 = all_images_present()
    d2.host_files[FOLDER] = driver.host_files[FOLDER]
    target, _, _, _ = make_installer(tmp_path / "older", driver=d2, hub=FakeHub(complete=True))
    monkeypatch.setenv(trains.NUMBER_ENV, "277")
    monkeypatch.setenv(trains.VERSION_ENV, "2026.12.31-277")
    for call in (target.restore_check, target.restore):
        with pytest.raises(InstallerError) as exc:
            call(FOLDER, name, PASS)
        assert exc.value.code == "RESTORE_NEWER_BACKUP"
        assert "2027.01.05-300" in exc.value.detail and "2026.12.31-277" in exc.value.detail
    assert not d2.volumes
    # The same version, and a newer one, take it.
    monkeypatch.setenv(trains.NUMBER_ENV, "301")
    assert target.restore_check(FOLDER, name, PASS)["model_files"] == "restored"


@pytest.mark.req("V1-BACK-02")
def test_every_desktop_apps_settings_are_in_a_full_backup():
    from manager.plan import Component, Mode
    from tests.support.samples import sample_plan

    driver = all_images_present()
    plan = sample_plan()
    app = Component(mode=Mode.MANAGED)
    plan = plan.model_copy(update={"components": {**plan.components, "bambustudio": app}})
    volume = f"ahi-{plan.install_id}-bambustudio-config"
    driver.create_volume(volume, backups.install_labels(plan.install_id))
    held = [i.name for i in backups.items_here(driver, plan, "full")]
    assert "data/bambustudio-config.tar" in held and "data/bambustudio-home-x.tar" not in held
    # So a restore starts that volume empty and fills it again.
    members = backups.items_here(driver, plan, "full")
    assert volume not in backups.kept_volumes(driver, plan.install_id, plan, members)
    assert backups.kept_volumes(driver, plan.install_id, plan, []) == [volume]


@pytest.mark.req("V1-BACK-09")
def test_what_restic_says_is_read_into_plain_words():
    said = '{"message_type":"status","percent_done":0.25}\n{"message_type":"exit_error","message":"no space"}'
    assert library._said(said) == "no space" and library._percent(said) == 0.25
    assert library._said("Fatal: x\n") == "Fatal: x" and library._percent("nothing") is None
    room = library._fail(library.NO_ROOM, "AHI_ROOM 97656250 9765625\n", "X")
    assert room.code == "BACKUP_NO_ROOM" and "100 GB there and 10 GB is free" in room.detail
    assert library._fail(3, said, "BACKUP_MODELS_FAILED").detail == "exited 3: no space"
    key = archive.derive_key(PASS, b"s" * 16, n=2**10)
    assert library.password(key) == library.password(key) != library.password(b"x" * 32)
    assert json.dumps(library.password(key))

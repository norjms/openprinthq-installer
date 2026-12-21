"""Nightly backups, keeping 7 daily and 4 weekly, and changing the backup folder (V1-BACK-03, V1-BACK-07)."""

from datetime import UTC, datetime, timedelta

import pytest

from manager import backups
from manager.driver.fake import FakeFile
from tests.test_v1_backup import FOLDER, PASS, _install, _set_up_backups

ID = "hub-1234abcd"


def _name(when: datetime, install_id: str = ID, tier: str = "full", tail: str = "a1b2c3") -> str:
    return f"artisanhub-{install_id}-{when.strftime('%Y%m%d-%H%M%S')}-{tier}-{tail}.ahbackup"


@pytest.mark.req("V1-BACK-03")
def test_retention_keeps_the_newest_of_each_of_7_days_and_4_weeks_and_nothing_it_did_not_make():
    start = datetime(2026, 9, 1, 3, 0, tzinfo=UTC)
    nightly = [_name(start + timedelta(days=d)) for d in range(70)]
    # A second backup on the last day, made by hand later that day: it is that day's newest.
    by_hand = _name(start + timedelta(days=69, hours=9), tier="databases", tail="ffffff")
    others = [_name(start, install_id="hub-otherone"), "notes.txt", "artisanhub-hub-1234abcd-old.ahbackup"]
    names = nightly + [by_hand] + others
    drop = backups.to_remove(names, ID)
    kept = sorted(set(names) - set(drop))
    assert not set(others) & set(drop)
    ours = [n for n in kept if n not in others]
    days = {backups.made_at(n, ID).date() for n in ours}
    weeks = {tuple(backups.made_at(n, ID).isocalendar())[:2] for n in ours}
    # The 7 most recent days, and the 4 most recent weeks: 7 daily plus whatever older weeks add.
    assert len(days) == len(ours)
    last = (start + timedelta(days=69)).date()
    assert {last - timedelta(days=d) for d in range(7)} <= days
    assert len(weeks) == 4
    assert by_hand in ours and nightly[-1] not in ours
    assert len(ours) <= 7 + 4
    # Running it again on what is left removes nothing more.
    assert backups.to_remove(kept, ID) == []


@pytest.mark.req("V1-BACK-03")
def test_the_nightly_backup_runs_once_after_its_hour_and_removes_what_retention_drops(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    install_id = installer.load().install_id
    night = datetime(2026, 11, 10, 2, 59, tzinfo=UTC)
    assert installer.run_schedule_once(night) is False  # not set up yet, and before the hour
    _set_up_backups(installer)
    assert installer.run_schedule_once(night) is False
    old = [_name(night - timedelta(days=d), install_id=install_id) for d in range(1, 40)]
    for name in old:
        driver.host_files[FOLDER][name] = FakeFile(b"old")
    assert installer.run_schedule_once(night.replace(hour=3, minute=1)) is True
    view = installer.backup_view()
    assert view["last"]["state"] == "done" and view["last"]["tier"] == "full"
    assert view["schedule"] == {"hour": 3, "keep_daily": 7, "keep_weekly": 4}
    left = sorted(driver.host_files[FOLDER])
    assert view["last"]["name"] in left
    assert len(left) <= 11 and set(view["last"]["removed"]) == set(old) - set(left)
    # Only once that day.
    assert installer.run_schedule_once(night.replace(hour=23)) is False
    assert installer.run_schedule_once(night + timedelta(days=1, hours=1)) is True


@pytest.mark.req("V1-BACK-03")
def test_a_failed_nightly_backup_shows_its_catalogue_code_and_a_failed_tidy_up_only_warns(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    _set_up_backups(installer)
    driver.fail_on("start", f"ahi-{installer.load().install_id}-backup-dump", "DRIVER_OPERATION_FAILED")
    assert installer.run_schedule_once(datetime(2026, 11, 10, 4, tzinfo=UTC)) is True
    last = installer.backup_view()["last"]
    assert last["state"] == "failed" and last["error"]["code"] == "DRIVER_OPERATION_FAILED"
    assert last["error"]["message"] and last["error"]["check"]
    original = backups.remove_from_folder

    def refuse(*args, **kwargs):
        from manager.errors import InstallerError

        raise InstallerError("BACKUP_FOLDER_NOT_WRITABLE", "rm: Permission denied")

    backups.remove_from_folder = refuse
    try:
        installer.start_backup("databases", background=False)
    finally:
        backups.remove_from_folder = original
    last = installer.backup_view()["last"]
    assert last["state"] == "done" and last["warning"]["code"] == "BACKUP_PRUNE_FAILED"


@pytest.mark.req("V1-BACK-07")
def test_the_backup_folder_can_change_after_install_moving_the_backups_or_leaving_them(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    _set_up_backups(installer)
    installer.start_backup("databases", background=False)
    first = installer.backup_view()["last"]["name"]
    # A folder that cannot be written is refused, and nothing changes.
    driver.read_only_hosts.add("/mnt/full-disk")
    from manager.errors import InstallerError

    with pytest.raises(InstallerError) as exc:
        installer.change_backup_folder("/mnt/full-disk", move=True)
    assert exc.value.code == "BACKUP_FOLDER_NOT_WRITABLE"
    assert installer.backup_view()["folder"] == FOLDER
    # Moved: the backups go with it.
    view = installer.change_backup_folder("/mnt/nas/backups", move=True)
    assert view["folder"] == "/mnt/nas/backups"
    assert first in driver.host_files["/mnt/nas/backups"] and first not in driver.host_files[FOLDER]
    # Left where they are: the old folder keeps them, and the next backup lands in the new one.
    view = installer.change_backup_folder("/srv/elsewhere", move=False)
    assert first in driver.host_files["/mnt/nas/backups"]
    installer.start_backup("databases", background=False)
    assert installer.backup_view()["last"]["name"] in driver.host_files["/srv/elsewhere"]
    # The choices are recorded.
    changes = installer.backup_view()["folder_changes"]
    assert [(c["from"], c["to"], c["moved"]) for c in changes] == [
        (FOLDER, "/mnt/nas/backups", True),
        ("/mnt/nas/backups", "/srv/elsewhere", False),
    ]
    # The passphrase is unchanged: a backup made before the move still opens with it.
    assert installer.restore_check("/mnt/nas/backups", first, PASS)["name"] == first


@pytest.mark.req("V1-BACK-03")
def test_a_backup_cut_off_by_a_restart_is_recorded_as_interrupted_and_the_schedule_runs_again(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    _set_up_backups(installer)
    # The manager stopped mid-backup: the journal still says running, with a half-written file left.
    journal = installer._backup_journal()
    journal["current"] = {"state": "running", "tier": "full", "started": "2026-11-10T03:00:27+00:00"}
    journal["scheduled_for"] = "2026-11-10"
    installer._save_backup_journal(journal)
    scratch = installer.settings.data_dir / "scratch"
    (scratch / "members").mkdir(parents=True, exist_ok=True)
    (scratch / "members" / "member.enc").write_bytes(b"x")
    half = _name(datetime(2026, 11, 10, 3, 0, 27, tzinfo=UTC), install_id=installer.load().install_id)
    (scratch / half).write_bytes(b"x")
    later = datetime(2026, 11, 12, 4, tzinfo=UTC)
    assert installer.run_schedule_once(later) is False  # held up by the backup that is not running
    assert installer.recover_interrupted_backup() is True
    view = installer.backup_view()
    assert view["running"] is None
    assert view["last"]["state"] == "failed" and view["last"]["error"]["code"] == "BACKUP_INTERRUPTED"
    assert view["last"]["started"] == "2026-11-10T03:00:27+00:00"
    assert not list(scratch.glob("*.ahbackup")) and not (scratch / "members").exists()
    assert installer.recover_interrupted_backup() is False
    assert installer.run_schedule_once(later) is True
    assert installer.backup_view()["last"]["state"] == "done"

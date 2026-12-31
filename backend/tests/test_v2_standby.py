"""A standby server (V2-STBY-01 to V2-STBY-08): two managers, two fake machines, one backup place."""

import base64

import pytest

from manager import backups, standby
from manager.driver.base import INSTALL_LABEL, ContainerSpec, install_labels
from manager.errors import InstallerError
from manager.standby import ACTIVE_NOTE, COPY_SECONDS, STANDBY_NOTE
from tests.support.v1 import FakeHub, FakePostgres, all_images_present, make_installer
from tests.test_v1_backup import FOLDER, PASS, _install, _set_up_backups, _with_data

HUB = "hub.workshop.lan"


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


class Pair:
    """The main server, installed with data and backups, and a second machine that has only the manager."""

    def __init__(self, tmp_path) -> None:
        self.clock = Clock()
        self.up = True  # whether the hub's name answers
        self.main, self.a, self.hub, self.pg_a = _install(tmp_path, "main")
        self.plan = _with_data(self.main, self.a, self.pg_a)
        _set_up_backups(self.main)
        self.b = all_images_present()
        self.b.host_files[FOLDER] = self.a.host_files.setdefault(FOLDER, {})
        self.pg_b = FakePostgres()
        self.spare, _, _, _ = make_installer(
            tmp_path / "spare", driver=self.b, hub=FakeHub(complete=True), pg=self.pg_b
        )
        for installer in (self.main, self.spare):
            installer.standby.wall = self.clock
            installer.standby.answers = lambda host: self.up and host == HUB
            installer.standby.free_bytes = lambda: 10**12

    def ready(self) -> None:
        self.main.standby.watch(True)
        self.main.start_backup("full", background=False)
        self.main.standby.tick()
        self.spare.standby.follow(FOLDER, PASS)
        self.spare.standby.tick(force=True)
        self.main.standby.tick(force=True)

    def running(self, driver) -> list[str]:
        return sorted(
            c.name for c in driver.list_containers({INSTALL_LABEL: self.plan.install_id}) if c.running
        )


@pytest.fixture
def pair(tmp_path, monkeypatch) -> Pair:
    # Two backups in one second would sort by their random end; each gets a second of its own.
    import itertools
    from datetime import timedelta

    from tests.support.samples import FIXED_TIME

    made = itertools.count()
    found = Pair(tmp_path)
    found.main._apply_overrides["clock"] = lambda: FIXED_TIME + timedelta(minutes=next(made))
    return found


def refused(code, fn, *args, **kwargs):
    with pytest.raises(InstallerError) as exc:
        fn(*args, **kwargs)
    assert exc.value.code == code, exc.value


@pytest.mark.req("V2-STBY-01")
def test_without_a_standby_nothing_runs_and_nothing_is_written(pair):
    before = list(pair.a.calls)
    pair.main.standby.on_start()
    pair.main.standby.tick()
    assert list(pair.a.calls) == before
    assert pair.main.standby.view()["role"] is None
    assert not (pair.main.settings.data_dir / standby.FILE).exists()
    assert not pair.a.host_files[FOLDER]


@pytest.mark.req("V2-STBY-02")
def test_the_main_server_copies_its_databases_every_hour_without_stopping_spoolman(pair):
    pair.main.standby.watch(True)
    stops = lambda: [c for c in pair.a.calls if c[0] == "stop"]  # noqa: E731
    before = len(stops())
    pair.main.standby.tick()
    names = list(pair.a.host_files[FOLDER])
    copies = [n for n in names if "-hourly-" in n and n.endswith(".ahbackup")]
    assert len(copies) == 1 and len(stops()) == before
    assert pair.main.backup_view()["last"]["tier"] == "databases"
    pair.main.standby.tick()
    assert len([n for n in pair.a.host_files[FOLDER] if "-hourly-" in n]) == 1
    pair.clock.now += COPY_SECONDS
    pair.main.standby.tick()
    assert len([n for n in pair.a.host_files[FOLDER] if "-hourly-" in n]) == 2
    # It holds Spoolman's data like any other backup.
    opened = pair.main._open_backup(FOLDER, copies[0], PASS)
    assert opened.item("spoolman", "volume", "data") is not None
    pair.main.standby.watch(False)
    pair.clock.now += COPY_SECONDS
    pair.main.standby.tick()
    assert len([n for n in pair.a.host_files[FOLDER] if "-hourly-" in n]) == 2
    # Turned on again, the first copy is made at once.
    pair.main.standby.watch(True)
    pair.main.standby.tick()
    pair.main.standby.watch(False)
    pair.main.standby.watch(True)
    pair.main.standby.tick()
    assert len([n for n in pair.a.host_files[FOLDER] if "-hourly-" in n]) == 4


@pytest.mark.req("V2-STBY-02")
def test_hourly_copies_never_push_a_nightly_backup_out():
    ident = "hub-1234abcd"
    nightly = [f"artisanhub-{ident}-202611{d:02d}-030000-full-a1b2c3.ahbackup" for d in range(1, 8)]
    hourly = [f"artisanhub-{ident}-202611{7 + h // 24:02d}-{h % 24:02d}3000-hourly-a1b2c3.ahbackup"
              for h in range(40)]  # fmt: skip
    drop = backups.to_remove(nightly + hourly, ident)
    assert drop == sorted(hourly[:16])


@pytest.mark.req("V2-STBY-03")
def test_a_standby_follows_the_main_server_and_says_what_it_holds(pair):
    pair.ready()
    view = pair.spare.standby.view()
    assert view["role"] == "standby" and view["ready"] and view["hub"] == HUB, view
    assert view["main"]["answers"] is True and view["error"] is None
    held = view["copy"]
    assert "-full-" in held["full"] and "-hourly-" in held["databases"]
    assert sorted(p.name for p in pair.spare.standby.dir.iterdir()) == sorted(
        [held["full"], held["databases"]]
    )
    # The main server's page says so.
    seen = pair.main.standby.view()["seen"]
    assert seen["ready"] is True and seen["made"] == held["made"]
    assert seen["name"] == "workshop-server"
    # The next copy replaces the one before.
    pair.clock.now += COPY_SECONDS
    pair.main.standby.tick()
    pair.spare.standby.tick()
    newer = pair.spare.standby.view()["copy"]
    assert newer["full"] == held["full"] and newer["databases"] > held["databases"]
    assert len(list(pair.spare.standby.dir.iterdir())) == 2
    # The passphrase is not kept anywhere, and nothing of the hub runs here.
    for path in pair.spare.settings.data_dir.rglob("*.json"):
        assert PASS not in path.read_text()
    assert pair.running(pair.b) == []


@pytest.mark.req("V2-STBY-03")
def test_what_cannot_become_a_standby_is_refused_and_leaves_nothing(pair):
    refused("STANDBY_NOT_KEPT", pair.spare.standby.follow, FOLDER, PASS)
    pair.main.standby.watch(True)
    pair.main.standby.tick()
    refused("BACKUP_BAD_PASSPHRASE", pair.spare.standby.follow, FOLDER, "not the passphrase")
    assert pair.spare.standby.role() is None and not list(pair.spare.standby.dir.iterdir())
    refused("STANDBY_HAS_HUB", pair.main.standby.follow, FOLDER, PASS)
    # With no full backup yet, it says so and takes nothing over.
    pair.spare.standby.follow(FOLDER, PASS)
    pair.spare.standby.tick(force=True)
    assert pair.spare.standby.view()["error"]["code"] == "STANDBY_NO_BACKUP"
    pair.up = False
    refused("STANDBY_NO_BACKUP", pair.spare.standby.take_over, True)
    pair.spare.standby.leave()
    assert pair.spare.standby.view()["role"] is None
    assert not pair.spare.store.load_secrets().has(backups.BACKUP_KEY)


@pytest.mark.req("V2-STBY-04")
def test_a_damaged_copy_is_not_kept_and_the_one_before_stays(pair):
    pair.ready()
    held = pair.spare.standby.view()["copy"]
    pair.clock.now += COPY_SECONDS
    pair.main.standby.tick()
    newest = max(n for n in pair.a.host_files[FOLDER] if "-hourly-" in n)
    data = bytearray(pair.a.host_files[FOLDER][newest].data)
    data[len(data) // 2] ^= 1
    pair.a.host_files[FOLDER][newest].data = bytes(data)
    pair.spare.standby.tick()
    view = pair.spare.standby.view()
    assert view["error"]["code"] == "BACKUP_CORRUPT" and view["copy"] == held
    assert sorted(p.name for p in pair.spare.standby.dir.iterdir()) == sorted(
        [held["full"], held["databases"]]
    )


@pytest.mark.req("V2-STBY-05")
def test_the_standby_takes_over_only_when_the_main_server_is_silent_with_the_newest_databases(pair):
    pair.ready()
    # An order comes in after the full backup; the next hourly copy has it.
    pair.pg_a.tables["hub"]["products"].append("the last order")
    pair.clock.now += COPY_SECONDS
    pair.main.standby.tick()
    pair.spare.standby.tick()
    refused("STANDBY_CONFIRM_OFF", pair.spare.standby.take_over, False)
    refused("STANDBY_MAIN_ANSWERS", pair.spare.standby.take_over, True)
    assert pair.running(pair.b) == [] and pair.spare.standby.role() == "standby"

    pair.up = False
    view = pair.spare.standby.take_over(True, background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    assert pair.pg_b.tables["hub"]["products"] == ["benchy", "planter", "the last order"]
    prefix = f"ahi-{pair.plan.install_id}"
    assert pair.b.volume_files[f"{prefix}-hub-data"]["uploads/benchy.3mf"].data == b"model bytes"
    assert pair.b.volume_files[f"{prefix}-spoolman-data"]["spoolman.db"].data == b"SQLite spools"
    assert set(pair.running(pair.b)) == set(pair.running(pair.a))
    # It is the main server now, backs up to the same place, and its copies are gone from the manager.
    assert pair.spare.standby.role() == "main" and pair.spare.backup_folder() == FOLDER
    assert not pair.spare.standby.dir.exists()
    assert view["standby"]["took_over"]["made"]
    pair.spare.start_backup("databases", background=False)
    assert pair.spare.backup_view()["last"]["state"] == "done"


@pytest.mark.req("V2-STBY-06")
def test_a_main_server_that_comes_back_stops_its_hub_and_stays_stopped(pair):
    pair.ready()
    pair.up = False
    was_running = pair.running(pair.a)
    assert was_running
    pair.spare.standby.take_over(True, background=False)
    pair.main.standby.on_start()  # its machine starts again, Docker having started the hub already
    assert pair.running(pair.a) == [] and pair.main.standby.stopped()
    assert {c.restart for c in pair.a.list_containers({INSTALL_LABEL: pair.plan.install_id})} == {"no"}
    # Nothing here works on the hub any more: no backup over the other's, no apply, no update.
    names = set(pair.a.host_files[FOLDER])
    refused("STANDBY_ELSEWHERE", pair.main.start_backup, "full")
    refused("STANDBY_ELSEWHERE", pair.main.start_apply)
    pair.clock.now += COPY_SECONDS
    pair.main.standby.tick()
    assert set(pair.a.host_files[FOLDER]) == names
    # Started by hand, it is stopped again.
    pair.a.start(was_running[0])
    pair.main.standby.tick()
    assert pair.running(pair.a) == []
    # The server that took over sees its own note and carries on.
    pair.spare.standby.tick(force=True)
    assert pair.spare.standby.role() == "main" and pair.running(pair.b)


@pytest.mark.req("V2-STBY-07")
def test_the_hub_goes_back_to_the_first_server_which_stops_the_other(pair):
    pair.ready()
    pair.up = False
    was_running = pair.running(pair.a)
    pair.spare.standby.take_over(True, background=False)
    pair.main.standby.on_start()
    refused("STANDBY_CONFIRM_OFF", pair.main.standby.run_here, False)
    pair.up = True
    refused("STANDBY_MAIN_ANSWERS", pair.main.standby.run_here, True)
    pair.up = False
    assert pair.main.standby.run_here(True)["role"] == "main"
    assert pair.running(pair.a) == was_running
    assert "unless-stopped" in {
        c.restart for c in pair.a.list_containers({INSTALL_LABEL: pair.plan.install_id})
    }
    pair.spare.standby.on_start()
    assert pair.spare.standby.stopped() and pair.running(pair.b) == []


@pytest.mark.req("V2-STBY-07")
def test_the_old_main_server_becomes_the_standby_after_a_yes(pair):
    pair.ready()
    pair.up = False
    pair.spare.standby.take_over(True, background=False)
    pair.main.standby.on_start()
    pair.spare._apply_overrides["clock"] = pair.main._apply_overrides["clock"]
    pair.spare.start_backup("full", background=False)
    pair.clock.now += COPY_SECONDS
    pair.spare.standby.tick()
    pair.up = True
    refused("RESTORE_CONFIRM_NEEDED", pair.main.standby.follow, FOLDER, PASS)
    assert pair.a.list_volumes({INSTALL_LABEL: pair.plan.install_id})
    pair.main.standby.follow(FOLDER, PASS, confirm=True)
    pair.main.standby.tick(force=True)
    view = pair.main.standby.view()
    assert view["role"] == "standby" and view["ready"], view
    # Its own older copy is gone, except the model files, which no backup holds (V1-BACK-08).
    kept = [v.name for v in pair.a.list_volumes({INSTALL_LABEL: pair.plan.install_id})]
    assert kept == [f"ahi-{pair.plan.install_id}-hub-library"]
    assert pair.a.volume_files[kept[0]]


@pytest.mark.req("V2-STBY-06")
def test_only_a_note_signed_with_the_backup_key_stops_a_hub(pair):
    pair.main.standby.watch(True)
    secrets = pair.main.store.load_secrets()
    note = {"server": "someone", "turn": 99, "at": "2026-11-10T00:00:00+00:00"}
    ident = pair.plan.install_id
    for text in (
        standby.seal(b"x" * 32, ACTIVE_NOTE, note),
        # The right key, but a note of the other kind passed off as this one.
        standby.seal(base64.b64decode(secrets.get(backups.BACKUP_KEY)), STANDBY_NOTE, note),
        base64.b64encode(b"{}").decode(),
    ):
        standby.write_note(pair.a, ident, FOLDER, secrets, ACTIVE_NOTE, text)
        pair.main.standby.look()
        assert pair.main.standby.role() == "main" and pair.running(pair.a)


@pytest.mark.req("V2-STBY-05")
def test_a_take_over_with_the_backup_place_gone_says_so_later(pair):
    pair.ready()
    pair.up = False
    pair.b.fail_on("start", f"ahi-{pair.plan.install_id}-backup-notes", "DRIVER_OPERATION_FAILED")
    view = pair.spare.standby.take_over(True, background=False)
    assert view["apply"]["state"] == "done"
    assert pair.spare.standby.load()["unsaid"] is True
    pair.b._failures.clear()
    pair.spare.standby.tick(force=True)
    assert pair.spare.standby.load()["unsaid"] is False
    pair.main.standby.on_start()
    assert pair.main.standby.stopped()


@pytest.mark.req("V2-STBY-08")
def test_a_standby_switches_to_the_installer_the_main_server_runs(pair, monkeypatch):
    from manager import trains

    image = f"{trains.INSTALLER_IMAGE}:sha-abc1234"
    numbers = {"now": 300}
    monkeypatch.setattr(
        type(pair.main.updater),
        "running",
        staticmethod(lambda: {"number": numbers["now"], "version": f"2026.12.30-{numbers['now']}"}),
    )
    monkeypatch.setattr(
        type(pair.main), "_release",
        lambda self: {**self.updater.running(), "installer": image},
    )  # fmt: skip
    pair.main.standby.watch(True)
    pair.main.start_backup("full", background=False)
    pair.main.standby.tick()
    numbers["now"] = 299
    # The spare's manager is a container of its own, which its supervisor replaces.
    pair.spare.settings = pair.spare.updater.settings = pair.spare.standby.settings = type(
        pair.spare.settings
    )(**{**vars(pair.spare.settings), "self_container": "manager"})
    pair.b.images.add("old")
    pair.b.create_container(
        ContainerSpec(name="manager", image="old", labels=tuple(install_labels("other").items()))
    )
    pair.b.start("manager")
    pair.spare.standby.follow(FOLDER, PASS)
    pair.b.image_envs = {image: {trains.NUMBER_ENV: "300"}}
    monkeypatch.setattr(
        pair.b, "image_info",
        lambda ref: type("I", (), {"id": "sha256:1", "env": pair.b.image_envs.get(ref, {}), "labels": {}})(),
    )  # fmt: skip
    pair.b.images.add(image)
    pair.spare.standby.tick(force=True)
    run = pair.spare.updater.run()
    assert run["state"] == "switching" and run["to"]["installer"] == image and run["standby"], (
        pair.spare.standby.view()["error"]
    )
    # The new manager only has to be the right build: there is no hub here to install.
    numbers["now"] = 300
    pair.spare.updater._verdict(run, "install", pair.spare.updater._install)
    from manager.update_supervisor import VERDICT_FILE, read_json

    assert read_json(pair.spare.updater.dir / VERDICT_FILE)["ok"] is True


@pytest.mark.req("V2-STBY-05")
def test_a_part_removed_since_the_full_backup_does_not_come_back(pair, tmp_path):
    pair.main.start_backup("full", background=False)
    name = pair.main.backup_view()["last"]["name"]
    full = pair.main._open_backup(FOLDER, name, PASS)
    newer = pair.main._open_backup(FOLDER, name, PASS)
    newer.plan = newer.plan.model_copy(
        update={
            "components": {
                **newer.plan.components,
                "models": newer.plan.components["models"].model_copy(update={"mode": "skip"}),
            }
        }
    )
    newer.members = [m for m in newer.members if m["kind"] == "postgres"]
    both = backups.combine(full, newer, tmp_path)
    parts = {m["component"] for m in both.members}
    assert "hub" in parts and "models" not in parts

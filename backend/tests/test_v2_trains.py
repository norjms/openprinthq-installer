"""Release trains and automatic updates (V2-TRAIN-01 to V2-TRAIN-08). Fakes only: a whole update runs here,
with the old manager, the supervisor and the new manager each doing its own part over one data volume."""

import json
import time
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest

from manager import components as comp
from manager import farm_printers, trains
from manager import updater as updater_module
from manager.driver import ContainerSpec, ImageInfo
from manager.errors import InstallerError
from manager.installer import Installer
from manager.main import create_app
from manager.update_supervisor import Supervisor
from tests.support.api import signed_in
from tests.test_v1_backup import FOLDER, _set_up_backups
from tests.test_v2_manage import _installed

OLD_IMAGE = "ghcr.io/norjms/openprinthq-installer:sha-aaaaaaa@sha256:" + "a" * 64
NEW_IMAGE = "ghcr.io/norjms/openprinthq-installer:sha-bbbbbbb@sha256:" + "b" * 64
MANAGER = "artisanhub-manager"
NIGHT = datetime(2026, 12, 23, 10, 45, tzinfo=UTC)  # 4:45 AM in Chicago
NOON = datetime(2026, 12, 22, 18, 0, tzinfo=UTC)


def record(train="beta", number=160, image=NEW_IMAGE, **more):
    return {
        "schema": 1,
        "train": train,
        "number": number,
        "version": f"2026.12.22-{number}",
        "commit": "c" * 40,
        "built_at": "2026-12-22T03:40:00+00:00",
        "published_at": "2026-12-22T04:10:00+00:00",
        "installer": image,
        "parts": {},
        "changes": ["Printer pages load faster"],
        **more,
    }


def published(**by_train):
    def fetch(train, url, image):
        found = by_train.get(train)
        if isinstance(found, InstallerError):
            raise found
        return trains.Release.model_validate(found) if found else None

    return fetch


class World:
    """An installation with its manager in a container, and what each manager in turn does."""

    def __init__(self, tmp_path, monkeypatch, number=150):
        self.monkeypatch = monkeypatch
        self.first, self.driver = _installed(tmp_path)
        self.hub = self.first._hub
        self.pg_connect = self.first._apply_overrides["pg"]
        self.now = NOON
        self.printers = [{"name": "MK4S", "connected": True, "state": "IDLE"}]
        monkeypatch.setattr(farm_printers, "states", lambda http, secrets: self.printers)
        monkeypatch.setattr(farm_printers, "listed", lambda http, secrets: self.printers)
        self.driver.images |= {OLD_IMAGE, NEW_IMAGE}
        for image, n in ((OLD_IMAGE, number), (NEW_IMAGE, 160)):
            self.driver.image_infos[image] = ImageInfo(id=image, env={trains.NUMBER_ENV: str(n)})
        self.driver.create_container(ContainerSpec(name=MANAGER, image=OLD_IMAGE))
        self.driver.start(MANAGER)
        self.published = {"beta": record()}
        self.hub.release_settings = {
            "train": "beta",
            "automatic": False,
            "timezone": "America/Chicago",
            "request": None,
        }
        self.catalogues = {OLD_IMAGE: comp.CATALOGUE, NEW_IMAGE: self._newer_catalogue()}
        self.migrates = False
        self.slept = 0.0
        self.booted: set[str] = set()
        self.never_starts = False
        self.manager = self.boot()

    @staticmethod
    def _newer_catalogue():
        """What the newer release pins: another build of the hub."""
        hub = comp.CATALOGUE["hub"]
        image = "ghcr.io/norjms/openprinthq:sha-bbbbbbb@sha256:" + "b" * 64
        services = tuple(replace(s, image=image) if s.image == comp.HUB_IMAGE else s for s in hub.services)
        assert services != hub.services
        return {**comp.CATALOGUE, "hub": replace(hub, services=services)}

    def boot(self, ticks=False):
        """The manager container's process, from the image it runs."""
        image = self.driver.inspect(MANAGER).image
        self.monkeypatch.setattr(comp, "CATALOGUE", self.catalogues[image])
        self.monkeypatch.setenv(trains.NUMBER_ENV, self.driver.image_infos[image].env[trains.NUMBER_ENV])
        n = self.driver.image_infos[image].env[trains.NUMBER_ENV]
        self.monkeypatch.setenv(trains.VERSION_ENV, f"2026.12.22-{n}")
        made = Installer(
            replace(self.first.settings, self_container=MANAGER),
            driver_factory=lambda: self.driver,
            hub=self.hub,
            step_context=self.first._step_context,
            apply_overrides=self.first._apply_overrides,
            preflight_overrides=self.first._preflight_overrides,
            name_taken=lambda name: False,
        )
        made.license_post, made.license_public_key = self.first.license_post, self.first.license_public_key
        made.updater.fetch = lambda *a: published(**self.published)(*a)
        made.updater.wall = lambda: self.now.timestamp()
        made.updater.sleep = lambda s: None
        made.updater.free_bytes = lambda: 100 * 1000**3
        self.booted.add(self.driver.inspect(MANAGER).id)
        return made

    def _sleep(self, seconds):
        """While the supervisor waits, the manager it started does its part."""
        self.slept += 100
        found = self.driver.inspect(MANAGER)
        if found is None or not found.running or found.id in self.booted and found.image == NEW_IMAGE:
            return
        if found.image == NEW_IMAGE and self.never_starts:
            self.driver.containers[MANAGER].health = "unhealthy"
            return
        self.manager = self.boot()
        if found.image == NEW_IMAGE and self.migrates:
            tables = self.pg_tables()
            tables["new_table"] = []
        self.manager.updater.on_start()
        self.manager.updater.wait()

    def pg_tables(self):
        return self.pg.tables.setdefault(comp.MANAGED_DB_NAME, {})

    @property
    def pg(self):
        return self.pg_connect.__closure__[[*self.pg_connect.__code__.co_freevars].index("pg")].cell_contents

    def supervise(self):
        Supervisor(
            self.first.settings.data_dir,
            self.driver,
            clock=lambda: time.time() + self.slept,
            sleep=self._sleep,
        ).run()
        self.manager.updater.tick()

    def update(self, automatic=False):
        self.manager.updater.read_choices()
        self.manager.updater.check()
        self.manager.updater.start(automatic=automatic, background=False)

    @property
    def run(self):
        return self.manager.updater.run()

    def hub_image(self):
        plan = self.manager.load().plan
        return self.driver.inspect(f"ahi-{plan.install_id}-hub-hub").image

    def last(self):
        return self.manager.updater.view()["last"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


# The records


@pytest.mark.req("V2-TRAIN-01")
def test_a_record_is_read_only_when_it_names_this_installers_image_by_digest_and_its_own_number():
    good = trains.Release.model_validate(record(apps={"ios": {"build": "1"}}))
    assert good.number == 160 and good.record()["schema"] == 1
    for bad in (
        record(version="2026.12.22-161"),
        record(schema=2),
        record(train="edge"),
        record(commit="abc"),
        record(parts={"hub": "ghcr.io/norjms/openprinthq:latest"}),
        record(number=0, version="2026.12.22-0"),
    ):
        with pytest.raises(ValueError):
            trains.Release.model_validate(bad)
    assert trains.is_installer_image(NEW_IMAGE)
    assert not trains.is_installer_image("ghcr.io/norjms/openprinthq-installer:latest")
    assert not trains.is_installer_image(NEW_IMAGE.replace("norjms/", "someone/"))


@pytest.mark.req("V2-TRAIN-01")
def test_a_train_that_is_empty_unreachable_or_wrong_is_told_apart():
    def answering(handler):
        return lambda: httpx.Client(transport=httpx.MockTransport(handler))

    asked = []

    def serve(request):
        asked.append(str(request.url))
        return httpx.Response(200, json=record())

    assert trains.fetch("beta", http=answering(serve)).version == "2026.12.22-160"
    assert asked == [trains.RECORDS_URL + "beta.json"]
    assert trains.fetch("stable", http=answering(lambda r: httpx.Response(404))) is None

    def down(request):
        raise httpx.ConnectError("no route")

    cases = {
        "UPDATE_CHANNEL_UNREACHABLE": [down, lambda r: httpx.Response(503)],
        "UPDATE_CHANNEL_BAD": [
            lambda r: httpx.Response(200, text="not json"),
            lambda r: httpx.Response(200, json=record(train="nightly")),
            lambda r: httpx.Response(200, json=record(image="ghcr.io/someone/else:1@sha256:" + "d" * 64)),
        ],
    }
    for code, handlers in cases.items():
        for handler in handlers:
            with pytest.raises(InstallerError) as err:
                trains.fetch("beta", http=answering(handler))
            assert err.value.code == code


@pytest.mark.req("V2-TRAIN-01")
def test_the_tool_writes_promotes_and_checks_records(tmp_path, capsys):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "tools" / "release_train.py"
    spec = importlib.util.spec_from_file_location("release_train", path)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    args = ["write", "--train", "beta", "--commit", "c" * 40, "--number", "160", "--installer", NEW_IMAGE]
    assert tool.main([*args, "--built-at", "2026-12-22T21:40:00-06:00", "--change", "One line"]) == 0
    made = json.loads(capsys.readouterr().out)
    # The date is the build's in UTC, and every part this build pins is named by digest.
    assert made["version"] == "2026.12.23-160" and made["parts"]["hub"] == comp.HUB_IMAGE
    assert set(made["parts"]) >= {"ophq-engine", "ophq-web", "postgres", "gyroidhub", "spoolman"}
    beta = tmp_path / "beta.json"
    beta.write_text(json.dumps({**made, "apps": {"ios": {"build": "7"}}}))
    assert tool.main(["promote", "--train", "stable", str(beta)]) == 0
    stable = json.loads(capsys.readouterr().out)
    assert stable["train"] == "stable" and stable["apps"] == {"ios": {"build": "7"}}
    assert {k: v for k, v in stable.items() if k not in ("train", "published_at")} == {
        k: v for k, v in json.loads(beta.read_text()).items() if k not in ("train", "published_at")
    }
    beta.write_text(json.dumps({**made, "installer": "ghcr.io/norjms/openprinthq-installer:latest"}))
    assert tool.main(["check", str(beta)]) == 1


# Choosing


@pytest.mark.req("V2-TRAIN-02")
def test_the_hub_keeps_the_owners_answers_and_hears_how_updates_stand(world):
    updater = world.manager.updater
    world.hub.release_settings.update(train="nightly")
    world.published = {"beta": record(), "nightly": record("nightly", 170)}
    updater.tick()
    status, _ = world.hub.release_told[-1]
    assert status["train"] == "nightly" and status["automatic"] is False
    assert status["running"] == {"number": 150, "version": "2026.12.22-150"}
    assert status["available"]["version"] == "2026.12.22-170"
    assert status["trains"]["beta"]["number"] == 160 and status["trains"]["stable"] is None
    told = len(world.hub.release_told)
    updater.tick()
    assert len(world.hub.release_told) == told  # nothing new to say
    # A hub from before the setting: the default train, never automatic, and nothing breaks.
    world.hub.release_settings = None
    (world.first.settings.data_dir / "updates.json").unlink()
    updater.tick()
    assert updater.view()["train"] == "stable" and updater.view()["automatic"] is False


@pytest.mark.req("V2-TRAIN-02")
def test_an_older_or_empty_train_changes_nothing_until_it_has_a_newer_release(world):
    updater = world.manager.updater
    world.hub.release_settings.update(train="stable", automatic=True)
    world.now = NIGHT
    for stable in (None, record("stable", 140), record("stable", 150)):
        world.published = {"stable": stable, "beta": record()}
        updater.read_choices()
        updater.check()
        assert updater.available() is None
        updater.tick()
        assert world.run == {}
        with pytest.raises(InstallerError) as err:
            updater.start(automatic=False)
        assert err.value.code == "UPDATE_NONE"


# When


@pytest.mark.req("V2-TRAIN-03")
def test_the_trains_are_read_once_a_day_after_a_passed_build_is_published_and_when_asked(world):
    updater = world.manager.updater
    updater.tick()
    assert updater.journal()["checked_at"] == NOON.isoformat()

    def checked_at(now):
        world.now = now
        updater.tick()
        return updater.journal()["checked_at"]

    # 2:00 AM in Chicago is the latest a build is published; 4:30 AM is when the trains are read.
    assert checked_at(datetime(2026, 12, 23, 10, 29, tzinfo=UTC)) == NOON.isoformat()
    after = datetime(2026, 12, 23, 10, 31, tzinfo=UTC)
    assert checked_at(after) == after.isoformat()
    assert checked_at(after.replace(hour=23)) == after.isoformat()
    # Asked for from the hub: at once, and only once for each press.
    world.hub.release_settings["request"] = {"id": "7", "kind": "check"}
    pressed = after.replace(hour=23, minute=40)
    assert checked_at(pressed) == pressed.isoformat()
    assert world.hub.release_told[-1][1] == "7" and world.hub.release_settings["request"] is None
    # A train that cannot be read says so, keeps what was known, and is tried again after a while.
    world.published = {"beta": InstallerError("UPDATE_CHANNEL_UNREACHABLE", "beta: ConnectError")}
    next_day = datetime(2026, 12, 24, 10, 31, tzinfo=UTC)
    assert checked_at(next_day) == pressed.isoformat()
    view = updater.view()
    assert view["check_error"]["code"] == "UPDATE_CHANNEL_UNREACHABLE"
    assert view["available"]["number"] == 160
    world.published = {"beta": record()}
    assert checked_at(next_day.replace(minute=40)) == pressed.isoformat()
    assert checked_at(next_day.replace(minute=50)) == next_day.replace(minute=50).isoformat()


@pytest.mark.req("V2-TRAIN-03")
def test_the_owner_hears_once_of_a_release_that_waits_for_them(world):
    updater = world.manager.updater
    updater.read_choices()
    updater.check()
    updater.check()
    assert world.hub.notices == [("openprinthq", "2026.12.22-160", True)]
    world.hub.release_settings["automatic"] = True
    world.published = {"beta": record(number=161)}
    updater.read_choices()
    updater.check()
    assert len(world.hub.notices) == 1  # it installs itself


@pytest.mark.req("V2-TRAIN-04")
def test_an_automatic_update_waits_for_the_morning_the_printers_the_desktops_and_backups(world):
    updater = world.manager.updater
    world.hub.release_settings["automatic"] = True
    updater.tick()
    assert world.run == {} and updater.view()["waiting"] is None  # not at noon
    world.now = NIGHT

    def waits_for(code):
        updater.tick()
        assert world.run == {}
        assert updater.view()["waiting"]["code"] == code

    waits_for("UPDATE_NEEDS_BACKUP")
    world.first.updater = updater
    _set_up_backups(world.manager)
    world.printers[0]["state"] = "PAUSE"
    waits_for("UPDATE_PRINTING")
    assert updater.view()["waiting"]["detail"] == "MK4S"
    world.printers[0].update(connected=False)  # what it last did, not what it does
    world.manager.updater._someone_on_a_desktop = lambda driver: True
    waits_for("UPDATE_DESKTOP_IN_USE")
    world.manager.updater._someone_on_a_desktop = lambda driver: False
    updater.free_bytes = lambda: 10 * 1000**3
    waits_for("UPDATE_NO_SPACE")
    updater.free_bytes = lambda: 100 * 1000**3

    def silent(http, secrets):
        raise InstallerError("OPHQ_UNREACHABLE", "printers: ConnectError")

    world.monkeypatch.setattr(farm_printers, "states", silent)
    waits_for("UPDATE_FARM_UNREADABLE")
    world.monkeypatch.setattr(farm_printers, "states", lambda http, secrets: world.printers)
    updater.tick()
    updater.wait()
    assert world.run["state"] == "switching" and world.run["automatic"] is True


@pytest.mark.req("V2-TRAIN-04")
def test_a_print_stops_the_owners_own_update_too_and_the_page_says_which_printer(world):
    updater = world.manager.updater
    updater.tick()
    world.printers[0]["state"] = "RUNNING"
    world.hub.release_settings["request"] = {"id": "1", "kind": "install"}
    updater.tick()
    assert world.run == {}
    refused = updater.view()["refused"]
    assert refused["code"] == "UPDATE_PRINTING" and refused["detail"] == "MK4S"
    world.hub.release_settings["request"] = {"id": "2", "kind": "check"}
    updater.tick()
    assert updater.view()["refused"] is None  # what was asked next takes its place


# The update


@pytest.mark.req("V2-TRAIN-05")
def test_an_update_backs_up_switches_the_manager_installs_the_parts_and_checks_them(world):
    _set_up_backups(world.manager)
    before = world.hub_image()
    old = world.driver.inspect(MANAGER)
    world.update()
    assert world.run["state"] == "switching"
    assert [n for n in world.driver.host_files[FOLDER] if "-full-" in n]  # backed up first
    helper = world.driver.containers[f"{MANAGER}-updater"]
    assert helper.running and helper.spec.image == OLD_IMAGE and not helper.spec.ports
    assert world.hub_image() == before  # nothing has changed yet
    world.supervise()
    assert world.last()["result"] == "installed", world.run
    assert world.hub_image() != before
    now = world.driver.inspect(MANAGER)
    assert now.image == NEW_IMAGE and now.running
    kept = world.driver.inspect(f"{MANAGER}-previous")
    assert kept.id == old.id and not kept.running and kept.restart == "no"
    assert world.driver.containers[f"{MANAGER}-updater"].spec.restart == "no"
    assert comp.MANAGER_ALIAS in world.driver.containers[MANAGER].spec.aliases
    view = world.manager.updater.view()
    assert view["running"]["number"] == 160 and view["available"] is None and view["update"] is None
    # The hub's alert about it is closed.
    assert world.hub.notices[-1] == ("openprinthq", "2026.12.22-160", False)


@pytest.mark.req("V2-TRAIN-05")
def test_the_installer_must_be_the_build_the_train_names(world):
    world.driver.image_infos[NEW_IMAGE] = ImageInfo(id=NEW_IMAGE, env={trains.NUMBER_ENV: "161"})
    world.update()
    assert world.run["state"] == "stopped" and world.run["error"]["code"] == "UPDATE_CHANNEL_BAD"
    assert world.driver.inspect(f"{MANAGER}-updater") is None
    world.manager.updater.tick()
    assert world.last()["result"] == "stopped"


@pytest.mark.req("V2-TRAIN-05")
def test_nothing_else_changes_the_installation_while_it_updates(world):
    world.update()
    for refused in (
        lambda: world.manager.apply_update(background=False),
        lambda: world.manager.start_backup(),
        lambda: world.manager.updater.start(automatic=False),
    ):
        with pytest.raises(InstallerError) as err:
            refused()
        assert err.value.code == "UPDATE_RUNNING"
    _set_up_backups(world.manager)
    assert world.manager.run_schedule_once(NIGHT) is False


@pytest.mark.req("V2-TRAIN-05")
def test_a_print_begun_during_the_download_stops_it_before_anything_is_replaced(world):
    before = world.hub_image()
    pull = world.driver.pull

    def slow(image, progress=None):
        world.printers[0]["state"] = "RUNNING"
        return pull(image, progress)

    world.driver.pull = slow
    world.update()
    assert world.run["state"] == "stopped" and world.run["error"]["code"] == "UPDATE_PRINTING"
    # The same for one begun while the manager is switched: the new one replaces nothing and goes.
    world.driver.pull = pull
    world.printers[0]["state"] = "IDLE"
    world.now = NIGHT
    world.manager.updater.start(automatic=False, background=False)
    world.printers[0]["state"] = "RUNNING"
    world.supervise()
    assert world.last()["result"] == "stopped" and world.last()["error"]["code"] == "UPDATE_PRINTING"
    assert world.driver.inspect(MANAGER).image == OLD_IMAGE and world.hub_image() == before
    assert not world.manager.updater.view()["failed_before"]  # nothing wrong with the release


# Going back


@pytest.mark.req("V2-TRAIN-06")
def test_a_release_that_fails_is_undone_with_the_databases_it_changed(world):
    before = world.hub_image()
    old = world.driver.inspect(MANAGER).id
    world.pg_tables()["orders"] = ["one"]
    world.migrates = True
    hub = world.hub
    health = hub.health

    def broken():
        if world.driver.inspect(MANAGER).image == NEW_IMAGE:
            raise InstallerError("HUB_NOT_READY", "migrations failed")
        return health()

    hub.health = broken
    world.update()
    farm_before = dict(world.pg.tables.get(comp.OPHQ_CONTROL_DB, {}))
    world.supervise()
    last = world.last()
    assert last["result"] == "rolled_back" and last["error"]["code"] == "SERVICE_NOT_READY"
    assert world.driver.inspect(MANAGER).id == old and world.driver.inspect(MANAGER).running
    assert world.driver.inspect(f"{MANAGER}-previous") is None
    assert world.hub_image() == before
    # The hub's database is as it was, and nothing else is in it: the changed one is kept in a file, not
    # deleted. The farm's, which the release did not change, was left alone.
    assert world.pg_tables() == {"orders": ["one"]}
    assert not world.pg.aside[comp.MANAGED_DB_NAME]
    kept = world.manager.updater.dir / "aside" / "database.pgdump"
    assert "new_table" in json.loads(kept.read_bytes())["tables"]
    assert world.pg.restored == [comp.MANAGED_DB_NAME]
    assert world.pg.tables.get(comp.OPHQ_CONTROL_DB, {}) == farm_before
    view = world.manager.view()
    assert view["stage"] == "summary" and view["update"] == {"ready": False, "changes": 0}
    # Not tried again on its own, only by the owner.
    updater = world.manager.updater
    assert updater.view()["failed_before"] is True
    world.hub.release_settings["automatic"] = True
    world.now = NIGHT
    updater.tick()
    assert updater.view()["waiting"]["code"] == "UPDATE_FAILED_BEFORE"
    hub.health = health
    world.booted.clear()
    updater.start(automatic=False, background=False)
    world.supervise()
    assert world.last()["result"] == "installed"
    assert not kept.exists()


@pytest.mark.req("V2-TRAIN-06")
def test_going_back_does_not_wait_for_a_copy_it_cannot_make(world, tmp_path, monkeypatch):
    """The database of a release that failed is worth keeping, but not at the price of the way back; and
    a way back cut off after that copy does not write an empty database over it."""
    tables = world.pg_tables()
    tables["orders"] = ["one"]
    rewind = updater_module.Rewind(None, tmp_path / "loaded.json", {}, tmp_path / "aside")
    plan, env = world.manager.load().plan, world.manager.apply_env()
    rewind._keep(plan, env, "database")
    kept = tmp_path / "aside" / "database.pgdump"
    whole = kept.read_bytes()
    assert json.loads(whole)["tables"]["orders"] == ["one"]
    tables.clear()
    rewind._keep(plan, env, "database")
    assert kept.read_bytes() == whole
    kept.unlink()

    def full(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(updater_module.backups, "_dump", full)
    rewind._keep(plan, env, "database")
    assert not kept.exists()


@pytest.mark.req("V2-TRAIN-06")
def test_a_manager_that_never_starts_is_replaced_by_the_one_before(world):
    before = world.hub_image()
    world.never_starts = True
    world.update()
    world.supervise()
    assert world.last()["result"] == "rolled_back"
    assert world.last()["error"]["code"] == "UPDATE_MANAGER_UNHEALTHY"
    assert world.driver.inspect(MANAGER).image == OLD_IMAGE and world.hub_image() == before


@pytest.mark.req("V2-TRAIN-06")
def test_a_part_that_stops_after_the_update_undoes_it_but_one_already_down_does_not(world):
    plan = world.manager.load().plan
    spoolman = f"ahi-{plan.install_id}-spoolman-spoolman"
    assert world.driver.inspect(spoolman) is not None
    updater = world.manager.updater
    updater.read_choices()
    run = {"unwell": [], "printers": 1}
    assert updater._problem(run) == ""
    world.driver.containers[spoolman].health = "unhealthy"
    assert updater._problem(run) == "spoolman-spoolman: unhealthy"
    assert updater._problem({"unwell": [spoolman], "printers": 1}) == ""
    assert "2 printers" in updater._problem({"unwell": [spoolman], "printers": 2})


@pytest.mark.req("V2-TRAIN-06")
def test_an_update_cut_off_before_the_switch_changed_nothing(world):
    world.manager.updater.read_choices()
    world.manager.updater.check()
    world.manager.updater._prepare = lambda run, release: None  # the machine loses power here
    world.manager.updater.start(automatic=False, background=False)
    assert world.run["state"] == "preparing"
    again = world.boot()
    assert again.updater.on_start() is False
    again.updater.tick()
    assert again.updater.view()["last"]["error"]["code"] == "UPDATE_INTERRUPTED"


# The switch


@pytest.mark.req("V2-TRAIN-04")
def test_an_automatic_update_that_could_not_be_prepared_is_tried_again_the_next_morning(world):
    _set_up_backups(world.manager)
    world.hub.release_settings["automatic"] = True
    updater = world.manager.updater
    world.now = NIGHT
    world.driver.fail_on("pull", NEW_IMAGE, "DRIVER_PULL_FAILED")
    updater.tick()
    updater.wait()
    for minute in (46, 50, 55):
        world.now = NIGHT.replace(minute=minute)
        updater.tick()
        assert world.run["state"] == "stopped"
    assert updater.view()["waiting"]["code"] == "DRIVER_PULL_FAILED"
    world.now = NIGHT.replace(day=24)
    updater.tick()
    updater.wait()
    assert world.run["state"] == "switching"


@pytest.mark.req("V2-LIC-06")
def test_an_automatic_update_goes_on_while_a_new_agreement_waits_to_be_accepted(world):
    """The update runs to its end, before and after the new manager starts, and accepts nothing by itself."""
    world.monkeypatch.setattr(Installer, "license_accepted", lambda self: False)
    world.hub.release_settings["automatic"] = True
    _set_up_backups(world.manager)
    before = world.hub_image()
    world.now = NIGHT
    world.update(automatic=True)
    world.supervise()
    assert world.last()["result"] == "installed", world.run
    assert world.hub_image() != before
    assert world.manager.license_accepted() is False


@pytest.mark.req("V2-TRAIN-07")
def test_turning_automatic_updates_off_stops_one_before_the_switch_and_never_halfway(world):
    _set_up_backups(world.manager)
    world.hub.release_settings["automatic"] = True
    world.now = NIGHT
    before = world.hub_image()
    pull = world.driver.pull

    def off(image, progress=None):
        world.hub.release_settings["automatic"] = False
        return pull(image, progress)

    world.driver.pull = off
    world.update(automatic=True)
    assert world.run["state"] == "stopped" and world.run["error"] is None
    assert world.driver.inspect(f"{MANAGER}-updater") is None and world.hub_image() == before
    world.manager.updater.tick()
    assert world.run["state"] == "stopped"  # and none starts again
    # Turned off once the switch has begun, the update finishes.
    world.now = NIGHT.replace(minute=55)
    world.driver.pull = pull
    world.hub.release_settings["automatic"] = True
    world.update(automatic=True)
    world.hub.release_settings["automatic"] = False
    world.supervise()
    assert world.last()["result"] == "installed"


@pytest.mark.req("V2-TRAIN-08")
def test_the_images_of_the_release_before_last_are_removed(world):
    old = ["ghcr.io/norjms/openprinthq:sha-0000000@sha256:" + "0" * 64, comp.HUB_IMAGE]
    world.driver.images |= set(old)
    world.manager.updater._save_journal(images=[[comp.HUB_IMAGE], old])
    world.update()
    world.supervise()
    assert old[0] not in world.driver.images and comp.HUB_IMAGE in world.driver.images


@pytest.mark.req("V2-TRAIN-08")
def test_the_nightly_jobs_run_on_the_owners_clock(world, monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    world.manager.updater.read_choices()
    assert str(world.manager.local_now().tzinfo) == "America/Chicago"
    monkeypatch.setenv("TZ", "UTC")
    assert str(world.manager.local_now().tzinfo) != "America/Chicago"


@pytest.mark.req("V2-TRAIN-02")
def test_the_installers_own_api_shows_checks_and_installs(world):
    app = create_app(world.manager.settings, world.manager)
    client = signed_in(app, client=("127.0.0.1", 50000))
    world.manager.updater.read_choices()
    assert client.post("/api/v1/install/release/check").json()["release"]["available"]["number"] == 160
    assert client.get("/api/v1/install/state").json()["release"]["train"] == "beta"
    r = client.post("/api/v1/install/release/install")
    assert r.status_code == 202 and r.json()["release"]["update"]["version"] == "2026.12.22-160"
    world.manager.updater.wait()


@pytest.mark.req("V2-TRAIN-03")
def test_the_times_come_from_the_environment_and_a_wrong_one_is_the_default():
    from manager.config import Settings

    plain = Settings.from_env({})
    assert (plain.update_check, plain.update_window) == ("04:30 America/Chicago", ("04:30", "08:00"))
    assert plain.releases_url == trains.RECORDS_URL
    env = {"AHI_UPDATE_CHECK": "05:15 Europe/Paris", "AHI_UPDATE_WINDOW": "01:00-02:30"}
    found = Settings.from_env(env)
    assert (found.update_check, found.update_window) == ("05:15 Europe/Paris", ("01:00", "02:30"))
    wrong = Settings.from_env({"AHI_UPDATE_CHECK": "25:00 Mars/Base", "AHI_UPDATE_WINDOW": "9-3"})
    assert wrong.update_check == plain.update_check and wrong.update_window == plain.update_window

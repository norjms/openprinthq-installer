"""Keeps the installation on its release train (V2-TRAIN-01 to V2-TRAIN-08, docs/release-trains.md).

The hub's Settings, Updates is where the owner chooses a train and turns automatic updates on or off. The
hub keeps those answers and never needs this installer; the manager reads them every few seconds with its own
key, does the work, and tells the hub how it stands.

Once a day, after the time a build that passed its tests has been published, the manager reads the trains.
With automatic updates on, a newer release on the chosen train is installed in the early morning, once nothing
would be disturbed: no printer printing, nobody on a desktop, backups set up. Otherwise the owner is told, and
installs it with a press.

An update is six steps. The first four are this manager's, and change nothing that runs:

1. ``check``: nothing is printing, and there is room.
2. ``backup``: a full backup, unless one from the last hours is there.
3. ``download``: the new installer, whose build must be the release the train names.
4. ``switch``: the same checks again; a copy of every database and of the manager's own files, for going
   back; then the supervisor (manager.update_supervisor) replaces the manager.

The new manager does the last two: ``install`` applies what it pins, and ``verify`` checks that every part
runs and stays running. If any of that fails, the supervisor brings the old manager back, and this module puts
back the databases the new release changed and applies the release it pins.

A release never goes down: databases only migrate forward, so choosing a train whose release is older than the
one running, or that has none, changes nothing until that train has a newer one.
"""

import hashlib
import json
import logging
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from datetime import time as clock_time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from manager import backups, trains
from manager import components as comp
from manager import interview as iv
from manager.apply.engine import desired_stack, prefix
from manager.driver.base import COMPONENT_LABEL, INSTALL_LABEL, Driver, Mount
from manager.errors import InstallerError, lookup
from manager.hubclient import HubClient
from manager.plan import Plan
from manager.secrets import SecretStore
from manager.state import write_atomic
from manager.trains import DEFAULT_TRAIN, TRAINS, Release
from manager.update_supervisor import (
    ACTIVE,
    HEARTBEAT_FILE,
    RUN_FILE,
    STATE_DIR,
    SUPERVISED,
    UPDATER_LABEL,
    VERDICT_FILE,
    read_json,
    updater_name,
)

log = logging.getLogger("manager.update")

JOURNAL_FILE = "updates.json"
PART = "openprinthq"  # the hub's name for this in its alerts
DEFAULT_ZONE = "America/Chicago"
TICK_SECONDS = 10
REPORT_SECONDS = 60  # the longest the hub goes without hearing how things stand
RECHECK_SECONDS = 3600  # in the install window, for a release published late
RETRY_SECONDS = 900  # before the trains are read again after they could not be
FRESH_BACKUP_SECONDS = 3 * 3600
FREE_BYTES = 15 * 1000**3
HISTORY = 20
VERIFY_LOOKS = 4  # how many times in a row every part must be running
VERIFY_POLL_SECONDS = 15
VERIFY_SECONDS = 600
# A printer in one of these states is working on a print, whichever kind it is.
PRINTING = {"RUNNING", "PRINTING", "PAUSE", "PAUSED", "PREPARE", "SLICING"}

STEPS: tuple[tuple[str, str], ...] = (
    ("check", "Check that nothing is printing"),
    ("backup", "Back up your hub"),
    ("download", "Download the new version"),
    ("switch", "Switch to it"),
    ("install", "Install each part"),
    ("verify", "Check that everything works"),
)

# The databases whose shape is compared around an update, with the component whose containers use each.
DATABASES = {
    "database": "hub",
    "auth": "auth",
    "directory": "directory",
    "openprinthq": "openprinthq",
    backups.OPHQ_ENGINE: "openprinthq",
}
# Parts that keep a database of their own in a volume, by the part's name in a release: copied unless
# the release says that part stays as it is.
VOLUME_PARTS = {"spoolman": ("spoolman", "data"), "gyroidhub": ("models", "data")}
SET_ASIDE = "set_aside_"
# Where a changed database goes while an update is undone, beside the snapshot (Updater.dir).
ASIDE_DIR = "aside"
COLUMNS = (
    "SELECT table_schema, table_name, column_name, data_type, is_nullable, column_default "
    "FROM information_schema.columns WHERE table_schema NOT IN ('pg_catalog', 'information_schema') "
    f"AND left(table_schema, {len(SET_ASIDE)}) <> '{SET_ASIDE}'"
)
SCHEMAS = (
    "SELECT schema_name FROM information_schema.schemata "
    "WHERE schema_name <> 'information_schema' AND left(schema_name, 3) <> 'pg_'"
)
# Where the apps record how far their migrations have run.
VERSION_TABLES = ("schema_version", "migrations", "metadata", "alembic_version")


class _Stopped(Exception):
    """The owner turned automatic updates off, or chose another train, before anything was replaced."""


def _supervisor_command() -> tuple[str, ...]:
    """What runs the supervisor in this manager's image: compiled, the image's entrypoint is the manager."""
    if "__compiled__" in globals() or getattr(sys, "frozen", False):
        return ("supervise-update",)
    return ("python", "-m", "manager", "supervise-update")


def daily_moment(text: str) -> tuple[clock_time, ZoneInfo]:
    """The time of day the trains are read, such as ``04:30 America/Chicago``."""
    at, _, zone = text.strip().partition(" ")
    hour, _, minute = at.partition(":")
    return clock_time(int(hour), int(minute or 0)), ZoneInfo(zone.strip() or DEFAULT_ZONE)


def last_moment(now: datetime, moment: tuple[clock_time, ZoneInfo]) -> datetime:
    at, zone = moment
    local = now.astimezone(zone)
    today = datetime.combine(local.date(), at, zone)
    return today if today <= local else datetime.combine(local.date() - timedelta(days=1), at, zone)


def next_moment(now: datetime, moment: tuple[clock_time, ZoneInfo]) -> datetime:
    at, zone = moment
    return datetime.combine(last_moment(now, moment).date() + timedelta(days=1), at, zone)


def _when(text: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _said(error: Any) -> dict[str, Any] | None:
    """An error as the screens show it."""
    if not isinstance(error, dict) or not error.get("code"):
        return None
    try:
        message = lookup(error["code"]).message
    except (InstallerError, KeyError):
        message = str(error.get("message") or error["code"])
    return {"code": error["code"], "message": message, "detail": str(error.get("detail") or "")}


# Databases around an update


def fingerprint(conn: Any) -> str:
    """What a database looks like: every column, and what its migrations recorded. The same before and after
    an update means the older release can go on using it, with whatever was written in between."""
    rows = [[str(v) for v in row] for row in conn.run(COLUMNS) or []]
    found = [sorted(rows)]
    for schema, table in sorted({(r[0], r[1]) for r in rows if r[1] in VERSION_TABLES}):
        found.append(sorted([str(v) for v in row] for row in conn.run(f'SELECT * FROM "{schema}"."{table}"')))
    return hashlib.sha256(json.dumps(found).encode()).hexdigest()


def _schemas(conn: Any) -> list[str]:
    return sorted(str(row[0]) for row in conn.run(SCHEMAS) or [])


def emptied(conn: Any) -> None:
    """Makes a database empty, for its copy to be loaded. What was in it is in a file by then: kept in the
    database itself, under schemas of other names, a program that looks a table up by its name alone found
    two of each and did not start."""
    for name in _schemas(conn):
        conn.run(f'DROP SCHEMA "{name}" CASCADE')
    conn.run('CREATE SCHEMA "public"')


def drop_set_aside(conn: Any) -> None:
    """What release 2026.12.31-280 and older ones left in a database when they went back."""
    for name in _schemas(conn):
        if name.startswith(SET_ASIDE):
            conn.run(f'DROP SCHEMA "{name}" CASCADE')


class Rewind(backups.Restorer):
    """Used by the old manager's apply while going back: in the database step, once Postgres answers and
    before anything that uses it is started, the databases the newer release changed are copied to a file in
    ``aside``, emptied, and loaded from the copies taken just before the switch. One it did not change keeps
    what was written since."""

    def __init__(self, opened: backups.Opened, record: Any, before: dict[str, str], aside: Path) -> None:
        super().__init__(opened, record)
        self.before = before
        self.aside = aside
        self.restored: list[str] = []

    def _stop(self, plan: Plan, env: Any, component: str) -> None:
        for found in env.driver.list_containers({INSTALL_LABEL: plan.install_id}):
            if found.running and found.labels.get(COMPONENT_LABEL) == component:
                env.driver.stop(found.name)

    def _keep(self, plan: Plan, env: Any, component: str) -> None:
        """The database as the newer release left it, in a file until the next update, should anyone need it.
        One that cannot be copied does not stop the way back: the hub runs again first."""
        kept = self.aside / f"{component}.pgdump"
        if kept.exists():
            return  # copied before this was cut off, when it was still whole
        self.aside.mkdir(parents=True, mode=0o700, exist_ok=True)
        part = kept.with_suffix(".part")

        def add(source: Any) -> None:
            with part.open("wb") as out:
                shutil.copyfileobj(source, out, 1 << 20)

        item = backups.Item(kept.name, "postgres", component)
        try:
            backups._dump(env.driver, plan, env.secrets, item, self.aside, add)  # noqa: SLF001
            part.replace(kept)
        except (InstallerError, OSError) as exc:
            log.warning("could not keep the %s database of the newer release: %s", component, exc)

    def databases(self, plan: Plan, env: Any) -> None:
        for component, was in self.before.items():
            if f"checked:{component}" not in self._done():
                with _connected(plan, env.secrets, component, env.pg) as conn:
                    changed = fingerprint(conn) != was
                if changed:
                    self._stop(plan, env, DATABASES[component])
                    self._keep(plan, env, component)
                    with _connected(plan, env.secrets, component, env.pg) as conn:
                        emptied(conn)
                else:
                    self._mark(component)  # nothing to load
                self._mark(f"checked:{component}")
            if component not in self._done():
                log.info("putting back the %s database as it was before the update", component)
                self._load(plan, env, component)
                self.restored.append(component)
        for member in self.opened.members:
            if member["kind"] == "volume" and member["name"] not in self._done():
                self._refill(plan, env, member)
                self._mark(member["name"])
                self.restored.append(member["component"])

    def _refill(self, plan: Plan, env: Any, member: dict[str, Any]) -> None:
        item = backups.Item(member["name"], "volume", member["component"], member["volume"])
        self._stop(plan, env, member["component"])
        mounts = (Mount(backups.volume_name(plan, item), "/v"),)
        empty = ("sh", "-c", "find /v -mindepth 1 -delete")
        with backups.helper(
            env.driver, plan.install_id, "restore-volume", command=empty, mounts=mounts
        ) as name:
            backups._run(env.driver, name, "RESTORE_DATABASE_FAILED", timeout=600)  # noqa: SLF001
            with self.opened.data[member["name"]].open("rb") as source:
                env.driver.copy_to(name, "/", source)


class _connected:  # noqa: N801 - used as a function, in a with statement
    def __init__(self, plan: Plan, secrets: SecretStore, component: str, connect: Any) -> None:
        self.args = (plan, secrets, component, connect)

    def __enter__(self) -> Any:
        plan, secrets, component, connect = self.args
        if connect is None:
            from manager.pg import connect
        t = backups.pg_target(plan, secrets, component)
        self.conn = connect(
            host=t.host, port=t.port, user=t.user, password=t.password, database=t.database, timeout=60
        )
        return self.conn

    def __exit__(self, *exc: Any) -> None:
        self.conn.close()


class Updater:
    """One per manager. ``tick`` runs every few seconds; an update runs on a thread of its own."""

    def __init__(self, installer: Any, wall: Callable[[], float] = time.time) -> None:
        self.installer = installer
        self.settings = installer.settings
        self.dir = self.settings.data_dir / "update"
        self.wall = wall
        self.sleep: Callable[[float], None] = time.sleep
        self.fetch: Callable[..., Release | None] = trains.fetch
        self.free_bytes: Callable[[], int] = lambda: shutil.disk_usage(self.settings.data_dir).free
        self.lock = threading.RLock()
        self._worker: threading.Thread | None = None
        self._stop = threading.Event()
        self._reported: tuple[str, float] = ("", 0.0)

    # What this manager is

    @staticmethod
    def running() -> dict[str, Any]:
        """The release this manager is, from its image; ``number`` None for one built by hand."""
        number = os.environ.get(trains.NUMBER_ENV, "").strip()
        if not number.isdigit() or int(number) == 0:
            return {"number": None, "version": None}
        return {"number": int(number), "version": os.environ.get(trains.VERSION_ENV, "").strip() or None}

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self.wall(), UTC)

    # Files

    def journal(self) -> dict[str, Any]:
        return read_json(self.settings.data_dir / JOURNAL_FILE)

    def _save_journal(self, **changes: Any) -> dict[str, Any]:
        with self.lock:
            journal = {**self.journal(), **changes}
            write_atomic(self.settings.data_dir / JOURNAL_FILE, json.dumps(journal, indent=2))
            return journal

    def run(self) -> dict[str, Any]:
        return read_json(self.dir / RUN_FILE)

    def _save_run(self, run: dict[str, Any], **changes: Any) -> None:
        """Only while the run is this manager's: from the switch on the supervisor alone writes it."""
        run.update(changes)
        write_atomic(self.dir / RUN_FILE, json.dumps(run, indent=2))

    def beat(self) -> None:
        """Tells the supervisor the work is moving."""
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / HEARTBEAT_FILE).touch()

    # Whether an update is going on

    def active(self) -> bool:
        return self.run().get("state") in ACTIVE

    def guard(self) -> None:
        """Nothing else changes the installation while it updates; the update's own steps may."""
        if threading.current_thread() is not self._worker and self.active():
            raise InstallerError("UPDATE_RUNNING")

    # The owner's answers

    def _hub(self) -> tuple[HubClient, str] | None:
        secrets = self.installer.store.load_secrets()
        if not secrets.has(comp.HUB_API_KEY):
            return None
        return self.installer.hub_client(), secrets.get(comp.HUB_API_KEY)

    def _ready(self) -> bool:
        """Whether there is a finished installation to update."""
        state = self.installer.load()
        return state.plan is not None and (state.installed or state.stage is iv.Stage.SUMMARY)

    def choices(self) -> dict[str, Any]:
        """The train and the switch, as last read from the hub."""
        found = self.journal().get("settings") or {}
        train = found.get("train")
        return {
            "train": train if train in TRAINS else DEFAULT_TRAIN,
            "automatic": bool(found.get("automatic")),
            "timezone": str(found.get("timezone") or ""),
        }

    def read_choices(self) -> dict[str, Any] | None:
        """The owner's answers, fresh from the hub; None from a hub that has no such settings yet."""
        hub = self._hub()
        if hub is None:
            return None
        found = hub[0].release(hub[1])
        if found is None:
            return None
        settings = {k: found.get(k) for k in ("train", "automatic", "timezone")}
        if settings != self.journal().get("settings"):
            self._save_journal(settings=settings)
        return found

    def zone(self) -> ZoneInfo | None:
        """The owner's time zone, from the hub; None until it is known."""
        try:
            return ZoneInfo(self.choices()["timezone"])
        except (ZoneInfoNotFoundError, ValueError):
            return None

    # Reading the trains

    def check(self) -> dict[str, Any]:
        """Reads every train now. One that cannot be read keeps what was last known of it."""
        known = dict(self.journal().get("trains") or {})
        errors = {}
        for train in TRAINS:
            try:
                found = self.fetch(train, self.settings.releases_url, self.settings.releases_image)
                known[train] = found.record() if found else None
            except InstallerError as exc:
                errors[train] = exc.to_dict()
        chosen = self.choices()["train"]
        at = self._now().isoformat()
        checked = {"trains": known, "tried_at": at, "check_error": errors.get(chosen)}
        if chosen not in errors:
            checked["checked_at"] = at
        self._save_journal(**checked)
        log.info("read the release trains: %s", ", ".join(self._line(t, known.get(t)) for t in TRAINS))
        self._announce()
        return self.view()

    @staticmethod
    def _line(train: str, record: dict[str, Any] | None) -> str:
        return f"{train} {record['version'] if record else 'empty'}"

    def available(self) -> Release | None:
        """The chosen train's release, when it is newer than the one running."""
        record = (self.journal().get("trains") or {}).get(self.choices()["train"])
        if not record:
            return None
        try:
            release = Release.model_validate(record)
        except ValueError:
            return None
        return release if release.number > (self.running()["number"] or 0) else None

    # When

    def _moment(self) -> tuple[clock_time, ZoneInfo]:
        return daily_moment(self.settings.update_check)

    def check_due(self, now: datetime) -> bool:
        journal = self.journal()
        tried, checked = _when(journal.get("tried_at")), _when(journal.get("checked_at"))
        if tried and now - tried < timedelta(seconds=RETRY_SECONDS):
            return False
        if checked is None or checked < last_moment(now, self._moment()):
            return True
        if self.choices()["automatic"] and self.in_window(now):
            return now - checked >= timedelta(seconds=RECHECK_SECONDS)
        return False

    def in_window(self, now: datetime) -> bool:
        """The hours automatic updates are installed in, on the owner's clock."""
        local = now.astimezone(self.zone() or ZoneInfo(DEFAULT_ZONE)).time()
        begin, end = (clock_time.fromisoformat(t) for t in self.settings.update_window)
        return begin <= local < end

    # What stands in the way

    def printing(self) -> list[str]:
        """The names of the printers at work. UPDATE_FARM_UNREADABLE when the farm does not say."""
        from manager import farm_printers

        state = self.installer.load()
        if not farm_printers.available(state.plan):
            return []
        ctx = self.installer._ctx(state)  # noqa: SLF001
        try:
            found = farm_printers.states(ctx.http, ctx.secrets)
        except InstallerError as exc:
            raise InstallerError("UPDATE_FARM_UNREADABLE", f"{exc.code}: {exc.detail}") from None
        return [p["name"] for p in found if p["connected"] and p["state"] in PRINTING]

    def _someone_on_a_desktop(self, driver: Driver) -> bool:
        plan, parking = self.installer.load().plan, self.installer.parking
        return any(parking._connections(driver, name) for name in parking.desktops(plan, driver))  # noqa: SLF001

    def gate(self, automatic: bool) -> None:
        """Raises what the update waits for, or refuses with. Nothing printing, always, so far as the farm can
        say; while nobody is there, also nobody on a desktop, a farm that answers, and backups set up."""
        if not self.settings.self_container:
            raise InstallerError("UPDATE_NOT_HERE")
        try:
            names = self.printing()
        except InstallerError:
            # A farm that does not answer watches no prints, and may be what the update is meant to fix.
            if automatic:
                raise
            names = []
        if names:
            raise InstallerError("UPDATE_PRINTING", ", ".join(names))
        if self.free_bytes() < FREE_BYTES:
            raise InstallerError("UPDATE_NO_SPACE", f"{self.free_bytes() / 1000**3:.0f} GB free")
        if automatic:
            if self.installer.backup_folder() is None:
                raise InstallerError("UPDATE_NEEDS_BACKUP")
            if self._someone_on_a_desktop(self.installer.driver()):
                raise InstallerError("UPDATE_DESKTOP_IN_USE")

    # The beat

    def tick(self) -> None:
        """Reads the owner's answers, does what is due, and tells the hub how it stands."""
        if not self._ready():
            return
        self._settle()
        done = None
        try:
            found = self.read_choices()
        except InstallerError as exc:
            log.debug("the hub's update settings were not read: %s", exc.code)
            found = None
        request = (found or {}).get("request") or {}
        if request.get("id") and request["id"] != self.journal().get("request"):
            done = str(request["id"])
            self._save_journal(request=done, refused=None)
            self._asked(str(request.get("kind") or ""))
        elif request.get("id"):
            done = str(request["id"])
        if not self.active():
            now = self._now()
            if self.check_due(now):
                self.check()
            if found is not None:
                self._automatic(now)
        self._report(done)

    def _asked(self, kind: str) -> None:
        try:
            if kind == "check":
                self.check()
            elif kind == "install":
                self.start(automatic=False)
        except InstallerError as exc:
            self._save_journal(refused={"at": self._now().isoformat(), "error": exc.to_dict()})

    def _automatic(self, now: datetime) -> None:
        """Starts tonight's update, or records what it waits for."""
        waiting: dict[str, Any] | None = None
        release = self.available()
        if release and self.choices()["automatic"]:
            journal = self.journal()
            if self.running()["number"] is None:
                waiting = InstallerError("UPDATE_NOT_HERE", "this installer was built by hand").to_dict()
            elif release.number in (journal.get("failed") or []):
                waiting = InstallerError("UPDATE_FAILED_BEFORE", release.version).to_dict()
            elif (tried := self._tried_today(now)) is not None:
                waiting = tried
            elif self.in_window(now):
                try:
                    self.start(automatic=True)
                    return
                except InstallerError as exc:
                    waiting = exc.to_dict()
        if waiting != self.journal().get("waiting"):
            self._save_journal(waiting=waiting)

    def _tried_today(self, now: datetime) -> dict[str, Any] | None:
        """Why this morning's automatic update stopped, when it was more than a print or a person in the way:
        it is tried again the next morning, not every few seconds."""
        last = self.journal().get("last") or {}
        error, at = last.get("error") or {}, _when(last.get("at"))
        passing = error.get("code") in (None, "UPDATE_PRINTING", "UPDATE_DESKTOP_IN_USE")
        if not last.get("automatic") or last.get("result") != "stopped" or passing or at is None:
            return None
        zone = self.zone() or ZoneInfo(DEFAULT_ZONE)
        return error if at.astimezone(zone).date() == now.astimezone(zone).date() else None

    def start_ticker(self, interval: float = TICK_SECONDS) -> threading.Thread:
        def loop() -> None:
            while not self._stop.wait(interval):
                try:
                    self.tick()
                except InstallerError as exc:
                    log.warning("the updates were not looked at: %s", exc.code)
                except Exception:  # noqa: BLE001 - the beat must outlive any one failure
                    log.exception("looking at the updates failed")

        thread = threading.Thread(target=loop, name="updates", daemon=True)
        thread.start()
        return thread

    def stop_ticker(self) -> None:
        self._stop.set()

    # Telling the hub

    def _report(self, done: str | None = None) -> None:
        view = self.view()
        text = json.dumps(view, sort_keys=True)
        said, at = self._reported
        if text == said and done is None and self.wall() - at < REPORT_SECONDS:
            return
        hub = self._hub()
        if hub is None:
            return
        try:
            if hub[0].report_release(hub[1], view, done):
                self._reported = (text, self.wall())
        except InstallerError as exc:
            log.debug("the hub was not told about updates: %s", exc.code)

    def _notice(self, version: str, title: str, message: str, ready: bool) -> bool:
        hub = self._hub()
        if hub is None:
            return False
        try:
            hub[0].update_notice(hub[1], PART, version, title, message, ready)
        except InstallerError as exc:
            log.warning("could not tell the hub about version %s: %s", version, exc.code)
            return False
        return True

    def _announce(self) -> None:
        """One alert in the hub about a release that waits for the owner; none while updates are automatic."""
        release = self.available()
        if release is None or self.choices()["automatic"]:
            return
        if self.journal().get("announced") == release.version:
            return
        title = f"OpenPrintHQ {release.version} is ready"
        text = "Install it from Settings, Updates, when nothing is printing. Your hub is backed up first."
        if self._notice(release.version, title, text, ready=True):
            self._save_journal(announced=release.version)

    # Starting an update

    def start(self, automatic: bool, background: bool = True) -> dict[str, Any]:
        """Starts the update to the chosen train's release, or says why it cannot be started now."""
        with self.lock:
            self.installer.guard_idle()
            if not self._ready():
                raise InstallerError("INTERVIEW_WRONG_STAGE", "update once the install has finished")
            release = self.available()
            if release is None:
                raise InstallerError("UPDATE_NONE")
            self.gate(automatic)
            run = {
                "id": f"{release.number}-{int(self.wall())}",
                "state": "preparing",
                "step": "check",
                "automatic": automatic,
                "train": self.choices()["train"],
                "started": self._now().isoformat(),
                "since": self.wall(),
                "from": self.running(),
                "to": release.record(),
            }
            self.dir.mkdir(parents=True, exist_ok=True)
            self._save_run(run)
            self._save_journal(waiting=None, refused=None)
            log.info("updating to %s (%s)", release.version, "automatic" if automatic else "asked for")
            return self._work(lambda: self._prepare(run, release), background)

    def _work(self, work: Callable[[], None], background: bool) -> dict[str, Any]:
        if background:
            self._worker = threading.Thread(target=work, name="update", daemon=True)
            self._worker.start()
        else:
            self._worker = threading.current_thread()
            try:
                work()
            finally:
                self._worker = None
        return self.view()

    def wait(self, timeout: float | None = None) -> None:
        if self._worker is not None:
            self._worker.join(timeout)

    # Steps 1 to 4, the old manager's

    def _prepare(self, run: dict[str, Any], release: Release) -> None:
        def step(name: str) -> None:
            self._still_wanted(run)
            self._save_run(run, step=name)

        try:
            step("backup")
            self._full_backup(run)
            step("download")
            driver = self.installer.driver()
            driver.pull(release.installer)
            info = driver.image_info(release.installer)
            if info is None or info.env.get(trains.NUMBER_ENV) != str(release.number):
                raise InstallerError(
                    "UPDATE_CHANNEL_BAD", f"{release.version}: the installer is another build"
                )
            step("switch")
            self.gate(run["automatic"])
            self._snapshot(run, release)
            self._still_wanted(run)
            self._launch(run)
        except _Stopped:
            log.info("the update to %s was stopped before anything changed", release.version)
            self._save_run(run, state="stopped", error=None)
        except InstallerError as exc:
            log.warning("the update to %s stopped before anything changed: %s", release.version, exc.code)
            self._save_run(run, state="stopped", error=exc.to_dict())
        except Exception as exc:  # noqa: BLE001 - reported with a catalogue code, never raw
            log.exception("preparing the update failed")
            error = InstallerError("INTERNAL_ERROR", type(exc).__name__).to_dict()
            self._save_run(run, state="stopped", error=error)

    def _still_wanted(self, run: dict[str, Any]) -> None:
        """An automatic update goes on only while the owner still wants it: turning the switch off stops it at
        the next step, and so does choosing another train."""
        if not run["automatic"]:
            return
        found = self.read_choices()
        if found is None or not found.get("automatic") or found.get("train") != run["train"]:
            raise _Stopped

    def _full_backup(self, run: dict[str, Any]) -> None:
        if self.installer.backup_folder() is None:
            return  # only by the owner's own press: the copy of the databases is taken all the same
        last = self.installer.store.load_backup().get("last_success") or {}
        at = _when(last.get("finished"))
        if last.get("tier") == "full" and at and self._now() - at < timedelta(seconds=FRESH_BACKUP_SECONDS):
            run["backup"] = last.get("name")
            return
        # The model files only when that is a matter of what changed: a first copy can take hours, and an
        # update does not touch them.
        copied = (self.installer.store.load_backup().get("models") or {}).get("last_success")
        self.installer.start_backup("full", models=None if copied else False, background=False)
        last = self.installer.store.load_backup().get("last") or {}
        if last.get("state") != "done":
            error = last.get("error") or {}
            raise InstallerError(error.get("code") or "BACKUP_FAILED", error.get("detail") or "")
        run["backup"] = last.get("name")

    def _snapshot(self, run: dict[str, Any], release: Release) -> None:
        """What going back needs: a copy of every database and what it looks like, of the parts' own data the
        release may change, and of this manager's files."""
        installer, driver = self.installer, self.installer.driver()
        plan, secrets = installer.load().plan, installer.store.load_secrets()
        connect = installer.apply_env().pg
        for old in ("snapshot", ASIDE_DIR, STATE_DIR):
            shutil.rmtree(self.dir / old, ignore_errors=True)
        for name in (VERDICT_FILE, HEARTBEAT_FILE):
            (self.dir / name).unlink(missing_ok=True)
        folder = self.dir / "snapshot"
        folder.mkdir(parents=True, mode=0o700)
        shapes: dict[str, str] = {}
        members: list[dict[str, Any]] = []
        here = trains.parts()
        # Copied unless the release says the part stays as it is: a train file need not name every part.
        volumes = {VOLUME_PARTS[p] for p in VOLUME_PARTS if release.parts.get(p) != here.get(p)}
        wanted = [i for i in backups.items(plan, "full") if i.kind == "postgres"]
        wanted += [i for i in backups.items(plan, "full") if (i.component, i.volume) in volumes]
        for item in wanted:
            target = folder / item.name.replace("/", "_")

            def add(source: Any, target: Any = target) -> None:
                with target.open("wb") as out:
                    shutil.copyfileobj(source, out, 1 << 20)

            if item.kind == "postgres":
                with _connected(plan, secrets, item.component, connect) as conn:
                    drop_set_aside(conn)
                    shapes[item.component] = fingerprint(conn)
                backups._dump(driver, plan, secrets, item, folder, add)  # noqa: SLF001
            else:
                backups._volume(driver, plan, secrets, item, folder, add)  # noqa: SLF001
            members.append(
                {"name": item.name, "kind": item.kind, "component": item.component, "volume": item.volume}
            )
        run["databases"] = shapes
        run["members"] = members
        run["unwell"] = sorted(self._unwell(plan, driver, secrets))
        run["printers"] = self._printer_count()
        saved = self.dir / STATE_DIR
        saved.mkdir(mode=0o700)
        for path in self.settings.data_dir.glob("*.json"):
            if path.name != JOURNAL_FILE:
                shutil.copy2(path, saved / path.name)

    def follow(self, number: int, version: str, installer: str) -> None:
        """A standby server's switch to the installer its main server runs (manager.standby): nothing of a hub
        is installed here, so only the manager changes, watched and undone by the supervisor as ever."""
        with self.lock:
            self.installer.guard_idle()
            run = {
                "id": f"standby-{number}",
                "state": "preparing",
                "step": "switch",
                "automatic": False,
                "train": "",
                "standby": True,
                "started": self._now().isoformat(),
                "since": self.wall(),
                "from": self.running(),
                "to": {"number": number, "version": version, "installer": installer},
            }
            shutil.rmtree(self.dir, ignore_errors=True)
            saved = self.dir / STATE_DIR
            saved.mkdir(parents=True, mode=0o700)
            for path in self.settings.data_dir.glob("*.json"):
                shutil.copy2(path, saved / path.name)
            self._save_run(run)
            self._launch(run)

    def _launch(self, run: dict[str, Any]) -> None:
        """Hands over to the supervisor, which runs from the image this manager runs."""
        driver = self.installer.driver()
        me = driver.inspect(self.settings.self_container)
        if me is None:
            raise InstallerError("UPDATE_NOT_HERE")
        info = driver.image_info(me.image)
        name = updater_name(me.name)
        if driver.inspect(name) is not None:
            driver.remove(name)
        driver.clone(
            me.name,
            name,
            info.id if info else me.image,
            command=_supervisor_command(),
            labels=((UPDATER_LABEL, run["id"]),),
            helper=True,
        )
        manager = {"name": me.name, "id": me.id, "restart": me.restart or "unless-stopped"}
        self._save_run(run, state="switching", since=self.wall(), manager=manager)
        driver.start(name)

    # Steps 5 and 6, the new manager's, and going back, the old one's

    def on_start(self) -> bool:
        """Called when a manager starts: an update it is part of carries on. True when it takes the
        installation over, so nothing else at start should."""
        run = self.run()
        state = run.get("state")
        if state == "preparing":
            error = InstallerError("UPDATE_INTERRUPTED").to_dict()
            self._save_run(run, state="stopped", error=error)
            return False
        if state not in SUPERVISED:
            return False
        me = self.installer.driver().inspect(self.settings.self_container or "")
        old = me is not None and me.id == run["manager"]["id"]
        if state == "restoring":
            if old:
                self._work(lambda: self._verdict(run, "restore", self._go_back), True)
        elif not old:
            self._work(lambda: self._verdict(run, "install", self._install), True)
        else:
            # Cut off between writing the plan for the switch and the supervisor's start.
            self.installer.driver().start(updater_name(me.name))
        return True

    def _verdict(self, run: dict[str, Any], stage: str, work: Callable[[dict[str, Any]], None]) -> None:
        said: dict[str, Any] = {"run": run["id"], "stage": stage, "ok": True}
        try:
            self.beat()
            work(run)
        except InstallerError as exc:
            said.update(ok=False, error=exc.to_dict())
        except Exception as exc:  # noqa: BLE001 - reported with a catalogue code, never raw
            log.exception("the update's %s failed", stage)
            said.update(ok=False, error=InstallerError("INTERNAL_ERROR", type(exc).__name__).to_dict())
        said["untouched"] = bool(run.get("untouched"))
        log.info("update %s: %s %s", run["id"], stage, "done" if said["ok"] else said["error"]["code"])
        write_atomic(self.dir / VERDICT_FILE, json.dumps(said, indent=2))

    def _progress(self, step: str) -> None:
        write_atomic(self.dir / "step.json", json.dumps({"run": self.run().get("id"), "step": step}))
        self.beat()

    def _install(self, run: dict[str, Any]) -> None:
        self._progress("install")
        number = self.running()["number"]
        if number != run["to"]["number"]:
            run["untouched"] = True
            raise InstallerError("UPDATE_CHANNEL_BAD", f"this is release {number}")
        if run.get("standby"):
            return
        journal = self.installer.store.load_apply() or {}
        if self.installer.load().stage is iv.Stage.SUMMARY:
            # Nothing is replaced yet, so a print begun since the last look still stops it.
            names = self._printing_or_none()
            if names:
                run["untouched"] = True
                raise InstallerError("UPDATE_PRINTING", ", ".join(names))
            self.installer.apply_update(background=False)
        elif journal.get("state") != "done":
            self.installer.start_apply(background=False)  # this manager was restarted halfway: it carries on
        self._applied()
        self._progress("verify")
        self.verify(run)

    def _printing_or_none(self) -> list[str]:
        try:
            return self.printing()
        except InstallerError:
            return []

    def _applied(self) -> None:
        journal = self.installer.store.load_apply() or {}
        if journal.get("state") != "done":
            error = journal.get("error") or {}
            raise InstallerError(error.get("code") or "APPLY_INTERNAL_ERROR", error.get("detail") or "")

    def _go_back(self, run: dict[str, Any]) -> None:
        if run.get("standby"):
            return  # only the manager was replaced
        if run.get("untouched"):
            self.verify(run)
            return
        folder = self.dir / "snapshot"
        data = {m["name"]: folder / m["name"].replace("/", "_") for m in run["members"]}
        opened = backups.Opened({}, None, SecretStore(), {}, data, run["members"], folder)  # type: ignore[arg-type]
        rewind = Rewind(opened, folder / "loaded.json", run["databases"], self.dir / ASIDE_DIR)
        for attempt in (1, 2):
            self.beat()
            state = self.installer.load()
            if state.stage is not iv.Stage.SUMMARY:
                state.stage = (
                    iv.Stage.SUMMARY
                )  # an attempt cut off or failed: started again from its beginning
                self.installer.save(state)
            try:
                self.installer.apply_update(background=False, restorer=rewind)
                self._applied()
                break
            except InstallerError as exc:
                log.warning("going back, attempt %d: %s %s", attempt, exc.code, exc.detail)
                if attempt == 2:
                    raise
        self.verify(run)

    # Checking an installation after an update

    def _unwell(self, plan: Plan, driver: Driver, secrets: SecretStore) -> dict[str, str]:
        """The parts that should be running and are not, or that Docker reports unhealthy, with why."""
        found = {}
        for spec in desired_stack(plan, comp.CATALOGUE, secrets).containers:
            if spec.restart == "no":
                continue
            state = driver.inspect(spec.name)
            if state is None or not state.running:
                found[spec.name] = "not running"
            elif state.health not in ("", "healthy"):
                found[spec.name] = state.health
        return found

    def _printer_count(self) -> int | None:
        from manager import farm_printers

        state = self.installer.load()
        if not farm_printers.available(state.plan):
            return None
        ctx = self.installer._ctx(state)  # noqa: SLF001
        try:
            return len(farm_printers.listed(ctx.http, ctx.secrets))
        except InstallerError:
            return None

    def verify(self, run: dict[str, Any]) -> None:
        """Every part this release pins runs, and keeps running; the hub answers with its migrations done;
        the farm still has the printers it had. A part that was not well before the update is not held against
        it."""
        started = self.wall()
        good = 0
        problem = ""
        while good < VERIFY_LOOKS:
            self.beat()
            problem = self._problem(run)
            good = 0 if problem else good + 1
            if problem and self.wall() - started >= VERIFY_SECONDS:
                raise InstallerError("UPDATE_CHECK_FAILED", problem)
            if good < VERIFY_LOOKS:
                self.sleep(VERIFY_POLL_SECONDS)

    def _problem(self, run: dict[str, Any]) -> str:
        installer = self.installer
        plan, driver = installer.load().plan, installer.driver()
        try:
            unwell = self._unwell(plan, driver, installer.store.load_secrets())
            for name in sorted(set(unwell) - set(run.get("unwell") or [])):
                return f"{name.removeprefix(prefix(plan) + '-')}: {unwell[name]}"
            pending = installer.update_view(installer.load())
            if pending is None or pending["ready"]:
                return "a part does not run what this release pins"
            installer.hub_client().health()
        except InstallerError as exc:
            return f"{exc.code} {exc.detail}".strip()
        before, now = run.get("printers"), self._printer_count()
        if before and now is None:
            return "the farm does not answer"
        if before and now is not None and now < before:
            return f"the farm has {now} of its {before} printers"
        return ""

    # When it is over

    def _settle(self) -> None:
        """Keeps the supervisor going, and records an update once it has ended."""
        run = self.run()
        if run.get("standby"):
            return  # from before this server had a hub
        state = run.get("state")
        if state in SUPERVISED:
            driver = self.installer.driver()
            name = updater_name(run["manager"]["name"])
            found = driver.inspect(name)
            if found is not None and not found.running:
                driver.start(name)
            return
        if not state or state == "preparing" or run.get("id") == (self.journal().get("last") or {}).get("id"):
            return
        journal = self.journal()
        version = run["to"]["version"]
        entry = {
            "id": run["id"],
            "result": state,
            "from": run["from"].get("version"),
            "to": version,
            "train": run["train"],
            "automatic": run["automatic"],
            "started": run["started"],
            "at": self._now().isoformat(),
            "error": run.get("error"),
        }
        failed = [n for n in journal.get("failed") or [] if n != run["to"]["number"]]
        if state in ("rolled_back", "broken"):
            failed.append(run["to"]["number"])
        history = [entry, *(journal.get("history") or [])][:HISTORY]
        self._save_journal(last=entry, history=history, failed=failed[-HISTORY:])
        log.info("the update to %s ended: %s", version, state)
        if state == "installed":
            self._notice(
                version, f"OpenPrintHQ {version} is installed", "Your hub is up to date.", ready=False
            )
            self._forget_old_images(journal)
        elif state == "rolled_back":
            title = f"The update to OpenPrintHQ {version} did not work"
            self._notice(version, title, "Your hub was put back on the version it ran before.", ready=True)
        elif state == "broken":
            title = f"The update to OpenPrintHQ {version} needs you"
            text = (
                "Going back to the version before did not finish. Your backup from before the update is safe."
            )
            self._notice(version, title, text, ready=True)

    def _forget_old_images(self, journal: dict[str, Any]) -> None:
        """Removes the images of the release before the one just replaced, so updates do not fill the disk:
        this release's and the last one's stay. Docker keeps any that a container still uses."""
        plan = self.installer.load().plan
        stack = desired_stack(plan, comp.CATALOGUE, self.installer.store.load_secrets())
        mine = sorted({c.image for c in stack.containers} | {str(self.run()["to"]["installer"])})
        images = [mine, *(journal.get("images") or [])]
        stay = {image for release in images[:2] for image in release}
        for image in sorted({i for release in images[2:] for i in release} - stay):
            try:
                self.installer.driver().remove_image(image)
            except InstallerError as exc:
                log.info("kept the image %s: %s", image, exc.code)
        self._save_journal(images=images[:2])

    # What the screens show

    def view(self) -> dict[str, Any]:
        journal, run, choices = self.journal(), self.run(), self.choices()
        known = journal.get("trains") or {}
        release = self.available()
        now = self._now()
        return {
            "running": self.running(),
            "train": choices["train"],
            "automatic": choices["automatic"],
            "trains": {t: self._train_view(known.get(t)) for t in TRAINS} if known else {},
            "available": self._train_view(release.record()) if release else None,
            "failed_before": bool(release and release.number in (journal.get("failed") or [])),
            "checked_at": journal.get("checked_at"),
            "check_error": _said(journal.get("check_error")),
            "next_check": next_moment(now, self._moment()).astimezone(UTC).isoformat(),
            "window": list(self.settings.update_window),
            "waiting": _said(journal.get("waiting")),
            "refused": _said((journal.get("refused") or {}).get("error")),
            "backups": self._backups_view(),
            "update": self._run_view(run) if run.get("state") in ACTIVE else None,
            "last": self._entry_view(journal.get("last")),
            "history": [self._entry_view(e) for e in (journal.get("history") or [])[:5]],
        }

    def _backups_view(self) -> dict[str, Any]:
        last = self.installer.store.load_backup().get("last_success") or {}
        return {"set_up": self.installer.backup_folder() is not None, "last": last.get("finished")}

    @staticmethod
    def _train_view(record: dict[str, Any] | None) -> dict[str, Any] | None:
        if not record:
            return None
        return {k: record.get(k) for k in ("number", "version", "published_at", "changes")}

    @staticmethod
    def _entry_view(entry: dict[str, Any] | None) -> dict[str, Any] | None:
        if not entry:
            return None
        kept = {k: entry.get(k) for k in ("result", "from", "to", "train", "automatic", "started", "at")}
        return {**kept, "error": _said(entry.get("error"))}

    def _run_view(self, run: dict[str, Any]) -> dict[str, Any]:
        """The six steps, the one it is on, and how far that is."""
        now, state = run.get("step"), run["state"]
        if state == "installing":
            said = read_json(self.dir / "step.json")
            now = said.get("step") if said.get("run") == run["id"] else "switch"
        order = [name for name, _ in STEPS]
        at = order.index(now) if now in order else 0
        detail, fraction = "", None
        if now == "install" or state == "restoring":
            detail, fraction = self._apply_progress()
        return {
            "state": state,
            "version": run["to"]["version"],
            "from": run["from"].get("version"),
            "automatic": run["automatic"],
            "started": run["started"],
            "steps": [
                {
                    "id": name,
                    "title": title,
                    "status": "done" if n < at else "running" if n == at else "pending",
                }
                for n, (name, title) in enumerate(STEPS)
            ],
            "detail": detail,
            "fraction": fraction,
            "error": _said(run.get("error")),
        }

    def _apply_progress(self) -> tuple[str, float | None]:
        try:
            phases = (self.installer.store.load_apply() or {}).get("phases") or []
        except InstallerError:
            return "", None
        done = sum(1 for p in phases if p.get("status") == "done")
        current = next((p for p in phases if p.get("status") == "running"), None)
        return (current["title"] if current else "", round(done / len(phases), 2) if phases else None)

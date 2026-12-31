"""A standby server: a second machine that keeps a current copy of the hub and takes over with one press
(V2-STBY-01 to V2-STBY-08). Optional: an installation without one never runs anything in here.

It builds on the backups (manager.backups). Both servers know one place, the backup folder, bucket or SFTP
server, and nothing else of each other:

- the main server puts its nightly full backup there as always and, once told to keep a standby ready, a copy
  of its databases every hour;
- the standby, another machine with this installer and no hub of its own, fetches each new one, checks it,
  puts the model files' newest copy in place, and downloads the programs the hub runs;
- each leaves a signed note there: the standby's says what it holds, and whoever runs the hub after a take
  over says so in the other.

Two hubs running at once could both send jobs to the same printers, so the standby never takes over by
itself, and refuses to while the main server answers. A main server that comes back later reads the note,
stops its hub and keeps it stopped until a person says otherwise.

A note is signed with the backup key, which only a machine that was given the passphrase has, so whoever
else can write to the backup place cannot stop a hub. Notes carry a turn, one higher at every take over, and
the higher turn runs the hub: no clock is compared with another machine's.
"""

import base64
import hashlib
import hmac
import json
import logging
import re
import shlex
import shutil
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path
from secrets import token_hex
from typing import Any

import httpx

from manager import archive, backups, library, remote, trains
from manager import components as comp
from manager import interview as iv
from manager.apply.engine import desired_stack
from manager.driver.base import DEFAULT_RESTART, INSTALL_LABEL, Mount
from manager.errors import InstallerError, lookup
from manager.state import write_atomic
from manager.update_supervisor import SUPERVISED

log = logging.getLogger("manager.standby")

FILE = "standby.json"
MAIN, STANDBY, STOPPED = "main", "standby", "stopped"
ACTIVE_NOTE, STANDBY_NOTE = "active", "standby"
TICK_SECONDS = 60
CHECK_SECONDS = 300  # between looks at the backup place
COPY_SECONDS = 3600  # between copies of the main server's databases
HOURLY = backups.HOURLY
_NOTE = re.compile(r"^[A-Za-z0-9+/=]+$")
_INSTALLER = re.compile(rf"^{re.escape(trains.INSTALLER_IMAGE)}(:[A-Za-z0-9._-]+)?(@sha256:[0-9a-f]{{64}})?$")


# Notes at the backup place


def _signature(key: bytes, kind: str, body: str) -> str:
    return hmac.new(key, f"openprinthq {kind} note\0{body}".encode(), hashlib.sha256).hexdigest()


def seal(key: bytes, kind: str, note: dict[str, Any]) -> str:
    body = json.dumps(note, sort_keys=True)
    text = json.dumps({"note": body, "signed": _signature(key, kind, body)})
    return base64.b64encode(text.encode()).decode("ascii")


def unseal(key: bytes, kind: str, text: str) -> dict[str, Any] | None:
    """The note, or None when there is none or its signature is not ours."""
    try:
        outer = json.loads(base64.b64decode(text.strip(), validate=True))
        body, signed = str(outer["note"]), str(outer["signed"])
        if not hmac.compare_digest(signed, _signature(key, kind, body)):
            return None
        note = json.loads(body)
    except (ValueError, KeyError, TypeError):
        return None
    return note if isinstance(note, dict) else None


def note_name(install_id: str, kind: str) -> str:
    return f"artisanhub-{install_id}.{kind}"


def read_notes(driver: Any, install_id: str, folder: str, secrets: Any) -> dict[str, str]:
    """Both notes' texts as they are at the backup place, by kind; an absent one is left out."""
    folder = backups.check_folder_path(folder)
    kinds = (ACTIVE_NOTE, STANDBY_NOTE)
    if remote.is_remote(folder):
        target = remote.parse(folder)
        at = {k: remote.quote(remote.path(target, filename=note_name(install_id, k))) for k in kinds}
        lines = [f'echo "{kind} $(rclone cat {at[kind]} 2>/dev/null)"' for kind in kinds]
        # The listing first: a place that cannot be reached must not read as one with no notes.
        reach = f"rclone lsjson --files-only {remote.quote(remote.path(target))} >/dev/null"
        script = f'{reach}; s=$?; [ "$s" = 0 ] || [ "$s" = 3 ] || exit "$s"; ' + "; ".join(lines)
        with backups._rclone(  # noqa: SLF001
            driver, install_id, "backup-notes", target, secrets, script
        ) as name:
            backups._run(driver, name, "BACKUP_FOLDER_UNREADABLE", timeout=120)  # noqa: SLF001
            out = driver.logs(name, tail=1000)
    else:
        at = backups.FOLDER_TARGET
        script = "; ".join(
            f'echo "{kind} $(cat {at}/{note_name(install_id, kind)} 2>/dev/null)"' for kind in kinds
        )
        with backups.helper(
            driver,
            install_id,
            "backup-notes",
            command=("sh", "-c", script),
            mounts=(Mount(folder, at, read_only=True, bind=True),),
        ) as name:
            backups._run(driver, name, "BACKUP_FOLDER_UNREADABLE", timeout=60)  # noqa: SLF001
            out = driver.logs(name, tail=1000)
    found = {}
    for line in out.splitlines():
        kind, _, text = line.strip().partition(" ")
        if kind in kinds and _NOTE.match(text.strip()):
            found[kind] = text.strip()
    return found


def write_note(driver: Any, install_id: str, folder: str, secrets: Any, kind: str, text: str) -> None:
    folder = backups.check_folder_path(folder)
    name = note_name(install_id, kind)
    if remote.is_remote(folder):
        target = remote.parse(folder)
        dest = remote.quote(remote.path(target, filename=name))
        script = f"printf %s {shlex.quote(text)} > /tmp/note && rclone copyto /tmp/note {dest}"
        context = backups._rclone(driver, install_id, "backup-note", target, secrets, script)  # noqa: SLF001
    else:
        at = backups.FOLDER_TARGET
        script = f"printf %s {shlex.quote(text)} > {at}/.{name}.new && mv {at}/.{name}.new {at}/{name}"
        context = backups.helper(
            driver,
            install_id,
            "backup-note",
            command=("sh", "-c", script),
            mounts=(Mount(folder, at, bind=True),),
        )
    with context as container:
        backups._run(driver, container, "BACKUP_FOLDER_NOT_WRITABLE", timeout=120)  # noqa: SLF001


def answers(hostname: str) -> bool:
    """Whether something still serves the hub under its name. Any answer below 500 counts: a sign-in page
    does. The certificate is not checked, since a hub used at home has one of its own authority, and nothing
    is sent or read."""
    try:
        with httpx.Client(timeout=8, verify=False, follow_redirects=False) as client:  # noqa: S501
            return client.get(f"https://{hostname}/api/health").status_code < 500
    except httpx.HTTPError:
        return False


def newest(names: list[str]) -> tuple[str | None, str | None]:
    """The newest full backup, and the newest copy of the databases made after it."""
    dated = sorted((m.group("when"), n) for n in names if (m := backups.NAME.match(n)))
    full = [(w, n) for w, n in dated if f"-{w}-full-" in n]
    if not full:
        return None, None
    since, name = full[-1]
    later = [n for w, n in dated if w > since and f"-{w}-full-" not in n]
    return name, later[-1] if later else None


def hourly(names: list[str]) -> str | None:
    """The newest copy made for a standby server."""
    dated = sorted((m.group("when"), n) for n in names if (m := backups.NAME.match(n)) if m["tier"] == HOURLY)
    return dated[-1][1] if dated else None


class Standby:
    """One per manager. ``tick`` runs every minute; what takes long runs on its thread, never a request's."""

    def __init__(self, installer: Any, wall: Callable[[], float] = time.time) -> None:
        self.installer = installer
        self.settings = installer.settings
        self.dir = self.settings.data_dir / "standby"
        self.wall = wall
        self.answers: Callable[[str], bool] = answers
        self.free_bytes: Callable[[], int] = lambda: shutil.disk_usage(self.settings.data_dir).free
        self.lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()

    # Its file

    def load(self) -> dict[str, Any]:
        return self.installer.store._read_json(FILE) or {}  # noqa: SLF001

    def _save(self, **changes: Any) -> dict[str, Any]:
        with self.lock:
            record = {**self.load(), **changes}
            write_atomic(self.settings.data_dir / FILE, json.dumps(record, indent=2, sort_keys=True), 0o600)
            return record

    def _forget(self) -> None:
        with self.lock:
            (self.settings.data_dir / FILE).unlink(missing_ok=True)
            shutil.rmtree(self.dir, ignore_errors=True)

    def role(self) -> str | None:
        return self.load().get("role")

    def stopped(self) -> bool:
        """Whether another server runs this hub now, so nothing of it may run here."""
        return self.role() == STOPPED

    def guard(self) -> None:
        if self.stopped():
            raise InstallerError("STANDBY_ELSEWHERE")

    def _server(self) -> str:
        """This machine's own id in the notes: made once, and nothing about the machine."""
        found = self.load().get("server")
        if not found:
            found = token_hex(8)
            self._save(server=found)
        return found

    def _name(self) -> str:
        """What a person calls this machine: its own name, not this container's."""
        try:
            found = self.installer.driver().host_info().name
        except InstallerError:
            found = ""
        return found or self.settings.host_address or socket.gethostname()

    def _now(self) -> str:
        return iv.now().isoformat()

    # The main server

    def watch(self, on: bool) -> dict[str, Any]:
        """Keep a standby ready, or stop: the hourly copies, and the look for another server's note."""
        with self.lock:
            self.guard()
            record = self.load()
            if record.get("role") == STANDBY:
                raise InstallerError("STANDBY_WRONG_ROLE", "this server is a standby itself")
            if on and self.installer.backup_folder() is None:
                raise InstallerError("BACKUP_NOT_SET_UP")
            self._server()
            # After a take over the look for the other server's note goes on, whatever is chosen here.
            # Turned on again within the hour, the first copy is still made at once.
            copied = record.get("copied_at") if record.get("watch") else None
            self._save(role=MAIN, watch=on, copied_at=copied, seen=record.get("seen") if on else None)
            self._wake.set()
        return self.view()

    def copy_due(self) -> bool:
        record = self.load()
        if record.get("role") != MAIN or not record.get("watch"):
            return False
        return self.wall() - float(record.get("copied_at") or 0) >= COPY_SECONDS

    def _copy(self) -> None:
        # Written down before the try, so one that fails is tried again in an hour, not every minute.
        before = self.load().get("copied_at")
        self._save(copied_at=self.wall())
        try:
            self.installer.start_backup("databases", background=False, hourly=True)
        except InstallerError as exc:
            log.info("the databases were not copied for the standby server: %s", exc.code)
            if exc.code in ("APPLY_RUNNING", "BACKUP_RUNNING", "UPDATE_RUNNING", "BACKUP_NOT_SET_UP"):
                self._save(copied_at=before)

    def look(self) -> None:
        """Reads the notes: another server that has taken over stops the hub here."""
        installer = self.installer
        state, secrets = installer.load(), installer.store.load_secrets()
        folder, key = installer.backup_folder(state), self._key(secrets)
        if folder is None or key is None:
            return
        record = self.load()
        try:
            if record.get("unsaid"):
                self._claim(state.install_id, folder, secrets, key, int(record.get("turn") or 0))
                self._save(unsaid=False)
            texts = read_notes(installer.driver(), state.install_id, folder, secrets)
        except InstallerError as exc:
            self._save(error=exc.to_dict())
            return
        active = unseal(key, ACTIVE_NOTE, texts.get(ACTIVE_NOTE, "")) or {}
        turn = int(active.get("turn") or 0)
        if active.get("server") not in (None, self._server()) and turn > int(record.get("turn") or 0):
            self._stop_hub(active)
            return
        self._save(seen=unseal(key, STANDBY_NOTE, texts.get(STANDBY_NOTE, "")), error=None)

    def _claim(self, install_id: str, folder: str, secrets: Any, key: bytes, turn: int) -> None:
        note = {"server": self._server(), "name": self._name(), "turn": turn, "at": self._now()}
        write_note(
            self.installer.driver(), install_id, folder, secrets, ACTIVE_NOTE, seal(key, ACTIVE_NOTE, note)
        )

    def _stop_hub(self, active: dict[str, Any]) -> None:
        log.warning("another server runs this hub now: stopping it here")
        self._save(
            role=STOPPED,
            taken={"at": active.get("at"), "turn": int(active.get("turn") or 0)},
            were_running=self.load().get("were_running") or None,
        )
        self.keep_stopped()

    def keep_stopped(self) -> None:
        """Stops what runs of the hub, and keeps Docker from starting it again with the machine."""
        driver = self.installer.driver()
        install_id = self.installer.load().install_id
        running = [c for c in driver.list_containers({INSTALL_LABEL: install_id}) if c.running]
        known = dict(self.load().get("were_running") or {})
        known.update({c.name: c.restart or DEFAULT_RESTART for c in running if c.name not in known})
        if running:
            self._save(were_running=known)
        for container in running:
            try:
                driver.set_restart(container.name, "no")
                driver.stop(container.name)
            except InstallerError as exc:
                log.warning("could not stop %s: %s", container.name, exc.code)

    def run_here(self, other_is_off: bool) -> dict[str, Any]:
        """A person's word that the hub should run on this machine again after a take over."""
        with self.lock:
            record = self.load()
            if record.get("role") != STOPPED:
                raise InstallerError("STANDBY_WRONG_ROLE", "the hub already runs here")
            if not other_is_off:
                raise InstallerError("STANDBY_CONFIRM_OFF")
            installer = self.installer
            state, secrets = installer.load(), installer.store.load_secrets()
            folder, key = installer.backup_folder(state), self._key(secrets)
            if folder is None or key is None:
                raise InstallerError("BACKUP_NOT_SET_UP")
            self._refuse_while_answering(state.plan)
            turn = int((record.get("taken") or {}).get("turn") or 0) + 1
            # The note first: without it the other server would not know to stop.
            self._claim(state.install_id, folder, secrets, key, turn)
            driver = installer.driver()
            here = {c.name for c in driver.list_containers({INSTALL_LABEL: state.install_id})}
            for name, restart in (record.get("were_running") or {}).items():
                if name in here:
                    driver.set_restart(name, restart)
                    driver.start(name)
            self._save(role=MAIN, turn=turn, taken=None, were_running=None, watch=True, copied_at=None)
        return self.view()

    # The standby

    def follow(
        self, folder: str, passphrase: str, credentials: dict[str, str] | None = None, confirm: bool = False
    ) -> dict[str, Any]:
        """Makes this machine the standby of the hub whose backups are at ``folder``. On a machine whose own
        hub was taken over, that hub's data is removed first, after a yes."""
        installer = self.installer
        with self.lock, installer.lock:
            was_stopped = self.stopped()
            if not was_stopped:
                installer.guard_idle()
            state = installer.load()
            if state.plan is not None and not was_stopped:
                raise InstallerError("STANDBY_HAS_HUB")
            folder = backups.check_folder_path(folder)
            secrets = installer._with_credentials(credentials)  # noqa: SLF001
            found = backups.list_folder(installer.driver(), state.install_id, folder, secrets)
            # The small copy the main server makes for its standby opens at once; the full backup can be tens
            # of gigabytes, and is fetched afterwards. Without one, the main server knows of no standby yet.
            small = hourly([f["name"] for f in found])
            if small is None:
                raise InstallerError("STANDBY_NOT_KEPT", folder)
            if was_stopped and not confirm:
                raise InstallerError("RESTORE_CONFIRM_NEEDED", "this server's own copy of the hub")
            path = self._fetch(folder, small, secrets, state.install_id)
            try:
                reader = archive.Reader(path, passphrase)
                key, manifest = reader.key, reader.manifest
                reader.close()
            except InstallerError:
                path.unlink(missing_ok=True)
                raise
            if was_stopped:
                self._remove_own_hub(state.install_id)
            secrets.put(backups.BACKUP_KEY, base64.b64encode(key).decode("ascii"))
            secrets.put(backups.BACKUP_SALT, str(manifest["kdf"]["salt"]))
            installer.store.save_secrets(secrets)
            self._save(
                role=STANDBY,
                folder=folder,
                install_id=str(manifest.get("install_id") or ""),
                hub=str((manifest.get("hostnames") or {}).get("hub") or ""),
                since=self._now(),
                copy=None,
                release=None,
                error=None,
                images=None,
                models=None,
                main_answered=None,
                taken=None,
                were_running=None,
                watch=False,
            )
            self._server()
            self._wake.set()
        return self.view()

    def _remove_own_hub(self, install_id: str) -> None:
        from manager.apply.engine import teardown

        installer = self.installer
        me = self.settings.self_container
        driver, plan = installer.driver(), installer.load().plan
        # What no full backup holds, the model files above all, is on this machine alone: it stays, and is
        # there again if this server takes the hub over later (V1-BACK-08).
        held = backups.items_here(driver, plan, "full") if plan is not None else []
        keep = backups.kept_volumes(driver, install_id, plan, held)
        teardown(install_id, driver, remove_data=True, detach=(me,) if me else (), keep=keep)
        installer.store.save_apply({})
        installer.store.save_backup({})
        installer.save(iv.load_state(None))

    def leave(self) -> dict[str, Any]:
        """No longer a standby: the copy goes, and the machine is as it was before."""
        with self.lock:
            if self.role() != STANDBY:
                raise InstallerError("STANDBY_WRONG_ROLE", "this server is not a standby")
            record = self.load()
            if (record.get("models") or {}).get("made_here"):
                # The library this standby filled goes too; one that was here before it stays.
                driver, name = self.installer.driver(), backups.library_volume(record["install_id"])
                if library.here(driver, record["install_id"]):
                    driver.remove_volume(name)
            self._forget()
            secrets = self.installer.store.load_secrets()
            for ref in (backups.BACKUP_KEY, backups.BACKUP_SALT):
                secrets.discard(ref)
            self.installer.store.save_secrets(secrets)
        return self.view()

    def _key(self, secrets: Any) -> bytes | None:
        return base64.b64decode(secrets.get(backups.BACKUP_KEY)) if secrets.has(backups.BACKUP_KEY) else None

    def _room(self, size: int) -> None:
        # Copying a backup out of Docker takes its size twice for a moment (backups.fetch).
        need = size * 2 + 1000**3
        if self.free_bytes() < need:
            raise InstallerError("STANDBY_NO_ROOM", f"{need / 1e9:.0f} GB needed")

    def _fetch(self, folder: str, name: str, secrets: Any, install_id: str) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self.dir / backups.check_filename(name)
        if not path.exists():
            fresh = self.dir / f"{name}.new"
            backups.fetch(self.installer.driver(), install_id, folder, name, fresh, secrets)
            fresh.replace(path)
        return path

    def _check(self, path: Path, key: bytes) -> dict[str, Any]:
        """Opens every part of a copy, keeping none of it: a damaged one is found now, not on the day."""

        class Nowhere:
            def write(self, data: bytes) -> int:
                return len(data)

        reader = archive.Reader(path, key=key)
        try:
            for name in reader.names():
                reader.decrypt_to(name, Nowhere())  # type: ignore[arg-type]
            release = json.loads(reader.decrypt("release.json")) if "release.json" in reader.names() else {}
            return {"manifest": reader.manifest, "release": release}
        finally:
            reader.close()

    def sync(self) -> None:
        """Fetches what is new at the backup place, checks it and gets the programs it needs."""
        installer = self.installer
        record = self.load()
        folder, install_id = record["folder"], record["install_id"]
        secrets = installer.store.load_secrets()
        key = self._key(secrets)
        try:
            if key is None:
                raise InstallerError("BACKUP_NOT_SET_UP")
            driver = installer.driver()
            found = {f["name"]: f for f in backups.list_folder(driver, install_id, folder, secrets)}
            ours = [n for n in found if backups.made_at(n, install_id)]
            full, databases = newest(ours)
            if full is None:
                raise InstallerError("STANDBY_NO_BACKUP", folder)
            held = record.get("copy") or {}
            if (held.get("full"), held.get("databases")) != (full, databases):
                release, made = {}, held.get("made")
                for name in (n for n in (full, databases) if n):
                    if name in (held.get("full"), held.get("databases")):
                        continue
                    if not (self.dir / name).exists():
                        self._room(int(found[name]["size"]))
                    path = self._fetch(folder, name, secrets, install_id)
                    try:
                        checked = self._check(path, key)
                    except InstallerError:
                        path.unlink(missing_ok=True)
                        raise
                    release = checked["release"]
                    made = checked["manifest"].get("created")
                keep = {full, databases}
                size = sum(int(found[n]["size"]) for n in keep if n)
                record = self._save(
                    copy={"full": full, "databases": databases, "made": made, "size": size},
                    release=release or record.get("release"),
                    images=None,
                )
                for path in self.dir.glob("*"):
                    if path.is_file() and path.name not in keep:
                        path.unlink(missing_ok=True)
            if not self._same_build(record):
                return
            if not record.get("images"):
                self._images(record, key)
            self._models(self.load(), key, secrets)
            self._save(error=None)
        except InstallerError as exc:
            log.warning("the standby's copy is not up to date: %s", exc.code)
            self._save(error=exc.to_dict())
        finally:
            self._look_at_main()
            self._say(secrets)

    def _same_build(self, record: dict[str, Any]) -> bool:
        """The hub's databases fit the installer build that runs the hub, so the standby follows it: when the
        main server is on another release, this manager is replaced by that one, as an update does it."""
        updater = self.installer.updater
        here = updater.running()["number"]
        release = record.get("release") or {}
        there = release.get("number")
        if there is None or here is None or there == here:
            return True
        image = str(release.get("installer") or "")
        run = updater.run()
        if updater.active() or run.get("id") == f"standby-{there}":
            # Under way, or tried and not possible: said on the page rather than tried every few minutes.
            if not updater.active():
                raise InstallerError("STANDBY_OTHER_BUILD", str(release.get("version") or there))
            return False
        if not _INSTALLER.match(image):
            raise InstallerError("STANDBY_OTHER_BUILD", str(release.get("version") or there))
        driver = self.installer.driver()
        driver.pull(image)
        info = driver.image_info(image)
        if info is None or info.env.get(trains.NUMBER_ENV) != str(there):
            raise InstallerError("STANDBY_OTHER_BUILD", str(release.get("version") or there))
        if self.role() != STANDBY:
            return False  # it took over meanwhile
        log.info("following the main server to release %s", release.get("version"))
        updater.follow(there, str(release.get("version") or there), image)
        return False

    def _images(self, record: dict[str, Any], key: bytes) -> None:
        """Downloads the programs this hub runs, so a take over needs no internet."""
        newer = record["copy"].get("databases") or record["copy"]["full"]
        reader = archive.Reader(self.dir / newer, key=key)
        try:
            from manager.plan import load_plan
            from manager.secrets import SecretStore

            plan = load_plan(reader.plain(archive.PLAN))
            secrets = SecretStore(json.loads(reader.decrypt("secrets.json")))
        finally:
            reader.close()
        driver = self.installer.driver()
        images = sorted({c.image for c in desired_stack(plan, comp.CATALOGUE, secrets).containers})
        for done, image in enumerate(images):
            if not driver.image_present(image):
                self._save(images={"done": done, "of": len(images), "ready": False})
                driver.pull(image)
        self._save(images={"done": len(images), "of": len(images), "ready": True})

    def _models(self, record: dict[str, Any], key: bytes, secrets: Any) -> None:
        """Brings the library here up to the newest copy of the model files (V1-BACK-09), so a take over has
        them without the backup place."""
        driver, install_id, folder = self.installer.driver(), record["install_id"], record["folder"]
        held = record.get("models") or {}
        found = library.copies(driver, install_id, folder, secrets, key)
        if not found:
            self._save(models={"state": "none"})  # turned off on the main server, or not copied yet
            return
        newest_copy = found[-1]
        if held.get("copy") == newest_copy.id and held.get("state") == "done":
            return
        made_here = bool(held.get("made_here")) or not library.here(driver, install_id)
        need = newest_copy.size - library.size_here(driver, install_id)
        if need > 0 and self.free_bytes() < need + 2 * 1000**3:
            raise InstallerError("STANDBY_NO_ROOM", f"{need / 1e9:.0f} GB more needed for the model files")
        about = {**newest_copy.view(), "copy": newest_copy.id, "made_here": made_here}
        # What is held already counts until the newer copy is in: only a first one makes this server unready.
        state = "updating" if held.get("state") in ("done", "updating") else "copying"
        shown = -1

        def progress(done: float) -> None:
            nonlocal shown
            if int(done * 100) != shown:
                shown = int(done * 100)
                self._save(models={**about, "state": state, "percent": shown})

        progress(0.0)
        library.restore(driver, install_id, folder, secrets, newest_copy.id, "if-changed", progress, key)
        self._save(models={**about, "state": "done"})

    def _look_at_main(self) -> None:
        record = self.load()
        if record.get("role") == STANDBY and record.get("hub"):
            alive = self.answers(record["hub"])
            self._save(main={"answers": alive, "looked": self._now()},
                       main_answered=self._now() if alive else record.get("main_answered"))  # fmt: skip

    def _say(self, secrets: Any) -> None:
        """Tells the main server what this standby holds, for its page."""
        record, key = self.load(), self._key(secrets)
        if record.get("role") != STANDBY or key is None:
            return
        note = {
            "server": self._server(),
            "name": self._name(),
            "at": self._now(),
            "made": (record.get("copy") or {}).get("made"),
            "ready": self._ready(record),
            "error": (record.get("error") or {}).get("code"),
        }
        try:
            write_note(
                self.installer.driver(), record["install_id"], record["folder"], secrets, STANDBY_NOTE,
                seal(key, STANDBY_NOTE, note),
            )  # fmt: skip
        except InstallerError as exc:
            log.info("the main server was not told about this standby: %s", exc.code)

    @staticmethod
    def _ready(record: dict[str, Any]) -> bool:
        models = (record.get("models") or {}).get("state")
        return (
            bool(record.get("copy"))
            and bool((record.get("images") or {}).get("ready"))
            and models in ("done", "updating", "none")
        )

    def _refuse_while_answering(self, plan: Any = None) -> None:
        hub = plan.hostnames.get("hub") if plan is not None else self.load().get("hub")
        if hub and self.answers(hub):
            raise InstallerError("STANDBY_MAIN_ANSWERS", hub)

    def take_over(self, main_is_off: bool, background: bool = True) -> dict[str, Any]:
        """Runs the hub here, from the newest copy: the last full backup's files with the newest databases."""
        installer = self.installer
        with self.lock, installer.lock:
            record = self.load()
            if record.get("role") != STANDBY:
                raise InstallerError("STANDBY_WRONG_ROLE", "this server is not a standby")
            if not main_is_off:
                raise InstallerError("STANDBY_CONFIRM_OFF")
            installer.guard_idle()
            copy = record.get("copy")
            if not copy:
                raise InstallerError("STANDBY_NO_BACKUP", record["folder"])
            self._refuse_while_answering()
            secrets = installer.store.load_secrets()
            key = self._key(secrets)
            if key is None:
                raise InstallerError("BACKUP_NOT_SET_UP")
            folder, install_id = record["folder"], record["install_id"]
            turn, unsaid = 1, False
            try:
                texts = read_notes(installer.driver(), install_id, folder, secrets)
                turn = int((unseal(key, ACTIVE_NOTE, texts.get(ACTIVE_NOTE, "")) or {}).get("turn") or 0) + 1
            except InstallerError as exc:
                # The backup place went down with the main server. The hub matters more; the note follows.
                log.warning("the backup place does not answer, taking over without the note: %s", exc.code)
                turn, unsaid = int(record.get("turn") or 0) + 1000, True
            root = installer._restore_dir()  # noqa: SLF001
            root.mkdir(parents=True, exist_ok=True)
            opened = backups.open_backup(self.dir / copy["full"], "", root / "data", key=key)
            if copy.get("databases"):
                newer = backups.open_backup(self.dir / copy["databases"], "", root / "newer", key=key)
                opened = backups.combine(opened, newer, root)
            if not unsaid:
                self._claim(install_id, folder, secrets, key, turn)
            # From here this server is the hub's: a restart in the middle carries on with the restore.
            self._save(role=MAIN, turn=turn, unsaid=unsaid, watch=True, copied_at=self.wall(), seen=None,
                       took_over={"at": self._now(), "made": copy.get("made")})  # fmt: skip
            try:
                # The model files are in place already, from the newest copy: nothing is fetched now, when the
                # backup place may be down with the main server.
                view = installer.restore_opened(
                    opened, folder, credentials=self._credentials(secrets), background=background,
                    without_models=(record.get("models") or {}).get("state") in ("done", "updating", "none")
                    or unsaid,
                )  # fmt: skip
            except InstallerError:
                if installer.load().plan is None:
                    self._save(role=STANDBY)  # nothing was put in place: it can be tried again
                raise
            shutil.rmtree(self.dir, ignore_errors=True)
            return view

    @staticmethod
    def _credentials(secrets: Any) -> dict[str, str]:
        names = {
            "access_key": remote.S3_ACCESS_KEY,
            "secret_key": remote.S3_SECRET_KEY,
            "password": remote.SFTP_PASSWORD,
        }
        return {k: secrets.get(ref) for k, ref in names.items() if secrets.has(ref)}

    # The beat

    def on_start(self) -> None:
        """Before anything else of the hub is looked after: a hub another server runs is stopped at once."""
        role = self.role()
        if role == STOPPED:
            self.keep_stopped()
        elif role == MAIN:
            self.look()

    def tick(self, force: bool = False) -> None:
        record = self.load()
        role = record.get("role")
        if role is None:
            return
        if role == STOPPED:
            self.keep_stopped()
            return
        if role == STANDBY and self.installer.updater.run().get("state") in SUPERVISED:
            return
        if role == MAIN and self.copy_due():
            self._copy()
        # A main server that could not read the notes looks again every minute: it may have just come back.
        wait = TICK_SECONDS if role == MAIN and record.get("error") else CHECK_SECONDS
        if not force and self.wall() - float(record.get("checked_at") or 0) < wait:
            return
        self._save(checked_at=self.wall())
        if role == STANDBY:
            self.sync()
        elif record.get("watch") or record.get("turn"):
            self.look()

    def check_now(self) -> dict[str, Any]:
        self._save(checked_at=0)
        self._wake.set()
        return self.view()

    def start_ticker(self, interval: float = TICK_SECONDS) -> threading.Thread:
        def loop() -> None:
            while not self._stop.is_set():
                self._wake.wait(interval)
                forced = self._wake.is_set()
                self._wake.clear()
                if self._stop.is_set():
                    return
                try:
                    self.tick(force=forced)
                except InstallerError as exc:
                    log.warning("the standby server's round failed: %s", exc.code)
                except Exception:  # noqa: BLE001 - the beat must outlive any one failure
                    log.exception("the standby server's round failed")

        thread = threading.Thread(target=loop, name="standby", daemon=True)
        thread.start()
        return thread

    def stop_ticker(self) -> None:
        self._stop.set()
        self._wake.set()

    # What the screens show

    def view(self) -> dict[str, Any]:
        record = self.load()
        role = record.get("role")
        error = record.get("error")
        if error:
            entry = lookup(error["code"])
            error = {"code": error["code"], "message": entry.message, "check": list(entry.check),
                     "detail": error.get("detail") or ""}  # fmt: skip
        out: dict[str, Any] = {"role": role, "error": error, "address": self.settings.host_address or ""}
        if role == MAIN:
            seen = record.get("seen")
            out.update(watch=bool(record.get("watch")), seen=seen, took_over=record.get("took_over"))
        elif role == STANDBY:
            out.update(
                hub=record.get("hub"),
                folder=record.get("folder"),
                copy=record.get("copy"),
                images=record.get("images"),
                models=record.get("models"),
                main=record.get("main"),
                main_answered=record.get("main_answered"),
                ready=self._ready(record),
                release=(record.get("release") or {}).get("version"),
            )
        elif role == STOPPED:
            state = self.installer.load()
            out.update(taken_at=(record.get("taken") or {}).get("at"),
                       hub=state.hub_hostname, folder=self.installer.backup_folder(state))  # fmt: skip
        return out

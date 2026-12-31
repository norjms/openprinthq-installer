"""The model files in the backups (V1-BACK-09): every STL, 3MF and G-code file of the hub's library.

The library is large and changes little, so it does not go into the nightly backup file. It is copied beside
the backups by restic (https://restic.net, BSD-2-Clause), which stores each piece of data once: the first copy
takes the library's size and every later one only what is new or changed, and each night can still be brought
back as it was. restic encrypts everything with a key made from the backup key, so the backup passphrase opens
the model files too, and nothing else does.

The copies are in one folder at the backup place, ``openprinthq-<install id>-models``. Nothing in a backup
file points at a copy: a backup is matched with the first copy made after it, which holds every file its
database names, or, with none, the last one before it (``choose``). So a night on which one of the two
failed can still be restored.

restic runs in a short-lived container, as every other backup helper does. For a bucket or an SFTP server it
runs inside rclone's container and reaches them through rclone, with the settings the backups themselves use
(manager.remote).
"""

import base64
import hashlib
import hmac
import json
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from manager import backups, remote
from manager.components import RESTIC_IMAGE
from manager.driver.base import Driver, Mount, install_labels
from manager.errors import InstallerError
from manager.secrets import SecretStore

LIBRARY = "/library"
HOST = "openprinthq"  # restic compares a copy with the last one of the same host, and a container's changes
TIMEOUT = 24 * 3600  # the first copy of a large library, over a home's upload
POLL_SECONDS = 3.0
# A copy is its backup's own when it was made within this time after it.
SAME_RUN = timedelta(hours=26)
NOT_THERE, NO_ROOM = 10, 20  # restic's code for no repository, and ours for too little room

Progress = Callable[[float], None]


def place(install_id: str) -> str:
    """The folder at the backup place that holds the copies."""
    return f"openprinthq-{install_id}-models"


def password(key: bytes) -> str:
    mac = hmac.new(key, b"openprinthq model files", hashlib.sha256)
    return base64.b64encode(mac.digest()).decode("ascii")


def key_of(secrets: SecretStore) -> bytes:
    if not secrets.has(backups.BACKUP_KEY):
        raise InstallerError("BACKUP_NOT_SET_UP")
    return base64.b64decode(secrets.get(backups.BACKUP_KEY))


@dataclass(frozen=True)
class Copy:
    """One copy of the model files, as restic lists it."""

    id: str
    at: datetime
    files: int = 0
    size: int = 0

    def view(self) -> dict[str, Any]:
        return {"at": self.at.isoformat(), "files": self.files, "size": self.size}


# The shell each container runs. What differs from one run to the next comes through its environment.
_COPY = f"""
restic cat config >/dev/null 2>/tmp/said; s=$?
if [ "$s" = {NOT_THERE} ]; then
  [ "$AHI_FIRST" = yes ] || exit {NOT_THERE}
  if [ -n "$AHI_LOCAL" ]; then
    need=$(du -sk {LIBRARY} | cut -f1); free=$(df -Pk {backups.FOLDER_TARGET} | awk 'NR==2 {{print $4}}')
    if [ "$free" -lt $((need + need / 20)) ]; then echo "AHI_ROOM $need $free"; exit {NO_ROOM}; fi
  fi
  restic init >/dev/null 2>/tmp/said || {{ s=$?; cat /tmp/said; exit "$s"; }}
elif [ "$s" != 0 ]; then cat /tmp/said; exit "$s"; fi
restic unlock >/dev/null 2>&1
copy() {{ nice -n 15 restic backup {LIBRARY} --host {HOST} --json --retry-lock 10m; }}
copy; s=$?
# A file that went while it was read is no fault: once more, and it is not asked for again.
if [ "$s" = 3 ]; then copy; s=$?; fi
exit "$s"
"""
_LIST = "restic snapshots --json --no-lock"
_FORGET = "restic forget --prune --max-unused 10% --retry-lock 10m $AHI_COPIES"
_RESTORE = 'nice -n 5 restic restore "$AHI_COPY" --target /to --overwrite "$AHI_HOW" --no-lock --json'


def _said(out: str) -> str:
    """The last thing restic complained of, in one line."""
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    for line in reversed(lines):
        if not line.startswith("{"):
            continue
        try:
            body = json.loads(line)
        except ValueError:
            continue
        kind = body.get("message_type")
        if kind == "exit_error":
            return str(body.get("message") or "")[:300]
        if kind == "error":
            return str((body.get("error") or {}).get("message") or "")[:300]
    plain = [line for line in lines if not line.startswith("{")]
    return plain[-1][:300] if plain else ""


def _percent(out: str) -> float | None:
    for line in reversed(out.splitlines()):
        if '"percent_done"' in line:
            try:
                return min(1.0, float(json.loads(line).get("percent_done") or 0))
            except ValueError:
                return None
    return None


def _run(
    driver: Driver,
    install_id: str,
    suffix: str,
    folder: str,
    secrets: SecretStore,
    key: bytes,
    script: str,
    *,
    env: dict[str, str] | None = None,
    mounts: tuple[Mount, ...] = (),
    writes: bool = False,
    timeout: float = 600,
    progress: Progress | None = None,
    tail: int = 400,
) -> tuple[int, str]:
    """One restic container, run to its end: its exit code and what it said."""
    folder = backups.check_folder_path(folder)
    settings = {
        "RESTIC_PASSWORD": password(key),
        "RESTIC_PROGRESS_FPS": "0.3",
        "XDG_CACHE_HOME": "/tmp/cache",
        # A backup never takes the machine from the prints it watches over.
        "GOMAXPROCS": "2",
        **(env or {}),
    }
    if remote.is_remote(folder):
        target = remote.parse(folder)
        settings |= remote.env(target, secrets)
        settings["RESTIC_REPOSITORY"] = "rclone:" + remote.path(target, filename=place(install_id))
        image, script = remote.RCLONE_IMAGE, remote.prelude(target) + "true\n" + script
    else:
        settings["RESTIC_REPOSITORY"] = f"{backups.FOLDER_TARGET}/{place(install_id)}"
        settings["AHI_LOCAL"] = "yes"
        image = RESTIC_IMAGE
        mounts = (*mounts, Mount(folder, backups.FOLDER_TARGET, read_only=not writes, bind=True))
    with backups.helper(
        driver, install_id, suffix, image=image, command=("-c", script), env=settings, mounts=mounts,
        entrypoint=("sh",),
    ) as name:  # fmt: skip
        if image != RESTIC_IMAGE:
            _bring_restic(driver, install_id, name)
        driver.start(name)
        deadline = time.monotonic() + timeout
        while progress is not None:
            state = driver.inspect(name)
            if state is None or not state.running:
                break
            if time.monotonic() > deadline:
                raise InstallerError("BACKUP_MODELS_FAILED", f"not done after {timeout / 3600:.0f} hours")
            done = _percent(driver.logs(name, tail=20))
            if done is not None:
                progress(done)
            time.sleep(POLL_SECONDS)
        status = driver.wait(name, timeout=max(60.0, deadline - time.monotonic()))
        return status, driver.logs(name, tail=tail)


def _bring_restic(driver: Driver, install_id: str, name: str) -> None:
    """Puts the restic program, one file that needs nothing else, into rclone's container."""
    with backups.helper(driver, install_id, "models-program", image=RESTIC_IMAGE) as source:
        with tempfile.TemporaryFile() as raw:
            driver.copy_from(source, "/usr/bin/restic", raw)
            raw.seek(0)
            driver.copy_to(name, "/usr/bin", raw)


def _fail(status: int, out: str, code: str) -> InstallerError:
    if status == NOT_THERE:
        return InstallerError("BACKUP_MODELS_GONE")
    if status == 12:
        return InstallerError("BACKUP_MODELS_KEY")
    if status == NO_ROOM:
        need, free = next(
            (line.split()[1:3] for line in out.splitlines() if line.startswith("AHI_ROOM")), ("0", "0")
        )
        return InstallerError(
            "BACKUP_NO_ROOM",
            f"The model files need {int(need) * 1024 / 1e9:.0f} GB there and {int(free) * 1024 / 1e9:.0f} GB "
            "is free.",
        )
    return InstallerError(code, f"exited {status}: {_said(out)}")


def here(driver: Driver, install_id: str) -> bool:
    """Whether this machine has the hub's library."""
    wanted = backups.library_volume(install_id)
    return any(v.name == wanted for v in driver.list_volumes(install_labels(install_id)))


def copy(
    driver: Driver,
    install_id: str,
    folder: str,
    secrets: SecretStore,
    first: bool = True,
    progress: Progress | None = None,
) -> dict[str, Any]:
    """Copies what is new or changed since the last copy. ``first``: whether this may be the first one there;
    when it may not be and the earlier ones are missing, the disk is most likely not mounted."""
    status, out = _run(
        driver, install_id, "backup-models", folder, secrets, key_of(secrets), _COPY,
        env={"AHI_FIRST": "yes" if first else "no"},
        mounts=(Mount(backups.library_volume(install_id), LIBRARY, read_only=True),),
        writes=True, timeout=TIMEOUT, progress=progress or (lambda done: None),
    )  # fmt: skip
    if status != 0:
        raise _fail(status, out, "BACKUP_MODELS_FAILED")
    for line in reversed(out.splitlines()):
        if '"summary"' in line:
            said = json.loads(line)
            return {
                "files": int(said.get("total_files_processed") or 0),
                "size": int(said.get("total_bytes_processed") or 0),
                "added": int(said.get("data_added_packed") or said.get("data_added") or 0),
                "changed": int(said.get("files_new") or 0) + int(said.get("files_changed") or 0),
            }
    raise InstallerError("BACKUP_MODELS_FAILED", "restic did not say what it copied")


def _when(text: str) -> datetime:
    """restic's time, with up to nine digits after the second."""
    head, _, rest = text.partition(".")
    if not rest:
        return datetime.fromisoformat(text)
    digits = len(rest) - len(rest.lstrip("0123456789"))
    return datetime.fromisoformat(f"{head}.{rest[: min(digits, 6)]:0<6}{rest[digits:]}")


def copies(
    driver: Driver, install_id: str, folder: str, secrets: SecretStore, key: bytes | None = None
) -> list[Copy]:
    """Every copy at the backup place, oldest first; none when there is no folder of them."""
    status, out = _run(
        driver, install_id, "models-list", folder, secrets, key or key_of(secrets), _LIST, tail=100000
    )
    if status == NOT_THERE:
        return []
    if status != 0:
        raise _fail(status, out, "BACKUP_FOLDER_UNREADABLE")
    try:
        rows = json.loads(out[out.index("[") : out.rindex("]") + 1])
        found = [
            Copy(
                str(row["id"]),
                _when(row["time"]),
                int((row.get("summary") or {}).get("total_files_processed") or 0),
                int((row.get("summary") or {}).get("total_bytes_processed") or 0),
            )
            for row in rows
        ]
    except (ValueError, KeyError, TypeError) as exc:
        raise InstallerError("BACKUP_FOLDER_UNREADABLE", f"the model files: {type(exc).__name__}") from None
    return sorted(found, key=lambda c: c.at)


def choose(found: list[Copy], made: datetime) -> Copy | None:
    """The copy that goes with a backup made at ``made``: the first one after it, else the last before it."""
    later = [c for c in found if c.at >= made]
    return later[0] if later else found[-1] if found else None


def belongs(copy: Copy, made: datetime) -> bool:
    """Whether a copy is of the same time as the backup, so its files replace those that are here."""
    return made <= copy.at <= made + SAME_RUN


def to_forget(found: list[Copy], kept: Iterable[datetime]) -> list[Copy]:
    """The copies no backup needs any more: neither the newest, nor chosen for one that is still kept."""
    if not found:
        return []
    needed = {found[-1].id} | {c.id for made in kept if (c := choose(found, made)) is not None}
    return [c for c in found if c.id not in needed]


def prune(
    driver: Driver, install_id: str, folder: str, secrets: SecretStore, kept: Iterable[datetime]
) -> int:
    """Removes the copies whose backups are gone, and the data only they held."""
    drop = to_forget(copies(driver, install_id, folder, secrets), kept)
    if drop:
        status, out = _run(
            driver, install_id, "models-prune", folder, secrets, key_of(secrets), _FORGET,
            env={"AHI_COPIES": " ".join(c.id for c in drop)}, writes=True, timeout=TIMEOUT,
        )  # fmt: skip
        if status != 0:
            raise _fail(status, out, "BACKUP_PRUNE_FAILED")
    return len(drop)


def size_here(driver: Driver, install_id: str) -> int:
    """How much the library on this machine takes, 0 when there is none."""
    if not here(driver, install_id):
        return 0
    mounts = (Mount(backups.library_volume(install_id), LIBRARY, read_only=True),)
    script = ("sh", "-c", f"du -sk {LIBRARY} | cut -f1")
    with backups.helper(driver, install_id, "models-size", command=script, mounts=mounts) as name:
        backups._run(driver, name, "BACKUP_FOLDER_UNREADABLE", timeout=600)  # noqa: SLF001
        said = driver.logs(name, tail=5).strip()
    return int(said) * 1024 if said.isdigit() else 0


def restore(
    driver: Driver,
    install_id: str,
    folder: str,
    secrets: SecretStore,
    copy: str,
    how: str = "always",
    progress: Progress | None = None,
    key: bytes | None = None,
) -> None:
    """Puts a copy's files into this machine's library. Files here that the copy does not hold stay. ``how``:
    restic's word for a file that is here already: "always" makes it the copy's, "never" leaves it."""
    volume = backups.library_volume(install_id)
    driver.create_volume(volume, install_labels(install_id))
    status, out = _run(
        driver, install_id, "restore-models", folder, secrets, key or key_of(secrets), _RESTORE,
        env={"AHI_COPY": copy, "AHI_HOW": how}, mounts=(Mount(volume, f"/to{LIBRARY}"),),
        timeout=TIMEOUT, progress=progress or (lambda done: None),
    )  # fmt: skip
    if status != 0:
        raise _fail(status, out, "RESTORE_MODELS_FAILED")


def plan_restore(
    driver: Driver,
    install_id: str,
    folder: str,
    secrets: SecretStore,
    key: bytes,
    made: datetime,
    free: int,
) -> dict[str, Any] | None:
    """What a restore of a backup made at ``made`` does about the model files: which copy, and how it treats
    files already here. None when there is no copy. Refused when they do not fit."""
    chosen = choose(copies(driver, install_id, folder, secrets, key), made)
    if chosen is None:
        return None
    need = chosen.size - size_here(driver, install_id)
    if need > 0 and free < need + 2 * 1000**3:
        raise InstallerError(
            "RESTORE_NO_ROOM",
            f"The model files need {need / 1e9:.0f} GB more on this machine and {free / 1e9:.0f} GB is free.",
        )
    how = "always" if belongs(chosen, made) else "never"
    return {"folder": folder, "copy": chosen.id, "how": how, **chosen.view()}


def parse_made(text: Any) -> datetime:
    try:
        return datetime.fromisoformat(str(text))
    except ValueError:
        raise InstallerError("BACKUP_CORRUPT", "the backup does not say when it was made") from None


def scratch_room(path: Path, need: int, free: Callable[[Path], int]) -> None:
    """Refuses a backup that would fill this machine's own disk (V1-BACK-10)."""
    have = free(path)
    if have < need:
        raise InstallerError(
            "BACKUP_NO_ROOM",
            f"The backup needs {need / 1e9:.0f} GB free on this machine and {have / 1e9:.0f} GB is free.",
        )

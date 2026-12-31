"""Backups and restores of a v1 installation (V1-BACK-01 to V1-BACK-07).

What a backup holds, by tier (decision 37):

- databases: each database in the stack's Postgres, dumped from a throwaway container on the stack network:
  the hub's (or the user's own Postgres, when the hub's database is theirs), Authelia's and LLDAP's (the
  logins), and, when the installer runs OpenPrintHQ, its two, the control-plane's and the engine's; Spoolman's
  data volume when the installer runs Spoolman; the store's MariaDB when it runs the store.
- full: the above, plus the hub's data volume, the store's files, when the installer runs OpenPrintHQ the
  engine's files (uploads, archives, timelapses), and the desktop apps' settings when it runs those.

The model files are not in it. They are copied beside the backups, only what changed each night
(manager.library, V1-BACK-09).

Every backup also holds the plan (plain), and the secrets and interview state (encrypted). The file format
is in ``manager.archive``.

Backups are written to a folder on the host (decision 88), or to an S3-compatible bucket or an SFTP server
(round 29, manager.remote). The manager never mounts the folder itself: a short-lived helper container binds
it for each read or write, so the folder can change without restarting the manager (V1-BACK-07). A bucket or
an SFTP server is reached the same way, from a short-lived rclone container.

Restore checks the whole backup, including every encrypted chunk, before it changes anything. It then
writes the secrets and the interview state, refills the data volumes, and runs a normal apply in which the
database phase loads the dumps into empty databases before anything that uses them first starts. A new
hostname is written through the plan, and the steps that depend on it are marked to run again (decision 38).

On a machine that already runs the hub, a restore removes only what the backup can put back. A volume the
backup does not hold, the model files above all, stays as it is (``kept_volumes``, V1-BACK-08).
"""

import base64
import io
import json
import posixpath
import re
import shutil
import tarfile
import tempfile
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_hex
from typing import Any, BinaryIO
from urllib.parse import urlsplit, urlunsplit

from manager import archive, remote
from manager import components as comp
from manager.apply.engine import desired_stack, network_name, prefix
from manager.driver.base import ContainerSpec, Driver, Mount, install_labels
from manager.errors import InstallerError
from manager.plan import Mode, Plan, StepStatus, Verification, dump_plan, load_plan, valid_hostname
from manager.preflight import PROBE_IMAGE
from manager.secrets import SecretStore

EXTENSION = ".ahbackup"
TIERS = ("databases", "full")
# In the name of the databases' copy made every hour for a standby server (manager.standby), in place of the
# tier, so that retention tells it from the nightly backups.
HOURLY = "hourly"
KEEP_HOURLY = 24
FOLDER_TARGET = "/backups"
BACKUP_KEY = "secret:backup.key"
BACKUP_SALT = "secret:backup.salt"
MIN_PASSPHRASE = 12
DUMP_TIMEOUT = 3600
MOVE_TIMEOUT = 24 * 3600  # the model files can be hundreds of gigabytes
_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.ahbackup$")
# Host folders a backup folder may not be, or sit under: the system's own, and Docker's.
_SYSTEM = ("/proc", "/sys", "/dev", "/etc", "/boot", "/bin", "/sbin", "/lib", "/lib64", "/usr", "/run",
           "/var/lib/docker")  # fmt: skip


# What goes in a backup


@dataclass(frozen=True)
class Item:
    """One piece of data in a backup: a database dump or a volume's files."""

    name: str
    kind: str  # "postgres", "mysql" (the store's MariaDB) or "volume"
    component: str
    volume: str = ""  # the volume's suffix, for a volume


def items(
    plan: Plan,
    tier: str,
    homes: tuple[str, ...] = (),
    shared_config: bool = True,
    shares: tuple[str, ...] = (),
    apps: tuple[tuple[str, str], ...] = (),
) -> list[Item]:
    """``homes``: the logins with a desktop of their own (V2-ORCA-10), whose files the full tier holds.
    ``shared_config``: whether the shared desktop's settings are still here to back up; with a desktop per
    person they go once a full backup holds the owner's copy. ``apps``: the same of every other desktop app,
    as (app, volume)."""
    if tier not in TIERS:
        raise InstallerError("BACKUP_TIER_UNSUPPORTED", tier)
    managed = set(plan.managed())
    out = [Item("data/hub.pgdump", "postgres", "database")]
    if "auth" in managed:
        out.append(Item("data/authelia.pgdump", "postgres", "auth"))
    if "directory" in managed:
        out.append(Item("data/lldap.pgdump", "postgres", "directory"))
    if "spoolman" in managed:
        out.append(Item("data/spoolman-data.tar", "volume", "spoolman", "data"))
    if "openprinthq" in managed:
        out.append(Item("data/openprinthq.pgdump", "postgres", "openprinthq"))
        out.append(Item("data/openprinthq-engine.pgdump", "postgres", OPHQ_ENGINE))
    if "store" in managed:
        # The store's database in every tier; its files (WordPress, plugins, themes, uploads) in the full one
        # (V2-STORE-09).
        out.append(Item("data/store.sql", "mysql", "store"))
    if tier == "full":
        if "store" in managed:
            out.append(Item("data/store-html.tar", "volume", "store", "html"))
        out.append(Item("data/hub-data.tar", "volume", "hub", "data"))
        if "openprinthq" in managed:
            out.append(Item("data/openprinthq-engine-data.tar", "volume", "openprinthq", "engine-data"))
        if "proxy" in managed:
            # The proxy's certificates and its ACME account (B44): a restore keeps them, so moving an
            # installation does not ask the certificate authority again and spend its weekly limit.
            out.append(Item("data/proxy-data.tar", "volume", "proxy", "data"))
        if "link" in managed:
            # The Link server's key and the printer sites paired with it, with their printers' addresses
            # (B33).
            out.append(Item("data/link-data.tar", "volume", "link", "data"))
        if "models" in managed:
            # The model library's index, thumbnails and settings (round 34); the models are the hub's library.
            out.append(Item("data/models-data.tar", "volume", "models", "data"))
        if "orcaslicer" in managed and (shared_config or not comp.per_person(plan)):
            # The OrcaSlicer desktop's settings: its printers, filaments and processes (round 30).
            out.append(Item("data/orcaslicer-config.tar", "volume", "orcaslicer", "config"))
        if "orcaslicer" in managed and comp.per_person(plan):
            # Each person's own desktop: their settings and files, and their folders of the outbox to the
            # hub (V2-ORCA-10).
            for uid in homes:
                out.append(Item(f"data/orcaslicer-home-{uid}.tar", "volume", "orcaslicer", f"home-{uid}"))
            out.append(Item("data/orcaslicer-outbox-people.tar", "volume", "orcaslicer", "outbox-people"))
            # Shared folders' files (V2-ORCA-11), by slug.
            for slug in shares:
                out.append(Item(f"data/share-{slug}.tar", "volume", "share", slug))
        if "orcaslicer" in managed:
            # Files sent to the hub that it has not taken in yet, and those it refused (V2-ORCA-08).
            out.append(Item("data/orcaslicer-outbox.tar", "volume", "orcaslicer", "outbox"))
        for app, volume in apps:
            out.append(Item(f"data/{app}-{volume}.tar", "volume", app, volume))
    return out


def volume_name(plan: Plan, item: Item) -> str:
    return f"{prefix(plan)}-{item.component}-{item.volume}"


# Volumes whose contents the installer writes itself at every apply, from the plan and the secrets. Left from
# before a restore they would hold the old secrets, so a restore always starts them empty.
_WRITTEN_BY_APPLY = (
    ("auth", "config"),
    ("auth", "sessions"),
    ("directory", "data"),
    ("openprinthq", "router"),
    ("proxy", "config"),
)
LIBRARY = ("hub", "library")  # the model files


def library_volume(install_id: str) -> str:
    return f"ahi-{install_id}-{LIBRARY[0]}-{LIBRARY[1]}"


def kept_volumes(
    driver: Driver, install_id: str, plan: Plan | None = None, members: Iterable[Any] = ()
) -> list[str]:
    """The volumes on this machine that putting a backup back must leave alone, because the backup cannot fill
    them again (V1-BACK-08). ``members``: what that backup holds, as items or the manifest's entries. Without
    a ``plan`` the backup is of another installation: nothing of this one comes back, and only its model
    files stay."""
    here = [v.name for v in driver.list_volumes(install_labels(install_id))]
    if plan is None:
        return [name for name in here if name == library_volume(install_id)]
    base = prefix(plan)
    refilled = {f"{base}-{component}-{suffix}" for component, suffix in _WRITTEN_BY_APPLY}
    for member in members:
        about = member if isinstance(member, dict) else vars(member)
        kind, component = about.get("kind"), about.get("component")
        if kind == "volume":
            refilled.add(f"{base}-{component}-{about.get('volume', '')}")
        elif kind == "postgres":
            # The one Postgres holds every database, under either name (round 29).
            refilled |= {f"{base}-database-data", f"{base}-stackdb-data"}
        elif kind == "mysql":
            refilled.add(f"{base}-store-db")
    return [name for name in here if name not in refilled]


@dataclass(frozen=True)
class PgTarget:
    host: str
    port: int
    user: str
    database: str
    password: str


# OpenPrintHQ keeps two databases in its one Postgres; the engine's is told apart by this name.
OPHQ_ENGINE = "openprinthq-engine"


def pg_target(plan: Plan, secrets: SecretStore, component: str) -> PgTarget:
    if component == "auth":
        return PgTarget(
            comp.POSTGRES_HOST, 5432, comp.AUTHELIA_DB, comp.AUTHELIA_DB, secrets.get(comp.AUTH_DB_PASSWORD)
        )
    if component == "directory":
        return PgTarget(
            comp.POSTGRES_HOST, 5432, comp.LLDAP_DB, comp.LLDAP_DB, secrets.get(comp.LLDAP_DB_PASSWORD)
        )
    if component in ("openprinthq", OPHQ_ENGINE):
        database = comp.OPHQ_CONTROL_DB if component == "openprinthq" else comp.OPHQ_ENGINE_DB
        return PgTarget(
            comp.POSTGRES_HOST, 5432, comp.OPHQ_DB_USER, database, secrets.get(comp.OPHQ_DB_PASSWORD)
        )
    database = plan.components["database"]
    password = secrets.get(comp.DATABASE_PASSWORD)
    if database.mode is Mode.MANAGED:
        return PgTarget(comp.POSTGRES_HOST, 5432, comp.MANAGED_DB_USER, comp.MANAGED_DB_NAME, password)
    parts = urlsplit(database.url or "")
    return PgTarget(parts.hostname or "", parts.port or 5432, parts.username or "", parts.path.lstrip("/"),
                    password)  # fmt: skip


# The backup folder


def check_folder_path(folder: str) -> str:
    """A folder on this machine, or a bucket or an SFTP server (manager.remote), checked."""
    if remote.is_remote(folder):
        remote.parse(folder)
        return folder.strip()
    folder = (folder or "").strip()
    clean = posixpath.normpath(folder) if folder else ""
    if not clean.startswith("/") or clean == "/" or any(c in clean for c in ":,\n\0"):
        raise InstallerError("BACKUP_FOLDER_INVALID", folder)
    if any(clean == s or clean.startswith(s + "/") for s in _SYSTEM):
        raise InstallerError("BACKUP_FOLDER_INVALID", f"{clean} is a system folder")
    return clean


def check_filename(name: str) -> str:
    if not _FILENAME.match(name or ""):
        raise InstallerError("BACKUP_NOT_FOUND", name)
    return name


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:300] if lines else ""


@contextmanager
def helper(
    driver: Driver,
    install_id: str,
    suffix: str,
    image: str = PROBE_IMAGE,
    command: tuple[str, ...] = ("true",),
    env: dict[str, str] | None = None,
    mounts: tuple[Mount, ...] = (),
    network: str | None = None,
    entrypoint: tuple[str, ...] | None = None,
    user: str | None = None,
    cap_drop: tuple[str, ...] = (),
    host_root: bool = False,
) -> Iterator[str]:
    """A one-shot container, created but not started, removed afterwards whatever happens."""
    name = f"ahi-{install_id}-{suffix}"
    if not driver.image_present(image):
        driver.pull(image)
    if driver.inspect(name) is not None:
        driver.remove(name)
    labels = install_labels(install_id)
    driver.create_container(
        ContainerSpec(
            name=name,
            image=image,
            command=command,
            env=tuple(sorted((env or {}).items())),
            network=network,
            mounts=mounts,
            labels=tuple(sorted(labels.items())),
            restart="no",
            entrypoint=entrypoint,
            user=user,
            cap_drop=cap_drop,
            host_root=host_root,
        )
    )
    try:
        yield name
    finally:
        driver.remove(name)


def _run(driver: Driver, name: str, code: str, timeout: float = DUMP_TIMEOUT) -> None:
    driver.start(name)
    status = driver.wait(name, timeout=timeout)
    if status != 0:
        raise InstallerError(code, f"exited {status}: {_last_line(driver.logs(name, tail=20))}")


def _rclone(
    driver: Driver,
    install_id: str,
    suffix: str,
    target: remote.Remote,
    secrets: SecretStore,
    script: str,
    mounts: tuple[Mount, ...] = (),
    extra_env: dict[str, str] | None = None,
) -> Any:
    """A short-lived rclone container for a bucket or an SFTP server, on Docker's default network, which
    reaches the internet; the stack's network does not need to."""
    env = {**remote.env(target, secrets), **(extra_env or {})}
    # rclone's image runs rclone itself; the transfers are a few rclone commands, so a shell runs them.
    command = ("-c", remote.prelude(target) + script)
    return helper(
        driver, install_id, suffix, image=remote.RCLONE_IMAGE, command=command, env=env, mounts=mounts,
        entrypoint=("sh",),
    )  # fmt: skip


def check_folder(driver: Driver, install_id: str, folder: str, secrets: SecretStore | None = None) -> str:
    """Prove the folder can be written, by writing and removing a file there (V1-BACK-07)."""
    folder = check_folder_path(folder)
    if remote.is_remote(folder):
        target = remote.parse(folder)
        probe = remote.quote(remote.path(target, filename=".artisanhub-write-check"))
        script = f"echo ok > /tmp/check && rclone copyto /tmp/check {probe} && rclone deletefile {probe}"
        with _rclone(driver, install_id, "backup-check", target, secrets or SecretStore(), script) as name:
            _run(driver, name, "BACKUP_FOLDER_NOT_WRITABLE", timeout=120)
        return folder
    probe = f"{FOLDER_TARGET}/.artisanhub-write-check"
    with helper(
        driver,
        install_id,
        "backup-check",
        command=("sh", "-c", f"echo ok > {probe} && rm {probe}"),
        mounts=(Mount(folder, FOLDER_TARGET, bind=True),),
    ) as name:
        _run(driver, name, "BACKUP_FOLDER_NOT_WRITABLE", timeout=60)
    return folder


def _list_remote(driver: Driver, install_id: str, folder: str, secrets: SecretStore) -> list[dict[str, Any]]:
    target = remote.parse(folder)
    # An SFTP folder not made yet is an empty one (rclone's exit code 3: directory not found).
    script = (
        f"rclone lsjson --files-only --no-mimetype {remote.quote(remote.path(target))}; s=$?; "
        '[ "$s" = 3 ] && echo "[]" && exit 0; exit "$s"'
    )
    with _rclone(driver, install_id, "backup-list", target, secrets, script) as name:
        _run(driver, name, "BACKUP_FOLDER_UNREADABLE", timeout=120)
        out = driver.logs(name, tail=100000)
    found = [f for f in remote.parse_listing(out) if _FILENAME.match(f["name"])]
    return sorted(found, key=lambda f: f["name"], reverse=True)


def list_folder(
    driver: Driver, install_id: str, folder: str, secrets: SecretStore | None = None
) -> list[dict[str, Any]]:
    folder = check_folder_path(folder)
    if remote.is_remote(folder):
        return _list_remote(driver, install_id, folder, secrets or SecretStore())
    script = f'for f in {FOLDER_TARGET}/*{EXTENSION}; do [ -f "$f" ] && stat -c "%n|%s|%Y" "$f"; done; true'
    with helper(
        driver,
        install_id,
        "backup-list",
        command=("sh", "-c", script),
        mounts=(Mount(folder, FOLDER_TARGET, read_only=True, bind=True),),
    ) as name:
        _run(driver, name, "BACKUP_FOLDER_UNREADABLE", timeout=60)
        out = driver.logs(name, tail=10000)
    found = []
    for line in out.splitlines():
        parts = line.strip().rsplit("|", 2)
        if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
            continue
        filename = posixpath.basename(parts[0])
        if _FILENAME.match(filename):
            modified = datetime.fromtimestamp(int(parts[2]), UTC).isoformat()
            found.append({"name": filename, "size": int(parts[1]), "modified": modified})
    return sorted(found, key=lambda f: f["name"], reverse=True)


@contextmanager
def _reader(
    driver: Driver, install_id: str, folder: str, filename: str, secrets: SecretStore
) -> Iterator[str]:
    """A stopped helper container holding the backup at FOLDER_TARGET/filename, to copy out of."""
    if not remote.is_remote(folder):
        mounts = (Mount(folder, FOLDER_TARGET, read_only=True, bind=True),)
        with helper(driver, install_id, "backup-read", mounts=mounts) as name:
            yield name
        return
    target = remote.parse(folder)
    source = remote.quote(remote.path(target, filename=filename))
    script = f"mkdir -p {FOLDER_TARGET} && rclone copyto {source} {FOLDER_TARGET}/{filename}"
    with _rclone(driver, install_id, "backup-read", target, secrets, script) as name:
        try:
            _run(driver, name, "BACKUP_FOLDER_UNREADABLE")
        except InstallerError as exc:
            if "not found" in exc.detail.lower():
                raise InstallerError("BACKUP_NOT_FOUND", filename) from None
            raise
        yield name


def fetch(
    driver: Driver,
    install_id: str,
    folder: str,
    filename: str,
    dest: Path,
    secrets: SecretStore | None = None,
) -> None:
    """Copy a backup out of the folder into ``dest`` on the manager's own volume."""
    folder = check_folder_path(folder)
    filename = check_filename(filename)
    partial = dest.with_name(dest.name + ".partial")
    with _reader(driver, install_id, folder, filename, secrets or SecretStore()) as name:
        with tempfile.TemporaryFile(dir=dest.parent) as raw:
            try:
                driver.copy_from(name, f"{FOLDER_TARGET}/{filename}", raw)
            except InstallerError as exc:
                if exc.code == "DRIVER_NOT_FOUND":
                    raise InstallerError("BACKUP_NOT_FOUND", filename) from None
                raise
            raw.seek(0)
            try:
                with tarfile.open(fileobj=raw, mode="r:") as tar:
                    files = [m for m in tar.getmembers() if m.isfile()]
                    handle = tar.extractfile(files[0]) if len(files) == 1 else None
                    if handle is None:
                        raise InstallerError("BACKUP_CORRUPT", "the copy holds no single file")
                    with partial.open("wb") as out:
                        shutil.copyfileobj(handle, out, 1 << 20)
                partial.replace(dest)
            finally:
                partial.unlink(missing_ok=True)


def write_to_folder(
    driver: Driver,
    install_id: str,
    folder: str,
    local: Path,
    filename: str,
    secrets: SecretStore | None = None,
) -> None:
    """Put a finished backup in the folder under a hidden name, then rename it, so the folder never shows
    a half-written backup. To a bucket or an SFTP server, rclone does the same: a bucket shows an object only
    once it is whole, and rclone writes to SFTP under a partial name and renames it."""
    folder = check_folder_path(folder)
    filename = check_filename(filename)
    if remote.is_remote(folder):
        target = remote.parse(folder)
        dest = remote.quote(remote.path(target, filename=filename))
        script = f"rclone copyto /tmp/{filename} {dest}"
        with _rclone(driver, install_id, "backup-write", target, secrets or SecretStore(), script) as name:
            try:
                driver.copy_to(name, "/tmp", archive.TarWrap(local, filename))
            except InstallerError as exc:
                raise InstallerError("BACKUP_FOLDER_NOT_WRITABLE", exc.detail) from None
            _run(driver, name, "BACKUP_FOLDER_NOT_WRITABLE")
        return
    partial = f".{filename}.partial"
    script = f'mv "{FOLDER_TARGET}/{partial}" "{FOLDER_TARGET}/{filename}"'
    with helper(
        driver,
        install_id,
        "backup-write",
        command=("sh", "-c", script),
        mounts=(Mount(folder, FOLDER_TARGET, bind=True),),
    ) as name:
        try:
            driver.copy_to(name, FOLDER_TARGET, archive.TarWrap(local, partial))
        except InstallerError as exc:
            raise InstallerError("BACKUP_FOLDER_NOT_WRITABLE", exc.detail) from None
        _run(driver, name, "BACKUP_FOLDER_NOT_WRITABLE", timeout=120)


def remove_from_folder(
    driver: Driver, install_id: str, folder: str, filenames: list[str], secrets: SecretStore | None = None
) -> None:
    if not filenames:
        return
    folder = check_folder_path(folder)
    if remote.is_remote(folder):
        target = remote.parse(folder)
        script = " && ".join(
            f"rclone deletefile {remote.quote(remote.path(target, filename=check_filename(n)))}"
            for n in filenames
        )
        with _rclone(driver, install_id, "backup-prune", target, secrets or SecretStore(), script) as name:
            _run(driver, name, "BACKUP_FOLDER_NOT_WRITABLE", timeout=300)
        return
    names = " ".join(f'"{FOLDER_TARGET}/{check_filename(n)}"' for n in filenames)
    with helper(
        driver,
        install_id,
        "backup-prune",
        command=("sh", "-c", f"rm -f {names}"),
        mounts=(Mount(folder, FOLDER_TARGET, bind=True),),
    ) as name:
        _run(driver, name, "BACKUP_FOLDER_NOT_WRITABLE", timeout=60)


def move_folder(
    driver: Driver,
    install_id: str,
    old: str,
    new: str,
    secrets: SecretStore | None = None,
    new_secrets: SecretStore | None = None,
) -> None:
    """Move every backup from one folder to another (V1-BACK-07), with the model files' copies. Across disks,
    mv copies then removes. When either is a bucket or an SFTP server, rclone moves them, only this
    installation's backups. ``new_secrets``: the new place's keys, when it has its own."""
    old, new = check_folder_path(old), check_folder_path(new)
    models = f"openprinthq-{install_id}-models"
    if remote.is_remote(old) or remote.is_remote(new):
        secrets = secrets or SecretStore()
        _move_remote(driver, install_id, old, new, secrets, new_secrets or secrets, models)
        return
    script = (
        f'for f in /old/*{EXTENSION}; do [ -f "$f" ] || continue; mv "$f" /new/ || exit 1; done; '
        f'if [ -d "/old/{models}" ]; then [ ! -e "/new/{models}" ] && mv "/old/{models}" /new/ || exit 1; fi'
    )
    with helper(
        driver,
        install_id,
        "backup-move",
        command=("sh", "-c", script),
        mounts=(Mount(old, "/old", bind=True), Mount(new, "/new", bind=True)),
    ) as name:
        _run(driver, name, "BACKUP_FOLDER_NOT_WRITABLE", timeout=MOVE_TIMEOUT)


def _move_remote(
    driver: Driver,
    install_id: str,
    old: str,
    new: str,
    secrets: SecretStore,
    new_secrets: SecretStore,
    models: str,
) -> None:
    env: dict[str, str] = {}
    mounts: list[Mount] = []
    script = ""
    ends = []
    folders = []
    for name, where, keys in (("OLD", old, secrets), ("NEW", new, new_secrets)):
        if remote.is_remote(where):
            target = remote.parse(where)
            env.update(remote.env(target, keys, name))
            script += remote.prelude(target, name)
            ends.append(remote.quote(remote.path(target, name)))
            folders.append(remote.quote(remote.path(target, name, models)))
        else:
            mounts.append(Mount(where, f"/{name.lower()}", bind=True))
            ends.append(f"/{name.lower()}")
            folders.append(f"/{name.lower()}/{models}")
    script += (
        f"rclone move --include {remote.quote('*' + EXTENSION)} --max-depth 1 {ends[0]} {ends[1]} && "
        # rclone's 3: no such folder, so there are no copies of the model files to move.
        f"{{ rclone move --delete-empty-src-dirs {folders[0]} {folders[1]}; s=$?; "
        '[ "$s" = 0 ] || [ "$s" = 3 ]; }'
    )
    with helper(
        driver, install_id, "backup-move", image=remote.RCLONE_IMAGE, command=("-c", script), env=env,
        mounts=tuple(mounts), entrypoint=("sh",),
    ) as name:  # fmt: skip
        _run(driver, name, "BACKUP_FOLDER_NOT_WRITABLE", timeout=MOVE_TIMEOUT)


# Keeping 7 daily and 4 weekly (decision 88)

NAME = re.compile(r"^artisanhub-(?P<id>.+)-(?P<when>\d{8}-\d{6})-(?P<tier>[a-z]+)-[0-9a-f]{6}\.ahbackup$")


def made_at(name: str, install_id: str) -> datetime | None:
    """When a backup of this installation was made, from its name; None for anything else."""
    match = NAME.match(name)
    if not match or match.group("id") != install_id:
        return None
    return datetime.strptime(match.group("when"), "%Y%m%d-%H%M%S").replace(tzinfo=UTC)


def to_remove(names: list[str], install_id: str, daily: int = 7, weekly: int = 4) -> list[str]:
    """The backups retention drops. Kept: the newest backup of each of the last ``daily`` days that have
    one, and the newest of each of the last ``weekly`` weeks. The hourly copies for a standby server are kept
    apart, the newest ``KEEP_HOURLY`` of them, so they never push a nightly backup out. Files of other
    installations, and anything not named as the installer names backups, are never touched."""
    everything = sorted(((made_at(n, install_id), n) for n in names if made_at(n, install_id)), reverse=True)
    copies = [n for _, n in everything if NAME.match(n)["tier"] == HOURLY]  # type: ignore[index]
    dated = [(when, n) for when, n in everything if n not in copies]
    keep: set[str] = set(copies[:KEEP_HOURLY])
    days: list[object] = []
    weeks: list[object] = []
    for when, name in dated:
        day = when.date()
        week = tuple(when.isocalendar())[:2]
        if day not in days and len(days) < daily:
            days.append(day)
            keep.add(name)
        if week not in weeks and len(weeks) < weekly:
            weeks.append(week)
            keep.add(name)
    return sorted(n for _, n in everything if n not in keep)


# Making a backup


def _dump(driver: Driver, plan: Plan, secrets: SecretStore, item: Item, scratch: Path, add: Callable) -> None:
    t = pg_target(plan, secrets, item.component)
    command = (
        "pg_dump", "--format=custom", "--no-owner", "--no-privileges", "--file=/tmp/out.pgdump",
        "--host", t.host, "--port", str(t.port), "--username", t.user, "--dbname", t.database,
    )  # fmt: skip
    with helper(
        driver,
        plan.install_id,
        "backup-dump",
        image=comp.POSTGRES_IMAGE,
        command=command,
        env={"PGPASSWORD": t.password, "PGCONNECT_TIMEOUT": "15"},
        network=network_name(plan),
    ) as name:
        _run(driver, name, "BACKUP_DUMP_FAILED")
        with tempfile.TemporaryFile(dir=scratch) as raw:
            driver.copy_from(name, "/tmp/out.pgdump", raw)
            raw.seek(0)
            with tarfile.open(fileobj=raw, mode="r:") as tar:
                member = next((m for m in tar.getmembers() if m.isfile()), None)
                handle = tar.extractfile(member) if member else None
                if handle is None:
                    raise InstallerError("BACKUP_DUMP_FAILED", "the dump is missing")
                add(handle)


def _mysql(script: str) -> tuple[str, ...]:
    """A MariaDB client command against the store's database, its password from the environment."""
    return ("sh", "-c", script)


def _dump_mysql(
    driver: Driver, plan: Plan, secrets: SecretStore, item: Item, scratch: Path, add: Callable
) -> None:
    """The store's database, dumped in one transaction so WordPress keeps running (V2-STORE-09)."""
    script = (
        f"mariadb-dump --host={comp.STORE_DB_HOST} --user={comp.STORE_DB_USER} --single-transaction "
        f"--routines --skip-ssl {comp.STORE_DB_NAME} > /tmp/out.sql"
    )
    with helper(
        driver,
        plan.install_id,
        "backup-dump",
        image=comp.STORE_DB_IMAGE,
        command=_mysql(script),
        env={"MYSQL_PWD": secrets.get(comp.STORE_DB_PASSWORD)},
        network=network_name(plan),
    ) as name:
        _run(driver, name, "BACKUP_DUMP_FAILED")
        with tempfile.TemporaryFile(dir=scratch) as raw:
            driver.copy_from(name, "/tmp/out.sql", raw)
            raw.seek(0)
            with tarfile.open(fileobj=raw, mode="r:") as tar:
                member = next((m for m in tar.getmembers() if m.isfile()), None)
                handle = tar.extractfile(member) if member else None
                if handle is None:
                    raise InstallerError("BACKUP_DUMP_FAILED", "the store's dump is missing")
                add(handle)


def _service_names(plan: Plan, component: str, secrets: SecretStore) -> list[str]:
    stack = desired_stack(plan, comp.CATALOGUE, secrets, scope=frozenset({component}))
    return [c.name for c in stack.containers]


# Copies Spoolman's volume while Spoolman runs: its files as they are, and its SQLite database through
# SQLite's own backup, which gives a whole one whatever is being written.
_LIVE_COPY = """
import os, shutil, sqlite3
for folder, _, files in os.walk("/v"):
    copied = "/tmp/copy" + folder
    os.makedirs(copied, exist_ok=True)
    pairs = [(folder, copied)]
    for name in files:
        source, target = os.path.join(folder, name), os.path.join(copied, name)
        if name.endswith((".db-wal", ".db-shm", ".db-journal")):
            continue
        try:
            if name.endswith(".db"):
                a, b = sqlite3.connect(source, timeout=30), sqlite3.connect(target)
                a.backup(b)
                a.close(), b.close()
            else:
                shutil.copyfile(source, target)
        except FileNotFoundError:
            continue
        pairs.append((source, target))
    for source, target in pairs:
        was = os.stat(source)
        os.chown(target, was.st_uid, was.st_gid)
        os.chmod(target, was.st_mode & 0o777)
"""


def _live_spoolman(
    driver: Driver, plan: Plan, secrets: SecretStore, item: Item, scratch: Path, add: Callable
) -> None:
    """Spoolman's data without stopping it, for the copy made every hour."""
    with helper(
        driver,
        plan.install_id,
        "backup-live",
        image=comp.SPOOLMAN_IMAGE,
        command=("-c", _LIVE_COPY),
        mounts=(Mount(volume_name(plan, item), "/v"),),
        entrypoint=("python",),
        user="0",
    ) as name, tempfile.TemporaryFile(dir=scratch) as raw:  # fmt: skip
        _run(driver, name, "BACKUP_DUMP_FAILED")
        driver.copy_from(name, "/tmp/copy/v", archive.Steady(raw))  # type: ignore[arg-type]
        raw.seek(0)
        add(raw)


def _volume(
    driver: Driver, plan: Plan, secrets: SecretStore, item: Item, scratch: Path, add: Callable
) -> None:
    # Spoolman keeps a SQLite file, which is only safe to copy while Spoolman is stopped.
    pause = []
    if item.component == "spoolman":
        for name in _service_names(plan, "spoolman", secrets):
            state = driver.inspect(name)
            if state is not None and state.running:
                driver.stop(name)
                pause.append(name)
    try:
        with helper(
            driver,
            plan.install_id,
            "backup-volume",
            mounts=(Mount(volume_name(plan, item), "/v", read_only=True),),
        ) as name, tempfile.TemporaryFile(dir=scratch) as raw:  # fmt: skip
            driver.copy_from(name, "/v", archive.Steady(raw))  # type: ignore[arg-type]
            raw.seek(0)
            add(raw)
    finally:
        for name in pause:
            driver.start(name)


def items_here(driver: Driver, plan: Plan, tier: str) -> list[Item]:
    """``items`` for this machine as it is now, with the desktops and shared folders people have on it."""
    homes: tuple[str, ...] = ()
    shares: tuple[str, ...] = ()
    shared_config = True
    apps: list[tuple[str, str]] = []
    if tier == "full":
        from manager import desktops

        present = {v.name for v in driver.list_volumes(install_labels(plan.install_id))}
        if comp.per_person(plan):
            homes = tuple(desktops.homes(plan, driver))
            shares = tuple(desktops.share_volumes(plan, driver))
            shared_config = desktops.shared_config_volume(plan) in present
        for app in comp.installed_apps(plan):
            if app.id == "orcaslicer":
                continue
            volumes = ["config", *(f"home-{uid}" for uid in desktops.homes(plan, driver, app))]
            apps += [(app.id, v) for v in volumes if f"{prefix(plan)}-{app.id}-{v}" in present]
    return items(plan, tier, homes, shared_config, shares, tuple(apps))


def room_needed(driver: Driver, plan: Plan, tier: str, remote_place: bool, last: int = 0) -> int:
    """How much free space making a backup takes on this machine's own disk for a while (V1-BACK-10): the
    file itself, a volume's copy plain and encrypted beside it, and the file once more on its way to a bucket
    or a server. ``last``: the size of the last one, which stands for the databases too."""
    here = {v.name for v in driver.list_volumes(install_labels(plan.install_id))}
    names = [volume_name(plan, i) for i in items_here(driver, plan, tier) if i.kind == "volume"]
    mounts = tuple(
        Mount(name, f"/v/{n}", read_only=True) for n, name in enumerate(n for n in names if n in here)
    )
    sizes = [0]
    if mounts:
        with helper(
            driver, plan.install_id, "backup-room", command=("sh", "-c", "du -sk /v/*"), mounts=mounts
        ) as name:
            _run(driver, name, "BACKUP_DUMP_FAILED", timeout=900)
            words = (line.split() for line in driver.logs(name, tail=1000).splitlines())
            sizes += [int(w[0]) * 1024 for w in words if w and w[0].isdigit()]
    whole = max(sum(sizes), last)
    return whole + max(2 * max(sizes), whole if remote_place else 0) + 1000**3


def backup_filename(install_id: str, tier: str, when: datetime) -> str:
    """Sorts by time; the random end keeps two backups in the same second apart."""
    return f"artisanhub-{install_id}-{when.strftime('%Y%m%d-%H%M%S')}-{tier}-{token_hex(3)}{EXTENSION}"


@dataclass
class BackupResult:
    name: str
    size: int
    tier: str
    created: str
    members: list[dict[str, Any]] = field(default_factory=list)


def create_backup(
    driver: Driver,
    plan: Plan,
    secrets: SecretStore,
    interview: dict[str, Any],
    folder: str,
    scratch: Path,
    tier: str = "full",
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    release: dict[str, Any] | None = None,
    hourly: bool = False,
) -> BackupResult:
    """``release``: what installer made it, for a standby server to follow. ``hourly``: a copy of the
    databases for a standby server, named so and made without stopping anything."""
    if not secrets.has(BACKUP_KEY) or not secrets.has(BACKUP_SALT):
        raise InstallerError("BACKUP_NOT_SET_UP")
    key = base64.b64decode(secrets.get(BACKUP_KEY))
    salt = base64.b64decode(secrets.get(BACKUP_SALT))
    when = clock()
    filename = backup_filename(plan.install_id, HOURLY if hourly else tier, when)
    scratch.mkdir(parents=True, exist_ok=True)
    local = scratch / filename
    writer = archive.Writer(local, key, salt, scratch / "members")
    try:
        writer.add_plain(archive.PLAN, dump_plan(plan).encode("utf-8"))
        writer.add_encrypted(
            "secrets.json", io.BytesIO(json.dumps(secrets.to_dict()).encode()), kind="secrets"
        )
        writer.add_encrypted("interview.json", io.BytesIO(json.dumps(interview).encode()), kind="interview")
        writer.add_encrypted("release.json", io.BytesIO(json.dumps(release or {}).encode()), kind="release")
        for item in items_here(driver, plan, tier):
            about = {"kind": item.kind, "component": item.component, "volume": item.volume}

            def add(source: BinaryIO, item: Item = item, about: dict = about) -> None:
                writer.add_encrypted(item.name, source, **about)

            collect = {"postgres": _dump, "mysql": _dump_mysql}.get(item.kind, _volume)
            if hourly and item.component == "spoolman":
                collect = _live_spoolman
            collect(driver, plan, secrets, item, scratch, add)
        writer.close(
            {
                "tier": tier,
                "install_id": plan.install_id,
                "created": when.isoformat(),
                "hostnames": dict(plan.hostnames),
            }
        )
    except BaseException:
        writer.abort()
        raise
    try:
        size = local.stat().st_size
        write_to_folder(driver, plan.install_id, folder, local, filename, secrets)
    finally:
        local.unlink(missing_ok=True)
    return BackupResult(name=filename, size=size, tier=tier, created=when.isoformat(), members=writer.members)


# Restoring


@dataclass
class Opened:
    """A backup that has passed every check, decrypted into a staging folder on the manager's volume."""

    manifest: dict[str, Any]
    plan: Plan
    secrets: SecretStore
    interview: dict[str, Any]
    data: dict[str, Path]
    members: list[dict[str, Any]]
    staging: Path
    # The installer build that made it: its number, version and image.
    release: dict[str, Any] = field(default_factory=dict)

    def item(self, component: str, kind: str, volume: str = "") -> Path | None:
        for member in self.members:
            if (member.get("component"), member.get("kind"), member.get("volume", "")) == (
                component,
                kind,
                volume,
            ):
                return self.data.get(member["name"])
        return None


def open_backup(path: Path, passphrase: str, staging: Path, key: bytes | None = None) -> Opened:
    reader = archive.Reader(path, passphrase, key)
    try:
        plan = load_plan(reader.plain(archive.PLAN))
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        secrets = SecretStore(json.loads(reader.decrypt("secrets.json")))
        interview = json.loads(reader.decrypt("interview.json"))
        release = json.loads(reader.decrypt("release.json")) if "release.json" in reader.names() else {}
        data: dict[str, Path] = {}
        members = [
            m for m in reader.manifest.get("members", []) if m.get("kind") in ("postgres", "mysql", "volume")
        ]
        for member in members:
            target = staging / member["name"].replace("/", "_")
            with target.open("wb") as out:
                reader.decrypt_to(member["name"], out)
            data[member["name"]] = target
    except (ValueError, KeyError, TypeError) as exc:
        raise InstallerError("BACKUP_CORRUPT", type(exc).__name__) from None
    finally:
        reader.close()
    if plan.install_id != reader.manifest.get("install_id"):
        raise InstallerError("BACKUP_CORRUPT", "the plan belongs to another installation")
    return Opened(reader.manifest, plan, secrets, interview, data, members, staging, release)


def combine(full: Opened, newer: Opened, staging: Path) -> Opened:
    """The files of a full backup with the databases of a newer copy, and that copy's plan, secrets and
    settings (manager.standby). What was removed from the installation since the full backup stays away."""
    if full.plan.install_id != newer.plan.install_id:
        raise InstallerError("BACKUP_CORRUPT", "the two belong to different installations")
    here = {m["name"] for m in newer.members}
    managed = {*newer.plan.managed(), "hub", "share"}
    old = [m for m in full.members if m["name"] not in here and m.get("component") in managed]
    data = {m["name"]: full.data[m["name"]] for m in old} | newer.data
    return Opened(
        newer.manifest, newer.plan, newer.secrets, newer.interview, data, old + newer.members, staging,
        newer.release,
    )  # fmt: skip


def _rewrite_url(url: str, mapping: dict[str, str]) -> str:
    parts = urlsplit(url)
    host = parts.hostname
    if host is None or host not in mapping:
        return url
    netloc = mapping[host] + (f":{parts.port}" if parts.port else "")
    if parts.username:
        netloc = f"{parts.username}@{netloc}"
    return urlunsplit(parts._replace(netloc=netloc))


def hostname_changes(plan: Plan, wanted: dict[str, str]) -> dict[str, str]:
    """Old hostname to new, from the roles the user changed. Unchanged roles are left out."""
    mapping = {}
    for role, new in (wanted or {}).items():
        if role not in plan.hostnames:
            raise InstallerError("RESTORE_UNKNOWN_ROLE", role)
        new = (new or "").strip().lower().rstrip(".")
        if not new:
            continue
        if not valid_hostname(new):
            raise InstallerError("RESTORE_HOSTNAME_INVALID", new)
        if plan.hostnames[role] != new:
            mapping[plan.hostnames[role]] = new
    if len(set(mapping.values())) != len(mapping) or set(mapping.values()) & (
        set(plan.hostnames.values()) - set(mapping)
    ):
        raise InstallerError("RESTORE_HOSTNAME_INVALID", "two roles cannot share a hostname")
    return mapping


def rewrite_plan(plan: Plan, mapping: dict[str, str], rerun: set[str]) -> Plan:
    if not mapping:
        return plan
    hostnames = {role: mapping.get(host, host) for role, host in plan.hostnames.items()}
    components = {
        name: c.model_copy(update={"url": _rewrite_url(c.url, mapping)}) if c.url else c
        for name, c in plan.components.items()
    }
    verifications = {
        step_id: Verification(status=StepStatus.PENDING) if step_id in rerun else record
        for step_id, record in plan.verifications.items()
    }
    return plan.model_copy(
        update={"hostnames": hostnames, "components": components, "verifications": verifications}
    )


def restore_volumes(driver: Driver, plan: Plan, opened: Opened) -> list[str]:
    """Fill the data volumes from the backup, before anything that uses them starts."""
    labels = install_labels(plan.install_id)
    restored = []
    for member in opened.members:
        if member.get("kind") != "volume":
            continue
        item = Item(member["name"], "volume", member["component"], member.get("volume", ""))
        volume = volume_name(plan, item)
        driver.create_volume(volume, labels)
        with helper(driver, plan.install_id, "restore-volume", mounts=(Mount(volume, "/v"),)) as name:
            with opened.data[member["name"]].open("rb") as source:
                driver.copy_to(name, "/", source)
        restored.append(volume)
    return restored


class Restorer:
    """Loads the database dumps during a restore's apply, into the stack's Postgres once its databases exist,
    before anything that uses them first starts. Each load is recorded, so a resumed apply does not load
    twice."""

    # What to do about the model files (manager.library.plan_restore); None: leave the library alone.
    from_copies: dict[str, Any] | None = None

    def __init__(self, opened: Opened, record: Path, from_copies: dict[str, Any] | None = None) -> None:
        self.opened = opened
        self.record = record
        self.from_copies = from_copies

    def describe(self) -> dict[str, Any]:
        """What a resumed manager needs to carry on: the dumps' places, never the secrets."""
        return {
            "members": self.opened.members,
            "data": {k: str(v) for k, v in self.opened.data.items()},
            "staging": str(self.opened.staging),
            "models": self.from_copies,
        }

    @classmethod
    def load(cls, saved: dict[str, Any], record: Path) -> "Restorer":
        data = {k: Path(v) for k, v in saved["data"].items()}
        opened = Opened({}, None, SecretStore(), {}, data, saved["members"], Path(saved["staging"]))  # type: ignore[arg-type]
        return cls(opened, record, saved.get("models"))

    def _done(self) -> set[str]:
        try:
            return set(json.loads(self.record.read_text()))
        except (OSError, ValueError):
            return set()

    def _mark(self, what: str) -> None:
        self.record.write_text(json.dumps(sorted(self._done() | {what})))

    def has(self, component: str) -> bool:
        return self.opened.item(component, "postgres") is not None

    def _empty(self, env: Any, t: PgTarget) -> None:
        connect = env.pg
        if connect is None:
            from manager.pg import connect
        conn = connect(
            host=t.host, port=t.port, user=t.user, password=t.password, database=t.database, timeout=5
        )
        try:
            rows = conn.run("SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")
        finally:
            conn.close()
        if rows and rows[0][0]:
            raise InstallerError("RESTORE_DATABASE_NOT_EMPTY", f"{t.database} on {t.host}")

    def _load(self, plan: Plan, env: Any, component: str) -> None:
        dump = self.opened.item(component, "postgres")
        if dump is None or component in self._done():
            return
        t = pg_target(plan, env.secrets, component)
        self._empty(env, t)
        command = (
            "pg_restore", "--no-owner", "--no-privileges", "--exit-on-error", "--single-transaction",
            "--host", t.host, "--port", str(t.port), "--username", t.user, "--dbname", t.database,
            "/tmp/in.pgdump",
        )  # fmt: skip
        with helper(
            env.driver,
            plan.install_id,
            "restore-db",
            image=comp.POSTGRES_IMAGE,
            command=command,
            env={"PGPASSWORD": t.password, "PGCONNECT_TIMEOUT": "15"},
            network=network_name(plan),
        ) as name:
            env.driver.copy_to(name, "/tmp", archive.TarWrap(dump, "in.pgdump"))
            _run(env.driver, name, "RESTORE_DATABASE_FAILED")
        self._mark(component)

    def database(self, plan: Plan, env: Any) -> None:
        self._load(plan, env, "database")

    def databases(self, plan: Plan, env: Any) -> None:
        """Every Postgres dump the backup holds: the hub's, the logins' (Authelia's and LLDAP's) and the
        farm's two."""
        for component in ("database", "auth", "directory", "openprinthq", OPHQ_ENGINE):
            if component in ("openprinthq", OPHQ_ENGINE) and comp.ophq_mode(plan) is not Mode.MANAGED:
                continue
            self._load(plan, env, component)

    def models(self, plan: Plan, env: Any) -> None:
        """The model files, before the hub first starts, from the copy that goes with this backup."""
        found = self.from_copies
        if not found or "models" in self._done():
            return
        from manager import library

        size = f"{found['size'] / 1e9:.1f} GB" if found.get("size") else "them"

        def progress(done: float) -> None:
            env.report(done, f"Bringing back the model files: {done:.0%} of {size}")

        env.report(0.0, f"Bringing back the model files, {size}")
        library.restore(
            env.driver, plan.install_id, found["folder"], env.secrets, found["copy"], found["how"], progress
        )
        self._mark("models")

    def store_db(self, plan: Plan, env: Any) -> None:
        """Start the store's MariaDB alone and load its dump, before WordPress first starts. Its files came
        back with the other volumes (V2-STORE-09)."""
        from manager.apply.runner import _wait

        dump = self.opened.item("store", "mysql")
        if dump is None or "store" in self._done():
            return
        stack = desired_stack(plan, comp.CATALOGUE, env.secrets, scope=frozenset({"store"}))
        spec = next(c for c in stack.containers if c.name.endswith(f"-store-{comp.STORE_DB_HOST}"))
        state = env.driver.inspect(spec.name)
        if state is None:
            for volume in stack.volumes:
                env.driver.create_volume(volume, install_labels(plan.install_id))
            env.driver.create_container(spec)
        if state is None or not state.running:
            env.driver.start(spec.name)
        password = {"MYSQL_PWD": env.secrets.get(comp.STORE_DB_PASSWORD)}
        client = (
            f"mariadb --host={comp.STORE_DB_HOST} --user={comp.STORE_DB_USER} --skip-ssl {comp.STORE_DB_NAME}"
        )

        def ready() -> None:
            # Answers once MariaDB has made the store's database and user; a database with tables is not
            # loaded over.
            count = "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE()"
            script = f'test "$({client} --batch --skip-column-names -e "{count}")" = 0'
            with helper(
                env.driver,
                plan.install_id,
                "restore-db",
                image=comp.STORE_DB_IMAGE,
                command=_mysql(script),
                env=password,
                network=network_name(plan),
            ) as name:
                env.driver.start(name)
                if env.driver.wait(name, timeout=60) != 0:
                    raise InstallerError("STORE_NOT_READY", "the store's database is not empty or not ready")

        _wait(env, "the store's database", ready)
        with helper(
            env.driver,
            plan.install_id,
            "restore-db",
            image=comp.STORE_DB_IMAGE,
            command=_mysql(f"{client} < /tmp/in.sql"),
            env=password,
            network=network_name(plan),
        ) as name:
            env.driver.copy_to(name, "/tmp", archive.TarWrap(dump, "in.sql"))
            _run(env.driver, name, "RESTORE_DATABASE_FAILED")
        self._mark("store")

    def _start_db_alone(self, plan: Plan, env: Any, component: str, suffix: str, what: str) -> None:
        from manager.apply.runner import _wait

        stack = desired_stack(plan, comp.CATALOGUE, env.secrets, scope=frozenset({component}))
        spec = next(c for c in stack.containers if c.name.endswith(suffix))
        state = env.driver.inspect(spec.name)
        if state is None:
            for volume in stack.volumes:
                env.driver.create_volume(volume, install_labels(plan.install_id))
            env.driver.create_container(spec)
        if state is None or not state.running:
            env.driver.start(spec.name)
        t = pg_target(plan, env.secrets, component)
        connect = env.pg
        if connect is None:
            from manager.pg import connect

        def ready() -> None:
            conn = connect(
                host=t.host, port=t.port, user=t.user, password=t.password, database=t.database, timeout=5
            )
            try:
                conn.run("SELECT 1")
            finally:
                conn.close()

        _wait(env, what, ready)

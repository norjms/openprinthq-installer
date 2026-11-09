"""Backup and restore (decisions 36 to 38).

A backup keeps three layers apart: the plan (portable, safe to reuse), the secrets (encrypted with the
passphrase set at install), and the data. v0 implements the config-only data tier; the databases and full
tiers come later. Reading a backup checks everything, including the passphrase, before anything on the
host is touched, so a failed restore changes nothing.

Restore asks what changed. A new hostname is rewritten everywhere in the plan, and every verification
step that depends on the hostname is marked to run again.
"""

import base64
import io
import json
import os
import tarfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit, urlunsplit

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from manager.apply.engine import ApplyResult, Catalogue, apply_plan
from manager.driver.base import Driver
from manager.errors import InstallerError
from manager.plan import Plan, StepStatus, Verification, dump_plan, load_plan, valid_hostname
from manager.secrets import SecretStore
from manager.steps.base import Step

FORMAT = 1
TIERS = ("config", "databases", "full")
CONFIG_PREFIX = "data/config/"
_SCRYPT = {"n": 2**15, "r": 8, "p": 1}


def _key(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    raw = Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(passphrase.encode("utf-8"))
    return base64.urlsafe_b64encode(raw)


def _add(tar: tarfile.TarFile, name: str, payload: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(payload)
    info.mtime = 0
    info.mode = 0o600
    tar.addfile(info, io.BytesIO(payload))


def create_backup(
    plan: Plan,
    secrets: SecretStore,
    passphrase: str,
    config_dir: Path | None = None,
    tier: str = "config",
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> bytes:
    if tier != "config":
        raise InstallerError("BACKUP_TIER_UNSUPPORTED", tier)
    if not passphrase:
        raise InstallerError("BACKUP_BAD_PASSPHRASE", "a passphrase is required")
    salt = os.urandom(16)
    token = Fernet(_key(passphrase, salt, **_SCRYPT)).encrypt(json.dumps(secrets.to_dict()).encode("utf-8"))
    manifest = {
        "format": FORMAT,
        "tier": tier,
        "install_id": plan.install_id,
        "created": clock().isoformat(),
        "kdf": {"name": "scrypt", "salt": base64.b64encode(salt).decode("ascii"), **_SCRYPT},
    }
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        _add(tar, "manifest.json", json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8"))
        _add(tar, "plan.json", dump_plan(plan).encode("utf-8"))
        _add(tar, "secrets.enc", token)
        if config_dir is not None and config_dir.is_dir():
            for path in sorted(p for p in config_dir.rglob("*") if p.is_file()):
                _add(tar, CONFIG_PREFIX + path.relative_to(config_dir).as_posix(), path.read_bytes())
    return buffer.getvalue()


@dataclass(frozen=True)
class Backup:
    manifest: dict
    plan: Plan
    secrets: SecretStore
    config_files: dict[str, bytes] = field(default_factory=dict)


def _safe_config_name(name: str) -> str | None:
    if not name.startswith(CONFIG_PREFIX):
        return None
    relative = PurePosixPath(name[len(CONFIG_PREFIX) :])
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise InstallerError("BACKUP_CORRUPT", f"unsafe path in backup: {name}")
    return relative.as_posix()


def read_backup(blob: bytes, passphrase: str) -> Backup:
    members: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            for info in tar.getmembers():
                if not info.isfile():
                    raise InstallerError("BACKUP_CORRUPT", f"unexpected entry {info.name}")
                handle = tar.extractfile(info)
                members[info.name] = handle.read() if handle else b""
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise InstallerError("BACKUP_CORRUPT", str(exc)) from exc
    for required in ("manifest.json", "plan.json", "secrets.enc"):
        if required not in members:
            raise InstallerError("BACKUP_CORRUPT", f"missing {required}")
    try:
        manifest = json.loads(members["manifest.json"])
        kdf = manifest["kdf"]
        salt = base64.b64decode(kdf["salt"])
    except (ValueError, KeyError, TypeError) as exc:
        raise InstallerError("BACKUP_CORRUPT", f"bad manifest: {exc}") from exc
    if manifest.get("format") != FORMAT:
        raise InstallerError("BACKUP_FORMAT_UNSUPPORTED", f"format {manifest.get('format')!r}")
    try:
        key = _key(passphrase, salt, kdf["n"], kdf["r"], kdf["p"])
        secrets = json.loads(Fernet(key).decrypt(members["secrets.enc"]))
    except InvalidToken:
        raise InstallerError("BACKUP_BAD_PASSPHRASE") from None
    except (ValueError, KeyError, TypeError) as exc:
        raise InstallerError("BACKUP_CORRUPT", f"bad secrets layer: {exc}") from exc
    plan = load_plan(members["plan.json"])
    config_files = {}
    for name, payload in members.items():
        relative = _safe_config_name(name)
        if relative is not None:
            config_files[relative] = payload
    return Backup(manifest=manifest, plan=plan, secrets=SecretStore(secrets), config_files=config_files)


@dataclass(frozen=True)
class RestoreChanges:
    """What changed since the backup was taken. Only hostnames for now (decision 38)."""

    hostnames: dict[str, str] = field(default_factory=dict)


def _rewrite_url(url: str, mapping: dict[str, str]) -> str:
    parts = urlsplit(url)
    host = parts.hostname
    if host is None or host not in mapping:
        return url
    netloc = mapping[host] + (f":{parts.port}" if parts.port else "")
    if parts.username:
        netloc = f"{parts.username}@{netloc}"
    return urlunsplit(parts._replace(netloc=netloc))


def plan_for_restore(plan: Plan, changes: RestoreChanges, steps: dict[str, Step]) -> Plan:
    mapping: dict[str, str] = {}
    hostnames = dict(plan.hostnames)
    for role, new in changes.hostnames.items():
        if role not in hostnames:
            raise InstallerError("RESTORE_UNKNOWN_ROLE", role)
        new = new.strip().lower()
        if not valid_hostname(new):
            raise InstallerError("RESTORE_HOSTNAME_INVALID", new)
        if hostnames[role] != new:
            mapping[hostnames[role]] = new
            hostnames[role] = new
    if not mapping:
        return plan
    components = {
        name: comp.model_copy(update={"url": _rewrite_url(comp.url, mapping)}) if comp.url else comp
        for name, comp in plan.components.items()
    }
    verifications = {}
    for step_id, record in plan.verifications.items():
        known = steps.get(step_id)
        # Unknown steps are re-run too: when in doubt, verify again rather than trust a stale pass.
        if known is None or "hostname" in known.rerun_on:
            verifications[step_id] = Verification(status=StepStatus.PENDING)
        else:
            verifications[step_id] = record
    return plan.model_copy(
        update={"hostnames": hostnames, "components": components, "verifications": verifications}
    )


@dataclass(frozen=True)
class RestoreResult:
    plan: Plan
    secrets: SecretStore
    apply: ApplyResult
    rerun: tuple[str, ...]


def restore(
    blob: bytes,
    passphrase: str,
    changes: RestoreChanges,
    driver: Driver,
    catalogue: Catalogue,
    steps: dict[str, Step],
    config_dir: Path | None = None,
) -> RestoreResult:
    backup = read_backup(blob, passphrase)  # every check happens before anything is changed
    plan = plan_for_restore(backup.plan, changes, steps)
    if config_dir is not None:
        for relative, payload in sorted(backup.config_files.items()):
            target = config_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
    applied = apply_plan(plan, driver, catalogue)
    rerun = tuple(sorted(k for k, v in plan.verifications.items() if v.status is StepStatus.PENDING))
    return RestoreResult(plan=plan, secrets=backup.secrets, apply=applied, rerun=rerun)

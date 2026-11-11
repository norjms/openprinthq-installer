"""What the manager keeps in its data volume (V1-MGR-02, V1-MGR-03).

Three files, each written atomically (a temporary file, flushed to disk, then renamed over the old one), so
a crash or a pulled plug leaves either the old file or the new one, never half of one:

- ``interview.json``: the interview's progress and, once the answers are complete, the plan.
- ``apply.json``: the apply journal, so an apply interrupted by a restart resumes where it stopped.
- ``secrets.json``: the secret store, readable only by the manager's own user (mode 0600).

Secrets never go in the first two. The plan holds references of the form ``secret:<id>``.
"""

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from manager.errors import InstallerError
from manager.secrets import SecretStore

INTERVIEW_FILE = "interview.json"
APPLY_FILE = "apply.json"
SECRETS_FILE = "secrets.json"
BACKUP_FILE = "backup.json"
LICENSE_FILE = "license.json"
SECRETS_MODE = 0o600


def write_atomic(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        # The mode is set before anything is written, so a secret is never readable by others, even briefly.
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


class StateStore:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)

    def _path(self, name: str) -> Path:
        return self.data_dir / name

    def _read_json(self, name: str) -> dict[str, Any] | None:
        path = self._path(name)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InstallerError("STATE_UNREADABLE", f"{name}: {exc}") from exc
        if not isinstance(data, dict):
            raise InstallerError("STATE_UNREADABLE", f"{name}: not a JSON object")
        return data

    def _write_json(self, name: str, data: dict[str, Any], mode: int = 0o644) -> None:
        text = json.dumps(data, indent=2, sort_keys=True) + "\n"
        try:
            write_atomic(self._path(name), text, mode)
        except OSError as exc:
            raise InstallerError("STATE_NOT_WRITABLE", f"{name}: {exc}") from exc

    # Interview and plan
    def load_interview(self) -> dict[str, Any] | None:
        return self._read_json(INTERVIEW_FILE)

    def save_interview(self, data: dict[str, Any]) -> None:
        self._write_json(INTERVIEW_FILE, data)

    # Apply journal
    def load_apply(self) -> dict[str, Any] | None:
        return self._read_json(APPLY_FILE)

    def save_apply(self, data: dict[str, Any]) -> None:
        self._write_json(APPLY_FILE, data)

    # The license agreement accepted for this installation, if any (B9)
    def load_license(self) -> dict[str, Any] | None:
        return self._read_json(LICENSE_FILE)

    def save_license(self, data: dict[str, Any]) -> None:
        self._write_json(LICENSE_FILE, data)

    # Backups
    def load_backup(self) -> dict[str, Any]:
        """The backup journal: the one running, the last one and the last that worked."""
        return self._read_json(BACKUP_FILE) or {}

    def save_backup(self, data: dict[str, Any]) -> None:
        self._write_json(BACKUP_FILE, data)

    # Secrets
    def load_secrets(self) -> SecretStore:
        path = self._path(SECRETS_FILE)
        if path.exists() and path.stat().st_mode & 0o077:
            # Someone loosened the permissions. Tighten them rather than carry on with readable secrets.
            path.chmod(SECRETS_MODE)
        data = self._read_json(SECRETS_FILE) or {}
        return SecretStore({str(k): str(v) for k, v in data.items()})

    def save_secrets(self, store: SecretStore) -> None:
        self._write_json(SECRETS_FILE, store.to_dict(), SECRETS_MODE)

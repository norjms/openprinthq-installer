"""Backups somewhere other than a folder on this machine (round 29): an S3-compatible bucket, or an SFTP
server.

A backup target is written as one string, kept where the folder was (the backup step's output):

- a folder on this machine: ``/srv/artisanhub-backups``;
- an S3-compatible bucket: ``s3://bucket/folder``, with ``?endpoint=https://...&region=...`` for a provider
  other than Amazon (Backblaze B2, Wasabi, Cloudflare R2, MinIO and the like);
- an SFTP server: ``sftp://user@host:22/path``.

The credentials are never in that string: they are secrets of the backup step (an S3 access key and secret
key, or an SFTP password), kept in the secret store like the others.

Every transfer runs in a short-lived rclone container, configured only through its environment, so nothing
is written to disk but the backup itself, and the manager needs no client of its own. A backup is encrypted
before it leaves the machine (manager.archive), so the target only ever holds ciphertext.
"""

import json
import posixpath
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from manager.components import RCLONE_IMAGE  # noqa: E402,F401 - pinned with the others
from manager.errors import InstallerError
from manager.secrets import SecretStore

S3_ACCESS_KEY = "secret:backup.setup.access_key"
S3_SECRET_KEY = "secret:backup.setup.secret_key"
SFTP_PASSWORD = "secret:backup.setup.password"

_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_HOST = re.compile(r"^[A-Za-z0-9.-]+$")
_USER = re.compile(r"^[A-Za-z0-9._-]+$")
_SAFE_PATH = re.compile(r"^[A-Za-z0-9._/ -]*$")


@dataclass(frozen=True)
class Remote:
    kind: str  # "s3" or "sftp"
    path: str  # s3: bucket/folder; sftp: the folder on the server
    host: str = ""  # sftp
    port: int = 22  # sftp
    user: str = ""  # sftp
    endpoint: str = ""  # s3, empty for Amazon
    region: str = ""  # s3

    def display(self) -> str:
        if self.kind == "s3":
            where = f" at {self.endpoint}" if self.endpoint else ""
            return f"s3://{self.path}{where}"
        return f"sftp://{self.user}@{self.host}:{self.port}{self.path}"


def is_remote(target: str) -> bool:
    return (target or "").strip().lower().startswith(("s3://", "sftp://"))


def parse(target: str) -> Remote:
    """The target, checked; BACKUP_FOLDER_INVALID with what is wrong otherwise."""
    text = (target or "").strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        raise InstallerError("BACKUP_FOLDER_INVALID", text) from None
    scheme = parts.scheme.lower()
    if ".." in unquote(parts.path).split("/"):
        raise InstallerError("BACKUP_FOLDER_INVALID", f"{text}: no .. in the folder")
    if scheme == "s3":
        bucket = parts.netloc
        folder = posixpath.normpath(unquote(parts.path)).strip("/") if parts.path.strip("/") else ""
        if not _BUCKET.match(bucket) or ".." in folder.split("/") or not _SAFE_PATH.match(folder):
            raise InstallerError("BACKUP_FOLDER_INVALID", f"{text}: a bucket name, then a folder in it")
        query = {k: v[-1] for k, v in parse_qs(parts.query).items()}
        endpoint = query.pop("endpoint", "").rstrip("/")
        region = query.pop("region", "")
        if query:
            raise InstallerError("BACKUP_FOLDER_INVALID", f"{text}: only endpoint and region may follow")
        if endpoint and not re.match(r"^https?://[A-Za-z0-9.-]+(:\d+)?$", endpoint):
            raise InstallerError("BACKUP_FOLDER_INVALID", f"{endpoint}: the endpoint is an http(s) address")
        if region and not re.match(r"^[a-z0-9-]+$", region):
            raise InstallerError("BACKUP_FOLDER_INVALID", f"{region}: not a region")
        return Remote("s3", f"{bucket}/{folder}".rstrip("/"), endpoint=endpoint, region=region)
    if scheme == "sftp":
        host = parts.hostname or ""
        user = unquote(parts.username or "")
        try:
            port = parts.port or 22
        except ValueError:
            raise InstallerError("BACKUP_FOLDER_INVALID", f"{text}: not a port") from None
        path = posixpath.normpath(unquote(parts.path)) if parts.path not in ("", "/") else "/"
        if parts.password or not _HOST.match(host) or not _USER.match(user):
            raise InstallerError(
                "BACKUP_FOLDER_INVALID", f"{text}: sftp://user@host:port/folder, no password"
            )
        if not path.startswith("/") or ".." in path.split("/") or not _SAFE_PATH.match(path) or parts.query:
            raise InstallerError("BACKUP_FOLDER_INVALID", f"{text}: a folder such as /backups/openprinthq")
        return Remote("sftp", path, host=host, port=port, user=user)
    raise InstallerError("BACKUP_FOLDER_INVALID", text)


def needs(remote: Remote) -> tuple[str, ...]:
    """The secrets this target needs."""
    return (S3_ACCESS_KEY, S3_SECRET_KEY) if remote.kind == "s3" else (SFTP_PASSWORD,)


def env(remote: Remote, secrets: SecretStore, name: str = "TARGET") -> dict[str, str]:
    """rclone's configuration of this target, as environment variables of the helper container. The SFTP
    password goes in as AHI_<name>_PASSWORD and is obscured by rclone itself in the container (rclone wants it
    obscured, and only rclone should say how)."""
    for ref in needs(remote):
        if not secrets.has(ref):
            raise InstallerError("BACKUP_NOT_SET_UP", f"no {ref.rsplit('.', 1)[-1].replace('_', ' ')}")
    p = f"RCLONE_CONFIG_{name}_"
    if remote.kind == "s3":
        out = {
            p + "TYPE": "s3",
            p + "PROVIDER": "Other" if remote.endpoint else "AWS",
            p + "ACCESS_KEY_ID": secrets.get(S3_ACCESS_KEY),
            p + "SECRET_ACCESS_KEY": secrets.get(S3_SECRET_KEY),
            # Backups only ever add and remove their own files: no right to make buckets is needed.
            p + "NO_CHECK_BUCKET": "true",
        }
        if remote.endpoint:
            out[p + "ENDPOINT"] = remote.endpoint
        if remote.region:
            out[p + "REGION"] = remote.region
        return out
    return {
        p + "TYPE": "sftp",
        p + "HOST": remote.host,
        p + "PORT": str(remote.port),
        p + "USER": remote.user,
        # A storage box often has no shell to run md5sum in.
        p + "DISABLE_HASHCHECK": "true",
        f"AHI_{name}_PASSWORD": secrets.get(SFTP_PASSWORD),
    }


def prelude(remote: Remote, name: str = "TARGET") -> str:
    """Shell to run before rclone: the SFTP password, obscured by rclone, into rclone's own variable."""
    if remote.kind != "sftp":
        return ""
    return f'export RCLONE_CONFIG_{name}_PASS="$(rclone obscure "$AHI_{name}_PASSWORD")" && '


def path(remote: Remote, name: str = "TARGET", filename: str = "") -> str:
    base = f"{name}:{remote.path}"
    if filename:
        base = base.rstrip("/") + "/" + filename
    return base


def quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def parse_listing(out: str) -> list[dict[str, Any]]:
    """rclone lsjson's answer: name, size and modification time of each file."""
    start = out.find("[")
    if start < 0:
        return []
    try:
        entries = json.loads(out[start : out.rfind("]") + 1])
    except ValueError:
        return []
    return [
        {"name": e.get("Name", ""), "size": int(e.get("Size") or 0), "modified": e.get("ModTime", "")}
        for e in entries
        if not e.get("IsDir")
    ]

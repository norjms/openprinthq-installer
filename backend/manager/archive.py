"""The v1 backup file, format 2.

A backup file is an uncompressed tar. Its manifest and the plan are kept plain, so anyone can see what a
backup holds and the plan can be reused on its own (decision 36). Everything else is encrypted with a key
derived from the backup passphrase (decision 100): the secrets, the interview state and every piece of data,
because a database dump holds password hashes and client secrets too.

An encrypted member is a header (``AHB2`` and an 8-byte random nonce prefix) followed by AES-256-GCM
chunks, each a 4-byte big-endian length and the ciphertext with its tag. A chunk's nonce is the prefix and
the chunk's index, and its associated data names the member, the index and whether it is the last chunk,
so a member cannot be cut short, reordered or swapped for another without the key. Chunks keep memory flat
however large the data is.

The manifest carries a key check, an HMAC of a fixed string under the key, so a wrong passphrase is told
apart from a damaged file before anything is decrypted.
"""

import base64
import hashlib
import hmac
import io
import json
import os
import struct
import tarfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from manager.errors import InstallerError

FORMAT = 2
MAGIC = b"AHB2"
CHUNK = 1 << 20
KDF = {"name": "scrypt", "n": 2**15, "r": 8, "p": 1}
_CHECK = b"artisanhub backup key check"
MANIFEST = "manifest.json"
PLAN = "plan.json"
ENCRYPTED_SUFFIX = ".enc"
SYNC_EVERY = 64 << 20


def new_salt() -> bytes:
    return os.urandom(16)


def derive_key(
    passphrase: str, salt: bytes, n: int = KDF["n"], r: int = KDF["r"], p: int = KDF["p"]
) -> bytes:
    if not passphrase:
        raise InstallerError("BACKUP_BAD_PASSPHRASE", "a passphrase is required")
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(passphrase.encode("utf-8"))


def key_check(key: bytes) -> str:
    return base64.b64encode(hmac.new(key, _CHECK, hashlib.sha256).digest()).decode("ascii")


class Steady:
    """A file that puts what it was given on the disk as it goes, not all at the end. A backup writes tens of
    gigabytes: left to pile up in memory, they were written out in one go, and the hub, its database and
    Docker itself then waited minutes for the disk."""

    def __init__(self, file: BinaryIO, every: int = SYNC_EVERY) -> None:
        self._file = file
        self._every = every
        self._waiting = 0

    def write(self, data: bytes) -> int:
        count = self._file.write(data)
        self._waiting += len(data)
        if self._waiting >= self._every:
            self._file.flush()
            os.fdatasync(self._file.fileno())
            self._waiting = 0
        return count

    def tell(self) -> int:
        return self._file.tell()

    def close(self) -> None:
        self._file.close()


def _aad(name: str, index: int, last: bool) -> bytes:
    return f"{name}\0{index}\0{int(last)}".encode()


def encrypt_stream(key: bytes, name: str, source: BinaryIO, dest: BinaryIO) -> int:
    """Encrypt ``source`` as member ``name`` into ``dest``. Returns the bytes written."""
    aes = AESGCM(key)
    prefix = os.urandom(8)
    dest.write(MAGIC + prefix)
    written = len(MAGIC) + len(prefix)
    index = 0
    current = source.read(CHUNK)
    while True:
        following = source.read(CHUNK) if current else b""
        last = not following
        sealed = aes.encrypt(prefix + struct.pack(">I", index), current, _aad(name, index, last))
        dest.write(struct.pack(">I", len(sealed)) + sealed)
        written += 4 + len(sealed)
        if last:
            return written
        current, index = following, index + 1


def decrypt_stream(key: bytes, name: str, source: BinaryIO, dest: BinaryIO) -> int:
    """Decrypt member ``name`` from ``source`` into ``dest``, checking every chunk. Returns the plain size."""
    aes = AESGCM(key)
    header = source.read(len(MAGIC) + 8)
    if len(header) != len(MAGIC) + 8 or not header.startswith(MAGIC):
        raise InstallerError("BACKUP_CORRUPT", f"{name}: not an encrypted member")
    prefix = header[len(MAGIC) :]
    size = 0
    index = 0
    while True:
        raw = source.read(4)
        if len(raw) != 4:
            raise InstallerError("BACKUP_CORRUPT", f"{name}: cut short")
        (length,) = struct.unpack(">I", raw)
        if length < 16 or length > CHUNK + 16:
            raise InstallerError("BACKUP_CORRUPT", f"{name}: bad chunk length")
        sealed = source.read(length)
        if len(sealed) != length:
            raise InstallerError("BACKUP_CORRUPT", f"{name}: cut short")
        nonce = prefix + struct.pack(">I", index)
        plain = None
        for last in (False, True):
            try:
                plain = aes.decrypt(nonce, sealed, _aad(name, index, last))
            except InvalidTag:
                continue
            break
        if plain is None:
            raise InstallerError("BACKUP_CORRUPT", f"{name}: chunk {index} does not check")
        dest.write(plain)
        size += len(plain)
        if last:
            if source.read(1):
                raise InstallerError("BACKUP_CORRUPT", f"{name}: data after the last chunk")
            return size
        index += 1


def _tar_info(name: str, size: int) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.size = size
    info.mode = 0o644
    info.mtime = 0
    return info


class Writer:
    """Writes a backup file. Encrypted members go through a scratch file first, because a tar entry needs
    its size before its data."""

    def __init__(self, path: Path, key: bytes, salt: bytes, scratch: Path) -> None:
        self.path = path
        self.key = key
        self.salt = salt
        self.scratch = scratch
        self.members: list[dict[str, Any]] = []
        self._file = path.open("wb")
        self._tar = tarfile.open(fileobj=Steady(self._file), mode="w", format=tarfile.PAX_FORMAT)  # type: ignore[call-overload]

    def add_plain(self, name: str, data: bytes) -> None:
        self._tar.addfile(_tar_info(name, len(data)), io.BytesIO(data))

    def add_encrypted(self, name: str, source: BinaryIO, **about: Any) -> None:
        self.scratch.mkdir(parents=True, exist_ok=True)
        sealed_path = self.scratch / "member.enc"
        counter = _Counter(source)
        try:
            with sealed_path.open("wb") as sealed:
                size = encrypt_stream(self.key, name, counter, Steady(sealed))  # type: ignore[arg-type]
            with sealed_path.open("rb") as sealed:
                self._tar.addfile(_tar_info(name + ENCRYPTED_SUFFIX, size), sealed)
        finally:
            sealed_path.unlink(missing_ok=True)
        self.members.append({"name": name, "size": counter.count, **about})

    def close(self, manifest: dict[str, Any]) -> None:
        body = {
            **manifest,
            "format": FORMAT,
            "kdf": {**KDF, "salt": base64.b64encode(self.salt).decode("ascii")},
            "key_check": key_check(self.key),
            "members": self.members,
        }
        self.add_plain(MANIFEST, json.dumps(body, indent=2, sort_keys=True).encode("utf-8"))
        self._tar.close()
        self._file.close()

    def abort(self) -> None:
        self._tar.close()
        self._file.close()
        self.path.unlink(missing_ok=True)


class _Counter:
    def __init__(self, source: BinaryIO) -> None:
        self.source = source
        self.count = 0

    def read(self, size: int = -1) -> bytes:
        data = self.source.read(size)
        self.count += len(data)
        return data


def read_manifest(path: Path) -> dict[str, Any]:
    """The manifest alone, with no passphrase: what the backup holds, for a listing."""
    try:
        with tarfile.open(path, mode="r:") as tar:
            handle = tar.extractfile(MANIFEST)
            manifest = json.loads(handle.read()) if handle else None
    except (tarfile.TarError, OSError, KeyError, ValueError) as exc:
        raise InstallerError("BACKUP_CORRUPT", f"no readable manifest: {type(exc).__name__}") from None
    if not isinstance(manifest, dict):
        raise InstallerError("BACKUP_CORRUPT", "no readable manifest")
    if manifest.get("format") != FORMAT:
        raise InstallerError("BACKUP_FORMAT_UNSUPPORTED", f"format {manifest.get('format')!r}")
    return manifest


class Reader:
    """Opens a backup with its passphrase. Every check that can fail does so before the caller changes
    anything: the manifest, the key, and (through ``verify``) every member's chunks."""

    def __init__(self, path: Path, passphrase: str = "", key: bytes | None = None) -> None:
        self.path = path
        self.manifest = read_manifest(path)
        try:
            kdf = self.manifest["kdf"]
            salt = base64.b64decode(kdf["salt"])
            # A standby server keeps the key itself, never the passphrase (manager.standby).
            key = key or derive_key(passphrase, salt, kdf["n"], kdf["r"], kdf["p"])
        except (KeyError, TypeError, ValueError) as exc:
            raise InstallerError("BACKUP_CORRUPT", f"bad manifest: {type(exc).__name__}") from None
        if not hmac.compare_digest(key_check(key), str(self.manifest.get("key_check", ""))):
            raise InstallerError("BACKUP_BAD_PASSPHRASE")
        self.key = key
        self._tar = tarfile.open(path, mode="r:")
        names = set(self._tar.getnames())
        for member in self.manifest.get("members", []):
            if member["name"] + ENCRYPTED_SUFFIX not in names:
                raise InstallerError("BACKUP_CORRUPT", f"missing {member['name']}")

    def names(self) -> list[str]:
        return [m["name"] for m in self.manifest.get("members", [])]

    def plain(self, name: str) -> bytes:
        try:
            handle = self._tar.extractfile(name)
        except KeyError:
            raise InstallerError("BACKUP_CORRUPT", f"missing {name}") from None
        if handle is None:
            raise InstallerError("BACKUP_CORRUPT", f"{name} is not a file")
        return handle.read()

    def decrypt_to(self, name: str, dest: BinaryIO) -> int:
        try:
            handle = self._tar.extractfile(name + ENCRYPTED_SUFFIX)
        except KeyError:
            raise InstallerError("BACKUP_CORRUPT", f"missing {name}") from None
        if handle is None:
            raise InstallerError("BACKUP_CORRUPT", f"{name} is not a file")
        return decrypt_stream(self.key, name, handle, dest)

    def decrypt(self, name: str) -> bytes:
        out = io.BytesIO()
        self.decrypt_to(name, out)
        return out.getvalue()

    def close(self) -> None:
        self._tar.close()


class TarWrap(io.RawIOBase):
    """A one-file tar stream read straight from a file on disk, for handing a backup file to a container
    without writing a second copy."""

    def __init__(self, path: Path, arcname: str, mode: int = 0o644) -> None:
        stat = path.stat()
        size = stat.st_size
        info = _tar_info(arcname, size)
        info.mode = mode
        info.mtime = int(stat.st_mtime)
        header = info.tobuf(format=tarfile.PAX_FORMAT)
        padding = (-size) % tarfile.BLOCKSIZE
        self._parts: Iterator[BinaryIO] = iter(
            [io.BytesIO(header), path.open("rb"), io.BytesIO(b"\0" * (padding + 2 * tarfile.BLOCKSIZE))]
        )
        self._current: BinaryIO | None = next(self._parts)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        while self._current is not None:
            data = self._current.read(len(buffer))
            if data:
                buffer[: len(data)] = data
                return len(data)
            self._current.close()
            self._current = next(self._parts, None)
        return 0

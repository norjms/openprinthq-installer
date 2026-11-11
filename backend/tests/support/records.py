"""A stand-in for the license record service (B19): it takes an acceptance, keeps it, and answers with a
receipt signed by a key made for the test, which the installer is told to trust."""

import base64
import dataclasses
import secrets
from datetime import UTC, datetime
from typing import Any

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from manager import license as lic

URL = "https://record.test/v1/acceptances"


class _Answer:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body


class FakeRecordService:
    def __init__(self, up: bool = True) -> None:
        self._key = Ed25519PrivateKey.generate()
        raw = self._key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.public_key = base64.b64encode(raw).decode()
        self.up = up
        self.bad_signature = False
        self.received: list[dict[str, Any]] = []

    def post(self, url: str, json: dict[str, Any], timeout: float) -> _Answer:
        if not self.up:
            raise httpx.ConnectError("the record service cannot be reached")
        self.received.append(json)
        receipt = secrets.token_hex(16)
        received_at = datetime.now(UTC).replace(microsecond=0).isoformat()
        signed = lic.signed_text(json, receipt, received_at)
        if self.bad_signature:
            signed += "x"
        signature = base64.b64encode(self._key.sign(signed.encode())).decode()
        return _Answer(201, {"receipt": receipt, "received_at": received_at, "signature": signature})


def attach(installer: Any, service: FakeRecordService | None = None) -> FakeRecordService:
    """Point an installer at a fake record service and trust its key."""
    service = service or FakeRecordService()
    installer.license_post = service.post
    installer.license_public_key = service.public_key
    installer.settings = dataclasses.replace(installer.settings, license_record_url=URL)
    return service

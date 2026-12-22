"""Release trains: what stable, beta and nightly point at (V2-TRAIN-01, docs/release-trains.md).

A release of OpenPrintHQ is one build of this installer, which pins every other part by digest
(manager.components). A train is a name for one of those releases: a small JSON record on the
``release-trains`` branch of norjms/openprinthq-installer, moved by the release pipeline as the last act of a
run whose builds and tests all passed. The manager reads the records and nothing else from there.

What a record may name is fixed: only this installer's own image, by digest, so a record cannot point an
installation anywhere else. Releases are ordered by ``number``, the count of commits on the installer's main
branch, so a later release always has a higher one whichever train it is on. ``tools/release_train.py``
writes the records with this module, so what is written is what is read.
"""

import re
from collections.abc import Callable
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from manager.errors import InstallerError

SCHEMA = 1
TRAINS = ("stable", "beta", "nightly")
# What an installation is on until its owner chooses.
DEFAULT_TRAIN = "stable"
RECORDS_URL = "https://raw.githubusercontent.com/norjms/openprinthq-installer/release-trains/"
INSTALLER_IMAGE = "ghcr.io/norjms/openprinthq-installer"
# The build arguments the image is given, read back from its environment.
NUMBER_ENV = "AHI_RELEASE_NUMBER"
VERSION_ENV = "AHI_RELEASE_VERSION"

_DIGEST = r"@sha256:[0-9a-f]{64}"
_PINNED = re.compile(rf"^[a-z0-9][a-z0-9./_-]*(?::[A-Za-z0-9._-]+)?{_DIGEST}$")
_VERSION = re.compile(r"^\d{4}\.\d{2}\.\d{2}-(\d+)$")


def is_installer_image(ref: str, image: str = INSTALLER_IMAGE) -> bool:
    return re.fullmatch(rf"{re.escape(image)}:[A-Za-z0-9._-]+{_DIGEST}", ref) is not None


class Release(BaseModel):
    """One train's record. Keys this version does not know are left out, so the pipeline can add some."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    schema_: int = Field(default=SCHEMA, alias="schema")
    train: str
    number: int = Field(gt=0)
    version: str
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    built_at: str = Field(max_length=40)
    published_at: str = Field(max_length=40)
    installer: str = Field(max_length=300)
    # Every other part, by name, for people to read: the installer named above pins them itself.
    parts: dict[str, str] = Field(default_factory=dict, max_length=60)
    changes: list[str] = Field(default_factory=list, max_length=40)

    @field_validator("train")
    @classmethod
    def _known_train(cls, value: str) -> str:
        if value not in TRAINS:
            raise ValueError("an unknown train")
        return value

    @field_validator("parts")
    @classmethod
    def _pinned(cls, value: dict[str, str]) -> dict[str, str]:
        if any(not _PINNED.match(ref) for ref in value.values()):
            raise ValueError("a part that is not named by digest")
        return value

    @field_validator("changes")
    @classmethod
    def _short(cls, value: list[str]) -> list[str]:
        return [" ".join(line.split())[:200] for line in value if line.strip()]

    @model_validator(mode="after")
    def _one_release(self) -> "Release":
        found = _VERSION.match(self.version)
        if self.schema_ != SCHEMA or found is None or int(found.group(1)) != self.number:
            raise ValueError("the version does not carry the release's number")
        return self

    def record(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)


def _client() -> httpx.Client:
    return httpx.Client(timeout=20, follow_redirects=False)


def fetch(
    train: str,
    url: str = RECORDS_URL,
    image: str = INSTALLER_IMAGE,
    http: Callable[[], httpx.Client] = _client,
) -> Release | None:
    """A train's release, or None when nothing is published on it yet. UPDATE_CHANNEL_UNREACHABLE when the
    record cannot be read, UPDATE_CHANNEL_BAD when it is not one this installer can use."""
    try:
        with http() as client:
            response = client.get(f"{url.rstrip('/')}/{train}.json")
    except httpx.HTTPError as exc:
        raise InstallerError("UPDATE_CHANNEL_UNREACHABLE", f"{train}: {type(exc).__name__}") from None
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise InstallerError("UPDATE_CHANNEL_UNREACHABLE", f"{train}: answered {response.status_code}")
    try:
        release = Release.model_validate(response.json())
    except (ValueError, ValidationError):
        raise InstallerError("UPDATE_CHANNEL_BAD", f"{train}: not a release record") from None
    if release.train != train or not is_installer_image(release.installer, image):
        raise InstallerError("UPDATE_CHANNEL_BAD", f"{train}: names another train or image")
    return release


def parts() -> dict[str, str]:
    """Every image this build pins, by the name a record gives it."""
    from manager import components as comp

    return {
        name.removesuffix("_IMAGE").lower().replace("_", "-"): value
        for name, value in sorted(vars(comp).items())
        if name.endswith("_IMAGE") and isinstance(value, str) and "@sha256:" in value
    }

"""The declarative plan (decision 3).

One document records every answer: the farm, what each component is (connected, managed by the
installer, or skipped), hostnames, optional features, and the result of each verification step. The
installer applies it idempotently and resumably, and it is also the backup artifact. It never holds a
secret value, only references into the secret store (decision 36).
"""

import re
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = 2

NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$"
)
SECRET_REF_RE = re.compile(r"^secret:[a-z0-9][a-z0-9._-]{0,127}$")
INSTALL_ID_PATTERN = r"^[a-z0-9][a-z0-9-]{2,62}$"


class Farm(StrEnum):
    """The installation's one farm (invariant 1, decision 8): OpenPrintHQ Farm, the only one the hub runs."""

    OPENPRINTHQ = "openprinthq"


class Mode(StrEnum):
    """The three-way answer for each component (decision 4)."""

    CONNECT = "connect"  # the user already has it: connect and verify
    MANAGED = "managed"  # the installer pulls it and owns its volume, updates and backups
    SKIP = "skip"  # the feature degrades and the installer says what is lost


class StepStatus(StrEnum):
    PENDING = "pending"
    PASSED = "passed"
    FAILED = "failed"
    DEFERRED = "deferred"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def valid_hostname(value: str) -> bool:
    return bool(HOSTNAME_RE.match(value))


class Component(_Model):
    mode: Mode
    url: str | None = None
    secret_refs: dict[str, str] = Field(default_factory=dict)
    # Plain settings for the component, such as the host port the hub is published on for an existing
    # proxy. Never a secret: those go in secret_refs.
    options: dict[str, str] = Field(default_factory=dict)

    @field_validator("secret_refs")
    @classmethod
    def _refs_only(cls, value: dict[str, str]) -> dict[str, str]:
        for name, ref in value.items():
            if not NAME_RE.match(name):
                raise ValueError(f"{name!r} is not a valid secret name")
            if not SECRET_REF_RE.match(ref):
                raise ValueError(
                    f"{name}: secret values never go in the plan; use a reference like secret:<id>"
                )
        return value

    @model_validator(mode="after")
    def _connect_needs_url(self) -> "Component":
        if self.mode is Mode.CONNECT and not self.url:
            raise ValueError("a connected component needs the url of the existing service")
        if self.mode is not Mode.CONNECT and self.url:
            raise ValueError("only a connected component has a url")
        return self


class Verification(_Model):
    status: StepStatus
    at: datetime | None = None
    error_code: str | None = None
    # A check that passed but below a recommendation, such as free disk under 50 GB (V1-PRE-02).
    warning_code: str | None = None
    # What was found, for display: a version, a size, an address. Never a secret.
    detail: str = ""


# A newer OrcaSlicer than this build pins, accepted on the summary (V2-ORCA-17): the desktop and the farm's
# slicing service at one version, each by digest, from norjms/openprinthq-orcaslicer's release record.
ORCA_VERSION_RE = r"[0-9]+\.[0-9]+\.[0-9]+"
ORCA_DESKTOP_IMAGE_RE = (
    r"^ghcr\.io/norjms/openprinthq-orcaslicer:[0-9]+\.[0-9]+\.[0-9]+-ls[0-9]+@sha256:[0-9a-f]{64}$"
)
ORCA_SLICER_IMAGE_RE = r"^ghcr\.io/norjms/openprinthq-farm-slicer:[0-9]+\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}$"


class OrcaSlicerPins(_Model):
    version: str = Field(pattern=f"^{ORCA_VERSION_RE}$")
    desktop_tag: str = Field(pattern=f"^{ORCA_VERSION_RE}-ls[0-9]+$")
    desktop_image: str = Field(pattern=ORCA_DESKTOP_IMAGE_RE)
    slicer_image: str = Field(pattern=ORCA_SLICER_IMAGE_RE)

    @model_validator(mode="after")
    def _one_version(self) -> "OrcaSlicerPins":
        if not self.desktop_tag.startswith(self.version + "-ls"):
            raise ValueError("the desktop is not at this version")
        if self.desktop_image.split("@", 1)[0].rsplit(":", 1)[1] != self.desktop_tag:
            raise ValueError("the desktop image is not the desktop tag")
        if self.slicer_image.split("@", 1)[0].rsplit(":", 1)[1] != self.version:
            raise ValueError("the slicing service is not at this version")
        return self

    def key(self) -> tuple[int, ...]:
        """For ordering: the OrcaSlicer version, then linuxserver.io's build of it."""
        return desktop_key(self.desktop_tag)


def desktop_key(tag: str) -> tuple[int, ...]:
    version, build = tag.split("-ls", 1)
    return (*(int(n) for n in version.split(".")), int(build))


class Plan(_Model):
    schema_version: Literal[2] = SCHEMA_VERSION
    install_id: str = Field(pattern=INSTALL_ID_PATTERN)
    farm: Farm
    # The name of the first team in the hub, set through the hub's setup API (V1-HUB-03).
    workspace_name: str | None = Field(default=None, min_length=1, max_length=120)
    hostnames: dict[str, str]
    components: dict[str, Component] = Field(default_factory=dict)
    features: dict[str, bool] = Field(default_factory=dict)
    verifications: dict[str, Verification] = Field(default_factory=dict)
    # OrcaSlicer newer than this build pins, accepted by the owner (V2-ORCA-17). None: this build's own.
    orcaslicer: OrcaSlicerPins | None = None

    @field_validator("hostnames")
    @classmethod
    def _hostnames(cls, value: dict[str, str]) -> dict[str, str]:
        if "hub" not in value:
            raise ValueError("a hub hostname is required")
        for role, host in value.items():
            if not NAME_RE.match(role):
                raise ValueError(f"{role!r} is not a valid hostname role")
            if not valid_hostname(host):
                raise ValueError(f"{role}: {host!r} is not a valid lower-case host name")
        return value

    @field_validator("components", "features")
    @classmethod
    def _names(cls, value: dict[str, object]) -> dict[str, object]:
        for name in value:
            if not NAME_RE.match(name):
                raise ValueError(f"{name!r} is not a valid name")
        return value

    def managed(self) -> list[str]:
        return sorted(name for name, c in self.components.items() if c.mode is Mode.MANAGED)

"""The installer's license agreement (beta change request B9, decision 134).

The first thing a signed-in person sees is the agreement and the open-source software the installer can set
up, each with its own license. Until someone accepts, the install API changes nothing. Acceptance is asked
once per installation: it is kept in the data volume with the version and fingerprint of the text accepted,
and a later version of the text does not ask again.

The text is a data file next to this module (``legal/installer-license.md``), read at runtime, so the
compiled build carries it as package data, as it does the error catalogue.
"""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from typing import Any

from manager.errors import InstallerError

LICENSE_VERSION = "1"
LICENSE_TITLE = "ArtisanHub Installer License Agreement"


@dataclass(frozen=True)
class Component:
    name: str
    what: str
    license: str
    url: str


# What the installer can set up, as the person sees it on the first screen. Only first-party and third-party
# software the installer pulls is listed; none of it is redistributed (decision 51).
COMPONENTS: tuple[Component, ...] = (
    Component(
        "ArtisanHub",
        "The hub, its API and its worker",
        "GNU AGPL-3.0",
        "https://github.com/norjms/artisan-hub",
    ),
    Component(
        "ArtisanHub Farm",
        "The print farm, when the installer installs it; a fork of OpenPrintHQ",
        "GNU AGPL-3.0",
        "https://github.com/norjms/artisan-hub-farm",
    ),
    Component(
        "OpenPrintHQ engine",
        "The farm's printer engine, built on Bambuddy",
        "GNU AGPL-3.0",
        "https://github.com/norjms/openprinthq",
    ),
    Component(
        "OrcaSlicer",
        "The slicer: the farm's slicing service, and the desktop in your browser when you install it",
        "GNU AGPL-3.0",
        "https://github.com/OrcaSlicer/OrcaSlicer",
    ),
    Component(
        "Orca Slicer API",
        "The HTTP service around OrcaSlicer's command line, in the farm's slicing service",
        "GNU AGPL-3.0",
        "https://github.com/maziggy/orca-slicer-api",
    ),
    Component(
        "linuxserver.io OrcaSlicer",
        "The web desktop OrcaSlicer runs in, when you install it",
        "GNU GPL-3.0",
        "https://github.com/linuxserver/docker-orcaslicer",
    ),
    Component("go2rtc", "Printer cameras for the farm", "MIT", "https://github.com/AlexxIT/go2rtc"),
    Component(
        "Authelia", "Signing in to the hub and the farm", "Apache-2.0", "https://github.com/authelia/authelia"
    ),
    Component(
        "LLDAP", "The logins and groups behind signing in", "GNU GPL-3.0", "https://github.com/lldap/lldap"
    ),
    Component("Spoolman", "Filament inventory", "MIT", "https://github.com/Donkie/Spoolman"),
    Component(
        "Caddy", "The reverse proxy and certificates", "Apache-2.0", "https://github.com/caddyserver/caddy"
    ),
    Component(
        "rclone", "Backups to S3-compatible storage and SFTP", "MIT", "https://github.com/rclone/rclone"
    ),
    Component(
        "PostgreSQL",
        "The stack's databases: the hub's, the logins' and the farm's",
        "PostgreSQL License",
        "https://www.postgresql.org",
    ),
)


def text() -> str:
    return resources.files("manager").joinpath("legal", "installer-license.md").read_text(encoding="utf-8")


def fingerprint(body: str | None = None) -> str:
    return hashlib.sha256((body if body is not None else text()).encode("utf-8")).hexdigest()


def view(accepted: dict[str, Any] | None) -> dict[str, Any]:
    """The agreement as the first screen shows it, and whether this installation has accepted one."""
    body = text()
    return {
        "version": LICENSE_VERSION,
        "title": LICENSE_TITLE,
        "text": body,
        "sha256": fingerprint(body),
        "components": [
            {"name": c.name, "what": c.what, "license": c.license, "url": c.url} for c in COMPONENTS
        ],
        "accepted": accepted,
    }


def acceptance(version: str, by: str, now: datetime | None = None) -> dict[str, Any]:
    """The record kept when someone accepts: which text, when, and through which sign-in."""
    if version != LICENSE_VERSION:
        raise InstallerError("LICENSE_VERSION_CHANGED", f"accepted {version}, current {LICENSE_VERSION}")
    return {
        "version": LICENSE_VERSION,
        "sha256": fingerprint(),
        "accepted_at": (now or datetime.now(UTC)).replace(microsecond=0).isoformat(),
        "by": by,
    }

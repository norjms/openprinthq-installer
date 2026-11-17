"""New OrcaSlicer releases for an installation (V2-ORCA-17).

norjms/artisanhub-orcaslicer publishes the OrcaSlicer desktop on its own when linuxserver.io releases a new
build, with ArtisanHub Farm's slicing service at the same OrcaSlicer version, and makes a GitHub release whose
``orcaslicer.json`` names both images by digest. The manager reads the latest release twice a day. A release
newer than what the installation runs is offered on the summary, and the hub is told once per version (an
``update_ready`` alert, POST /api/setup/v1/updates); nothing changes until the owner accepts it, which records
the pins in the plan (``Plan.orcaslicer``) and applies the update like a new installer build (B50).

What a release may name is fixed: only those two images, by digest, at one version (``OrcaSlicerPins``), so a
release record cannot point an installation anywhere else.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from pydantic import ValidationError

from manager.errors import InstallerError
from manager.plan.models import OrcaSlicerPins

RELEASE_URL = "https://api.github.com/repos/norjms/artisanhub-orcaslicer/releases/latest"
ASSET = "orcaslicer.json"
# Where the record may be downloaded from: GitHub's release download addresses.
ASSET_PREFIX = "https://github.com/norjms/artisanhub-orcaslicer/releases/download/"
CHECK_EVERY = timedelta(hours=12)
PART = "orcaslicer"


def _client() -> httpx.Client:
    return httpx.Client(timeout=20, follow_redirects=True, headers={"Accept": "application/vnd.github+json"})


def fetch(http: Callable[[], httpx.Client] = _client) -> OrcaSlicerPins:
    """The latest release's pins. ORCA_CHANNEL_UNREACHABLE when GitHub cannot be read, ORCA_CHANNEL_BAD
    when the release does not hold a valid record."""
    try:
        with http() as client:
            release = client.get(RELEASE_URL)
            if release.status_code != 200:
                raise InstallerError("ORCA_CHANNEL_UNREACHABLE", f"releases answered {release.status_code}")
            assets = [a for a in (release.json().get("assets") or []) if a.get("name") == ASSET]
            url = str(assets[0].get("browser_download_url") or "") if assets else ""
            if not url.startswith(ASSET_PREFIX):
                raise InstallerError("ORCA_CHANNEL_BAD", f"the latest release has no {ASSET}")
            record = client.get(url)
            if record.status_code != 200:
                raise InstallerError("ORCA_CHANNEL_UNREACHABLE", f"{ASSET} answered {record.status_code}")
            body = record.json()
    except httpx.HTTPError as exc:
        raise InstallerError("ORCA_CHANNEL_UNREACHABLE", type(exc).__name__) from None
    except ValueError:
        raise InstallerError("ORCA_CHANNEL_BAD", "not JSON") from None
    if not isinstance(body, dict) or body.get("schema") != 1:
        raise InstallerError("ORCA_CHANNEL_BAD", "an unknown record")
    try:
        return OrcaSlicerPins(
            version=str(body.get("orcaslicer_version") or ""),
            desktop_tag=str(body.get("desktop_tag") or ""),
            desktop_image=str(body.get("desktop_image") or ""),
            slicer_image=str(body.get("slicer_image") or ""),
        )
    except ValidationError:
        raise InstallerError(
            "ORCA_CHANNEL_BAD", "images other than the desktop and slicer by digest"
        ) from None


def due(journal: dict[str, Any], now: datetime | None = None) -> bool:
    now = now or datetime.now(UTC)
    try:
        last = datetime.fromisoformat(journal["checked_at"])
    except (KeyError, TypeError, ValueError):
        return True
    return now - last >= CHECK_EVERY


def title(pins: OrcaSlicerPins) -> str:
    return f"OrcaSlicer {pins.version} is ready for the desktop"


def message(pins: OrcaSlicerPins) -> str:
    return (
        f"A newer OrcaSlicer ({pins.desktop_tag}) is ready for the OrcaSlicer desktop and the farm's slicing "
        "service. Install it from the installer's update page; the desktop restarts, and people's profiles, "
        "projects and files stay."
    )

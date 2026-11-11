"""The installer's license agreement (beta change requests B9 and B12 to B17, decisions 134 and 167 to 170).

The first thing a signed-in person sees is the agreement and the open-source software the installer can set
up, each with its own license. Until someone accepts the agreement's current text, the screens show only it
and the install API changes nothing.

The text is published on GitHub (``AHI_LICENSE_URL``, the public ``artisan-hub-legal`` repository), so the
terms can change without a new installer build. The manager reads it from there at most once an hour, keeps
the last good copy in its data volume, and falls back to the copy shipped with the build
(``legal/installer-license.md``) when it has never reached GitHub. A text is only taken when it is the
agreement: its title, a version line, and a sensible size.

A new text binds only once it is accepted: acceptance is per text (its SHA-256), so a changed text is asked
again, and until then the earlier acceptance stands but the installer goes no further. Each acceptance is
recorded in the data volume and sent, with a fingerprint of the installation, to the record service
(``AHI_LICENSE_RECORD_URL``); one that cannot be sent is kept and sent again later.
"""

import hashlib
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import httpx

from manager.errors import InstallerError

LICENSE_TITLE = "ArtisanHub Installer License Agreement"
# Where the current text is published (B15). The repository is public, so no credential is needed.
DEFAULT_LICENSE_URL = "https://raw.githubusercontent.com/norjms/artisan-hub-legal/main/installer-license.md"
CACHE_FILE = "license-text.md"
REFRESH_SECONDS = 3600
RETRY_SECONDS = 300
MAX_TEXT = 200_000
_VERSION = re.compile(r"^Version ([0-9][0-9A-Za-z.-]*),", re.M)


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


def bundled() -> str:
    """The text shipped with this build."""
    return resources.files("manager").joinpath("legal", "installer-license.md").read_text(encoding="utf-8")


def text() -> str:
    """The text shipped with this build (kept for callers that only need the shipped copy)."""
    return bundled()


def version_of(body: str) -> str:
    match = _VERSION.search(body)
    return match.group(1) if match else ""


def valid(body: str) -> bool:
    """Whether a text is the agreement, and not an error page or something else served at its address."""
    return 0 < len(body) <= MAX_TEXT and body.startswith(f"# {LICENSE_TITLE}\n") and bool(version_of(body))


# The version of the shipped text, which tests and callers that accept by version use.
LICENSE_VERSION = version_of(bundled())


def fingerprint(body: str | None = None) -> str:
    return hashlib.sha256((body if body is not None else bundled()).encode("utf-8")).hexdigest()


def install_fingerprint(install_id: str, engine_id: str) -> str:
    """A one-way hash of the installation's random identifier and Docker's identifier for this machine (B16):
    it tells installations apart without containing either."""
    return hashlib.sha256(f"artisanhub-install:{install_id}:{engine_id}".encode()).hexdigest()


class Terms:
    """The agreement's current text: the published one, as last read, or the shipped one."""

    def __init__(
        self,
        data_dir: Path,
        url: str,
        fetch: Callable[[str], str] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._cache = data_dir / CACHE_FILE
        self._url = url
        self._fetch = fetch or _fetch
        self._clock = clock
        self._lock = threading.Lock()
        self._next = 0.0
        cached = self._cache.read_text(encoding="utf-8") if self._cache.exists() else ""
        self._text = cached if valid(cached) else bundled()

    @property
    def source(self) -> str:
        return "published" if self._cache.exists() and self._text != bundled() else "shipped"

    def current(self, refresh: bool = False) -> str:
        """The text in force. With ``refresh``, read the published one first when an hour has passed."""
        if refresh and self._url:
            with self._lock:
                if self._clock() >= self._next:
                    self._next = self._clock() + REFRESH_SECONDS
                    try:
                        body = self._fetch(self._url)
                    except (httpx.HTTPError, OSError, ValueError):
                        body = ""
                    if valid(body) and body != self._text:
                        self._cache.write_text(body, encoding="utf-8")
                        self._text = body
        return self._text


def _fetch(url: str) -> str:
    response = httpx.get(url, timeout=5, follow_redirects=False)
    response.raise_for_status()
    return response.text


# The record of acceptances, in the data volume: every acceptance, oldest first, each with whether it has
# been sent to the record service.


def records(saved: Any) -> list[dict[str, Any]]:
    """The saved acceptances; an installation from before B14 kept a single record."""
    if isinstance(saved, dict) and "acceptances" in saved:
        return list(saved["acceptances"])
    if isinstance(saved, dict) and saved:
        return [saved]
    return []


def accepted_for(saved: Any, body: str) -> dict[str, Any] | None:
    """This installation's acceptance of this text, if it has one."""
    sha = fingerprint(body)
    return next((r for r in reversed(records(saved)) if r.get("sha256") == sha), None)


def view(body: str, saved: Any, source: str = "shipped") -> dict[str, Any]:
    """The agreement as the first screen shows it, and whether this installation has accepted this text."""
    accepted = accepted_for(saved, body)
    earlier = records(saved)
    return {
        "version": version_of(body),
        "title": LICENSE_TITLE,
        "text": body,
        "sha256": fingerprint(body),
        "source": source,
        "components": [
            {"name": c.name, "what": c.what, "license": c.license, "url": c.url} for c in COMPONENTS
        ],
        "accepted": accepted,
        # A new text after an earlier acceptance: the screen says the terms have changed (B14).
        "updated": accepted is None and bool(earlier),
        "notice": RECORD_NOTICE,
    }


RECORD_NOTICE = (
    "When you accept, the installer sends us a record of your acceptance, which we keep: the agreement's "
    "version and fingerprint, the time, the installer's version, and a fingerprint of this installation "
    "(a one-way hash of its random identifier and the identifier Docker gives this machine). Nothing else "
    "is sent."
)


def acceptance(
    body: str, version: str, by: str, install: str, installer_version: str, now: datetime | None = None
) -> dict[str, Any]:
    """The record kept when someone accepts: which text, when, through which sign-in, and for which
    installation."""
    if version != version_of(body):
        raise InstallerError("LICENSE_VERSION_CHANGED", f"accepted {version}, current {version_of(body)}")
    return {
        "version": version_of(body),
        "sha256": fingerprint(body),
        "accepted_at": (now or datetime.now(UTC)).replace(microsecond=0).isoformat(),
        "by": by,
        "install": install,
        "installer_version": installer_version,
        "sent": {"status": "pending"},
    }


def payload(record: dict[str, Any]) -> dict[str, Any]:
    """What is sent to the record service: no name, address or anything the person typed (B16)."""
    return {
        "install": record["install"],
        "license_version": record["version"],
        "license_sha256": record["sha256"],
        "accepted_at": record["accepted_at"],
        "installer_version": record.get("installer_version", ""),
    }


def send(url: str, record: dict[str, Any], post: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Send one acceptance; returns its new ``sent`` state. Never raises."""
    now = datetime.now(UTC).replace(microsecond=0).isoformat()
    if not url:
        return {"status": "pending", "note": "no record service configured", "tried_at": now}
    try:
        answer = (post or httpx.post)(url, json=payload(record), timeout=5)
        if 200 <= answer.status_code < 300:
            receipt = ""
            try:
                receipt = str(answer.json().get("receipt", ""))[:100]
            except ValueError:
                pass
            return {"status": "recorded", "at": now, "receipt": receipt}
        return {
            "status": "pending",
            "note": f"the record service answered {answer.status_code}",
            "tried_at": now,
        }
    except (httpx.HTTPError, OSError) as exc:
        return {"status": "pending", "note": type(exc).__name__, "tried_at": now}


def saved_form(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"acceptances": items}

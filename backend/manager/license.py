"""The installer's license agreement (beta change requests B9 and B12 to B17, decisions 134 and 167 to 170).

The first thing a signed-in person sees is the agreement and the open-source software the installer can set
up, each with its own license. Until someone accepts the agreement's current text, the screens show only it
and the install API changes nothing.

The text is published on GitHub (``AHI_LICENSE_URL``, the public ``openprinthq-legal`` repository), so the
terms can change without a new installer build. The manager reads it from there at most once an hour, keeps
the last good copy in its data volume, and falls back to the copy shipped with the build
(``legal/installer-license.md``) when it has never reached GitHub. A text is only taken when it is the
agreement: its title, a version line, and a sensible size.

A new text binds only once it is accepted: acceptance is per text (its SHA-256), so a changed text is asked
again, and until then the earlier acceptance stands but the installer goes no further. Accepting needs the
record service (``AHI_LICENSE_RECORD_URL``, the Cloudflare Worker in ``tools/acceptance_worker``): the
acceptance is sent with a fingerprint of the installation, the service commits it to a private GitHub
repository and answers with a receipt it signs, and only an acceptance with a receipt whose signature checks
against the key shipped here counts (B18, B19). With no answer there is no acceptance, so an installation that
cannot reach the service cannot get past the agreement.
"""

import base64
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

LICENSE_TITLE = "OpenPrintHQ Installer License Agreement"
# The title before the rename (version 3 and earlier). A text under it is still the agreement, so a cached or
# published earlier version keeps working; the shipped text and anything published now use LICENSE_TITLE.
EARLIER_TITLES = ("ArtisanHub Installer License Agreement",)
# Where the current text is published (B15). The repository is public, so no credential is needed.
DEFAULT_LICENSE_URL = "https://raw.githubusercontent.com/norjms/openprinthq-legal/main/installer-license.md"
CACHE_FILE = "license-text.md"
REFRESH_SECONDS = 3600
# The public half of the key the record service (B18, B19) signs receipts with. Its address is not in the
# source: the published image sets AHI_LICENSE_RECORD_URL when it is built (build/release.sh in
# openprinthq-deploy), and without one nothing can be accepted.
RECORD_PUBLIC_KEY = "IqW7GdVCni8V0kEhqN9f0rJE0xCLAnHTXUo5EhtQC34="


def trusted_record_key(override: str = "") -> str:
    """The key receipts are checked with. A source build may be given another (AHI_LICENSE_RECORD_KEY), so the
    build stage can run the manager as shipped against a record service of its own; a compiled build, which is
    what is published, always trusts RECORD_PUBLIC_KEY."""
    from manager import build_kind

    if override and build_kind() == "source":
        return override
    return RECORD_PUBLIC_KEY


MAX_TEXT = 200_000
_VERSION = re.compile(r"^Version ([0-9][0-9A-Za-z.-]*),", re.M)


@dataclass(frozen=True)
class Component:
    name: str
    what: str
    license: str
    url: str


# What the installer can set up, as the person sees it on the first screen. Only first-party and third-party
# software the installer pulls is listed; none of it is redistributed (decision 51). Every image the build
# pins has its line: tests/test_v1_license.py refuses one without.
COMPONENTS: tuple[Component, ...] = (
    Component(
        "OpenPrintHQ",
        "The hub, its API and its worker",
        "GNU AGPL-3.0",
        "https://github.com/norjms/openprinthq",
    ),
    Component(
        "OpenPrintHQ Farm",
        "The print farm, when the installer installs it",
        "GNU AGPL-3.0",
        "https://github.com/norjms/openprinthq/tree/main/farm",
    ),
    Component(
        "OpenPrintHQ engine",
        "The farm's printer engine, built on Bambuddy",
        "GNU AGPL-3.0",
        "https://github.com/norjms/openprinthq-engine",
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
    Component(
        "openprinthq-desktops",
        "The desktop apps' images in the OpenPrintHQ look, for each one you install",
        "GNU GPL-3.0",
        "https://github.com/norjms/openprinthq-desktops",
    ),
    Component(
        "Selkies",
        "Shows a desktop app in your browser",
        "MPL-2.0",
        "https://github.com/selkies-project/selkies",
    ),
    Component(
        "Bambu Studio",
        "Bambu Lab's slicer in your browser, when you install it",
        "GNU AGPL-3.0",
        "https://github.com/bambulab/BambuStudio",
    ),
    Component(
        "PrusaSlicer",
        "Prusa Research's slicer in your browser, when you install it",
        "GNU AGPL-3.0",
        "https://github.com/prusa3d/PrusaSlicer",
    ),
    Component(
        "Creality Print",
        "Creality's slicer in your browser, when you install it",
        "GNU AGPL-3.0",
        "https://github.com/CrealityOfficial/CrealityPrint",
    ),
    Component(
        "Wine",
        "Runs the three Windows apps below, when you install one",
        "GNU LGPL-2.1 or later",
        "https://www.winehq.org",
    ),
    Component(
        "Bambu Suite",
        "Laser and cutting. Downloaded from Bambu Lab when you first open it",
        "Bambu Lab's own terms, not open source",
        "https://bambulab.com/download/suite",
    ),
    Component(
        "xTool Studio",
        "Laser. Downloaded from xTool when you first open it",
        "xTool's own terms, not open source",
        "https://www.xtool.com/pages/software",
    ),
    Component(
        "eufyMake Studio",
        "UV printing. Downloaded from eufyMake when you first open it",
        "eufyMake's own terms, not open source",
        "https://www.eufymake.com/eufymake-studio",
    ),
    Component(
        "OpenPrintHQ Laser",
        "Laser Crafting's tools, when you choose that craft",
        "GNU AGPL-3.0",
        "https://github.com/norjms/openprinthq/tree/main/laser",
    ),
    Component(
        "OpenPrintHQ Link",
        "Reaches printers on another network, with the farm",
        "GNU AGPL-3.0",
        "https://github.com/norjms/openprinthq-link",
    ),
    Component(
        "gyroidhub (GyroidVault)",
        "The model library",
        "GNU AGPL-3.0",
        "https://github.com/norjms/gyroidhub",
    ),
    Component(
        "OpenSCAD",
        "Makes adjustable models",
        "GNU GPL-2.0 or later",
        "https://github.com/openscad/openscad",
    ),
    Component(
        "BOSL2",
        "The library many adjustable models are written with",
        "BSD-2-Clause",
        "https://github.com/BelfrySCAD/BOSL2",
    ),
    Component("go2rtc", "Printer cameras for the farm", "MIT", "https://github.com/AlexxIT/go2rtc"),
    Component(
        "Authelia", "Signing in to the hub and the farm", "Apache-2.0", "https://github.com/authelia/authelia"
    ),
    Component(
        "Valkey",
        "Keeps sign-in sessions across restarts",
        "BSD-3-Clause",
        "https://github.com/valkey-io/valkey",
    ),
    Component(
        "LLDAP", "The logins and groups behind signing in", "GNU GPL-3.0", "https://github.com/lldap/lldap"
    ),
    Component("Spoolman", "Filament inventory", "MIT", "https://github.com/Donkie/Spoolman"),
    Component(
        "Caddy", "The reverse proxy and certificates", "Apache-2.0", "https://github.com/caddyserver/caddy"
    ),
    Component("restic", "Backups of the model files", "BSD-2-Clause", "https://github.com/restic/restic"),
    Component(
        "rclone", "Backups to S3-compatible storage and SFTP", "MIT", "https://github.com/rclone/rclone"
    ),
    Component(
        "PostgreSQL",
        "The stack's databases: the hub's, the logins' and the farm's",
        "PostgreSQL License",
        "https://www.postgresql.org",
    ),
    Component(
        "WordPress",
        "The store, when you install it",
        "GNU GPL-2.0 or later",
        "https://wordpress.org",
    ),
    Component(
        "WooCommerce",
        "The store's shop, when you install it",
        "GNU GPL-3.0",
        "https://github.com/woocommerce/woocommerce",
    ),
    Component(
        "WP-CLI",
        "Sets the store up and updates it",
        "MIT",
        "https://github.com/wp-cli/wp-cli",
    ),
    Component(
        "MariaDB",
        "The store's database",
        "GNU GPL-2.0",
        "https://github.com/MariaDB/server",
    ),
    Component(
        "cloudflared",
        "Reaches the store through a Cloudflare Tunnel, when you choose one",
        "Apache-2.0",
        "https://github.com/cloudflare/cloudflared",
    ),
    Component(
        "BusyBox",
        "Checks ports and prepares files during the install",
        "GNU GPL-2.0",
        "https://busybox.net",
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
    titled = any(body.startswith(f"# {title}\n") for title in (LICENSE_TITLE, *EARLIER_TITLES))
    return 0 < len(body) <= MAX_TEXT and titled and bool(version_of(body))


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


def signed_text(sent: dict[str, Any], receipt: str, received_at: str) -> str:
    """What the record service signs: every field sent, the receipt and when it was received."""
    return "\n".join(
        [
            "artisanhub-acceptance-v1",
            sent["install"],
            sent["license_version"],
            sent["license_sha256"],
            sent["accepted_at"],
            sent["installer_version"],
            receipt,
            received_at,
        ]
    )


def receipt_valid(record: dict[str, Any], public_key: str) -> bool:
    """Whether an acceptance carries a receipt the record service signed for exactly this record."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    sent = record.get("sent") or {}
    if sent.get("status") != "recorded" or not record.get("install"):
        return False
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key))
        text = signed_text(payload(record), str(sent["receipt"]), str(sent["received_at"]))
        key.verify(base64.b64decode(str(sent["signature"])), text.encode())
        return True
    except (InvalidSignature, KeyError, ValueError, TypeError):
        return False


def accepted_for(saved: Any, body: str, public_key: str = RECORD_PUBLIC_KEY) -> dict[str, Any] | None:
    """This installation's recorded acceptance of this text, if it has one (B19: recorded and signed)."""
    sha = fingerprint(body)
    return next(
        (r for r in reversed(records(saved)) if r.get("sha256") == sha and receipt_valid(r, public_key)),
        None,
    )


def view(
    body: str, saved: Any, source: str = "shipped", public_key: str = RECORD_PUBLIC_KEY
) -> dict[str, Any]:
    """The agreement as the first screen shows it, and whether this installation has accepted this text."""
    accepted = accepted_for(saved, body, public_key)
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
    "is sent. The installer must reach our service to accept; without it, it cannot go on."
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


def record(
    url: str, acceptance: dict[str, Any], public_key: str, post: Callable[..., Any] | None = None
) -> dict[str, Any]:
    """Send one acceptance to the record service and return its ``sent`` state with the signed receipt. Raises
    LICENSE_NOT_RECORDED when there is no service, no answer, or no receipt that checks (B19)."""
    if not url:
        raise InstallerError("LICENSE_NOT_RECORDED", "no record service is set (AHI_LICENSE_RECORD_URL)")
    try:
        answer = (post or httpx.post)(url, json=payload(acceptance), timeout=10)
    except (httpx.HTTPError, OSError) as exc:
        raise InstallerError("LICENSE_NOT_RECORDED", f"{url}: {type(exc).__name__}") from exc
    if not 200 <= answer.status_code < 300:
        raise InstallerError("LICENSE_NOT_RECORDED", f"{url} answered {answer.status_code}")
    try:
        body = answer.json()
        sent = {
            "status": "recorded",
            "receipt": str(body["receipt"]),
            "received_at": str(body["received_at"]),
            "signature": str(body["signature"]),
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise InstallerError("LICENSE_NOT_RECORDED", f"{url} gave no receipt") from exc
    if not receipt_valid({**acceptance, "sent": sent}, public_key):
        raise InstallerError("LICENSE_NOT_RECORDED", f"{url} gave a receipt that does not check")
    return sent


def saved_form(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"acceptances": items}

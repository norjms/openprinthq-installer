"""Runtime settings, read from the environment."""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from manager.trains import INSTALLER_IMAGE, RECORDS_URL

# Decision 74: the manager listens on 18367, on the host or LAN only, never behind a public proxy.
DEFAULT_PORT = 18367

# TBD: product naming for the installer and manager UI is an open item in the decision log.
# Everything that shows the name reads it from here, so the decision lands in one place.
PRODUCT_NAME = "OpenPrintHQ installer"


# A host name or an IPv4 or IPv6 address, as `hostname -I` or `hostname` prints it. Anything else is ignored,
# so a mistyped value never ends up inside the sign-in link.
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOST = re.compile(rf"^(?:{_LABEL}(?:\.{_LABEL})*|[0-9A-Fa-f:.]+)$")


def _host_address(value: str) -> str | None:
    """The machine's address for the sign-in link (B2). The first word only, since `hostname -I` lists every
    address; an IPv6 address goes in brackets, as a URL needs."""
    words = value.split()
    if not words:
        return None
    first = words[0].strip("[]")
    if len(first) > 253 or not _HOST.match(first):
        return None
    return f"[{first}]" if ":" in first else first


def _license_url(value: str | None) -> str:
    """Where the license agreement is published: the default unless set; ``off`` for the shipped text only."""
    if value is None or value == "":
        from manager.license import DEFAULT_LICENSE_URL

        return DEFAULT_LICENSE_URL
    return "" if value.lower() == "off" else value


def _record_url(value: str | None) -> str:
    """Where acceptances are recorded (B19): set in the published image when it is built; none otherwise."""
    return (value or "").strip()


_TIME = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def _update_check(value: str) -> str:
    """The daily moment the release trains are read, ``HH:MM Zone/Name``; anything else is the default."""
    at, _, zone = value.strip().partition(" ")
    try:
        ZoneInfo(zone.strip() or "missing")
    except (OSError, ValueError, KeyError):
        return Settings.update_check
    return f"{at} {zone.strip()}" if _TIME.match(at) else Settings.update_check


def _update_window(value: str) -> tuple[str, str]:
    """The hours automatic updates are installed in, ``HH:MM-HH:MM`` within one day."""
    begin, _, end = value.strip().partition("-")
    if _TIME.match(begin) and _TIME.match(end) and begin < end:
        return begin, end
    return Settings.update_window


def _own_container() -> str | None:
    """Inside a container, Docker sets the host name to the container's short ID, which the Docker API
    accepts as a name. Outside one there is nothing to join to the stack network."""
    if not Path("/.dockerenv").exists():
        return None
    try:
        return Path("/etc/hostname").read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


@dataclass(frozen=True)
class Settings:
    bind: str
    port: int
    data_dir: Path
    # The host's `docker compose version --short`, from the documented start command (V1-PRE-01).
    compose_version: str | None = None
    # The address people use to reach this machine, from the documented start command, so the sign-in link
    # can be opened as printed. The manager cannot see it from inside its container.
    host_address: str | None = None
    self_container: str | None = None
    # Resume an apply that a restart interrupted, as soon as the manager starts (V1-MGR-05).
    resume_apply: bool = True
    # Another ACME server for the managed proxy's public certificates, such as ZeroSSL, or a test server.
    acme_server: str = ""
    acme_server_tls_verify: bool = True
    acme_email: str = ""
    # A public reachability checker's address (V2-CF-05). Unset: reach.outside shows a command to run.
    reach_checker: str = ""
    # The license agreement's published text (B15), and the service that records acceptances (B16, B19).
    # Empty: the shipped text only, and nothing can be accepted.
    license_url: str = ""
    license_record_url: str = ""
    # The record service's public key, for tests only: a source build run by the build stage's own record
    # service. A compiled (published) build ignores it and trusts only the key it ships with (B19).
    license_record_key: str = ""
    # The hour, in the manager's time zone (TZ, UTC by default), after which the nightly backup runs.
    backup_hour: int = 3
    # Run the nightly backup schedule. Off in tests that drive it by hand.
    backup_schedule: bool = True
    # The built installer screens, served on the manager's own port. Set in the images; unset means API only.
    ui_dir: Path | None = None
    # People's OrcaSlicer desktops (V2-ORCA-09): how long one runs with nobody connected, and how often the
    # manager looks. 0 turns the looking off, in tests that drive it by hand.
    desktop_idle_seconds: int = 86400
    desktop_tick_seconds: int = 60
    # After the install, the manager's own port answers this machine only (B45). Off for the screens' tests,
    # whose browser is on another container.
    lock_after_install: bool = True
    # The release trains (V2-TRAIN-01, docs/release-trains.md): where their records are read and the one image
    # they may name; the daily moment they are read, after the time a build that passed is published; and the
    # hours, on the owner's clock, an automatic update is installed in.
    releases_url: str = RECORDS_URL
    releases_image: str = INSTALLER_IMAGE
    update_check: str = "04:30 America/Chicago"
    update_window: tuple[str, str] = ("04:30", "08:00")
    # Look at the updates every few seconds. Off in tests that drive it by hand.
    updates: bool = True

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        return cls(
            bind=env.get("AHI_BIND", "0.0.0.0"),
            port=int(env.get("AHI_PORT", str(DEFAULT_PORT))),
            data_dir=Path(env.get("AHI_DATA_DIR", "/data")),
            compose_version=env.get("AHI_HOST_COMPOSE_VERSION") or None,
            host_address=_host_address(env.get("AHI_HOST_ADDRESS", "")),
            self_container=env.get("AHI_SELF_CONTAINER") or _own_container(),
            resume_apply=env.get("AHI_RESUME_APPLY", "1") != "0",
            acme_server=env.get("AHI_ACME_SERVER", ""),
            acme_server_tls_verify=env.get("AHI_ACME_SERVER_TLS_VERIFY", "true").lower() != "false",
            acme_email=env.get("AHI_ACME_EMAIL", ""),
            reach_checker=env.get("AHI_REACH_CHECKER", ""),
            license_url=_license_url(env.get("AHI_LICENSE_URL")),
            license_record_url=_record_url(env.get("AHI_LICENSE_RECORD_URL")),
            license_record_key=(env.get("AHI_LICENSE_RECORD_KEY") or "").strip(),
            backup_hour=int(env.get("AHI_BACKUP_HOUR", "3")),
            backup_schedule=env.get("AHI_BACKUP_SCHEDULE", "1") != "0",
            ui_dir=Path(env["AHI_UI_DIR"]) if env.get("AHI_UI_DIR") else None,
            desktop_idle_seconds=int(env.get("AHI_DESKTOP_IDLE_SECONDS", "86400")),
            desktop_tick_seconds=int(env.get("AHI_DESKTOP_TICK_SECONDS", "60")),
            lock_after_install=env.get("AHI_LOCK_AFTER_INSTALL", "1") != "0",
            releases_url=env.get("AHI_RELEASES_URL") or RECORDS_URL,
            releases_image=env.get("AHI_RELEASES_IMAGE") or INSTALLER_IMAGE,
            update_check=_update_check(env.get("AHI_UPDATE_CHECK", "")),
            update_window=_update_window(env.get("AHI_UPDATE_WINDOW", "")),
            updates=env.get("AHI_UPDATES", "1") != "0",
        )

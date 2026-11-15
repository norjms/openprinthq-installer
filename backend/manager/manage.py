"""Where the installer is reached from (B45).

Before the install, the installer is on its own port: there is no name or certificate yet. Once it is done,
the installer is reached under the hub's name, at /manage, through the installation's proxy: Authelia lets the
hub's admins in, and the proxy tells the manager so with a secret from its environment (``X-Ahi-Manage``),
which nothing else on the network can send. Its own port then answers only this machine (a request from the
machine itself, or from Docker's gateway for this container, which is how the host reaches it), unless the
owner opens it for a while from the machine (``signin-link --direct``), for when the hub cannot be reached.

The screens and the API are always under /manage, on the port and through the proxy alike.
"""

import hmac
import ipaddress
import time
from pathlib import Path

from manager import caddy
from manager import components as comp
from manager.authelia import ADMIN_GROUP

PREFIX = comp.MANAGE_PATH
OPEN_FILE = "direct-open-until"
OPEN_SECONDS = 30 * 60


def strip(path: str) -> str | None:
    """The path without /manage, or None when it is not under /manage."""
    if path == PREFIX or path.startswith(PREFIX + "/"):
        return path[len(PREFIX) :] or "/"
    return None


def via_hub(headers: dict[str, str], secret: str | None) -> bool:
    """Whether a request came through the installation's proxy, as a hub admin Authelia let in."""
    sent = headers.get(caddy.MANAGE_HEADER.lower(), "")
    if not secret or not sent or not hmac.compare_digest(sent.encode(), secret.encode()):
        return False
    groups = {g.strip() for g in headers.get("remote-groups", "").split(",")}
    return ADMIN_GROUP in groups and bool(headers.get("remote-user", "").strip())


ROUTES = Path("/proc/net/route")


def gateways(routes: str) -> set[str]:
    """Docker's gateways for this container, from its route table: the default route's, and the first address
    of each network it is on, which Docker gives the host. A request from the host itself, or to a published
    port, comes from one of them. Read on each request, as the manager joins the stack network after it starts
    and its default route then moves there (found on the OCI beta)."""
    found: set[str] = set()
    for line in routes.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 8:
            continue
        try:
            dest, gateway, mask = (
                int.from_bytes(bytes.fromhex(x), "little") for x in (parts[1], parts[2], parts[7])
            )
        except ValueError:
            continue
        if gateway:
            found.add(str(ipaddress.IPv4Address(gateway)))
        elif mask:
            found.add(str(ipaddress.IPv4Address((dest & mask) + 1)))
    return found


def _routes() -> str:
    try:
        return ROUTES.read_text()
    except OSError:
        return ""


def from_this_machine(client: str | None) -> bool:
    if not client:
        return False
    if client == "testclient":
        return True  # Starlette's test client, which has no address; a real request always has one
    try:
        if ipaddress.ip_address(client).is_loopback:
            return True
    except ValueError:
        return False
    return client in gateways(_routes())


def open_until(data_dir: Path) -> float:
    try:
        return float((data_dir / OPEN_FILE).read_text().strip())
    except (OSError, ValueError):
        return 0.0


def open_direct(data_dir: Path, now: float | None = None) -> float:
    """Opens the installer's own port to the network for OPEN_SECONDS (break-glass)."""
    until = (now if now is not None else time.time()) + OPEN_SECONDS
    (data_dir / OPEN_FILE).write_text(f"{until}\n")
    return until

"""Where the installer is reached from (B45).

Before the install, the installer is on its own port: there is no name or certificate yet. Once it is done,
the installer is reached under the hub's name, at /manage, through the installation's proxy: Authelia lets the
hub's admins in, and the proxy tells the manager so with a secret from its environment (``X-Ahi-Manage``),
which nothing else on the network can send. Its own port then answers only this machine (a request from the
machine itself, or from Docker's gateway for this container, which is how the host reaches it), unless the
owner opens it for a while from the machine (``signin-link --direct``), for when the hub cannot be reached.

A reverse proxy the user already runs carries no such secret. There the manager asks Authelia itself, with the
browser's own cookie, whether this is a hub admin (V2-MANAGE-04), so nothing the proxy says is believed.

The screens and the API are always under /manage, on the port and through the proxy alike.
"""

import hmac
import ipaddress
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx

from manager import caddy
from manager import components as comp
from manager.authelia import ADMIN_GROUP

log = logging.getLogger("manager.api")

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


@dataclass(frozen=True)
class Asked:
    """Authelia's answer: a hub admin, or where the browser goes to sign in (or to read that it may not)."""

    admin: bool = False
    location: str | None = None


async def ask_authelia(
    host: str,
    method: str,
    uri: str,
    headers: dict[str, str],
    transport: httpx.AsyncBaseTransport | None = None,
) -> Asked:
    """What the managed proxy asks for every request to /manage, asked by the manager for a proxy that does
    not. ``host`` is the hub's name, never what the request claims beyond it."""
    ask = {
        "X-Forwarded-Method": method,
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": host,
        "X-Forwarded-Uri": uri,
        "Accept": headers.get("accept", "*/*"),
    }
    if headers.get("cookie"):
        ask["Cookie"] = headers["cookie"]
    url = f"http://{comp.AUTHELIA_HOST}:{comp.AUTHELIA_PORT}{comp.AUTH_PATH}/api/authz/forward-auth"
    try:
        async with httpx.AsyncClient(timeout=10, transport=transport, follow_redirects=False) as client:
            answer = await client.get(url, headers=ask)
    except httpx.HTTPError as exc:
        log.warning("Authelia did not answer for a request to the installer: %s", type(exc).__name__)
        return Asked()
    if answer.status_code == 200:
        groups = {g.strip() for g in answer.headers.get("remote-groups", "").split(",")}
        if ADMIN_GROUP in groups and answer.headers.get("remote-user", "").strip():
            return Asked(admin=True)
    if answer.status_code in (200, 403):
        return Asked(location=f"{comp.AUTH_PATH}/denied?app={quote(caddy.APP_NAMES[PREFIX])}")
    if answer.status_code in (302, 303, 307):
        return Asked(location=answer.headers.get("location"))
    return Asked(location=f"{comp.AUTH_PATH}/?rd={quote(f'https://{host}{PREFIX}/', safe='')}")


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

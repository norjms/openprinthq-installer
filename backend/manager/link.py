"""OpenPrintHQ Link for printers on another network (B33).

The Link server (``ahi-<install>-link-link-server``, norjms/openprinthq-link) runs on the stack network. A
printer site runs the site connector on one machine there; it pairs once with a code the manager makes through
the Link server's API, then keeps one connection out to ``wss://<hub>/link``, through the proxy, encrypted end
to end with keys pinned at pairing. Every printer the site reports gets a lasting address in ``LINK_PREFIX``
(198.18.0.0/15, reserved for testing, so it meets no home network), and the Link server carries any connection
to that address to the site, which opens it to the printer.

The farm's services that connect to printers reach those addresses through the Link server: each gets a route
for the range via the Link server's address on the stack network. Docker cannot give a container a route, so
the manager adds it with a privileged ``docker exec`` of ``ip route``, the one thing it does inside them, as
it does for the OrcaSlicer desktops' way out (manager.egress). A route is lost when its container restarts, so
the manager checks every minute and puts back any that is missing (``keep_routes``). The services keep their
own capabilities; only that command is privileged.
"""

import logging
import re
import threading
from collections.abc import Callable
from typing import Any

import httpx

from manager import components as comp
from manager.apply.engine import container_name
from manager.driver.base import Driver
from manager.errors import InstallerError
from manager.plan import Mode, Plan
from manager.secrets import SecretStore

log = logging.getLogger("manager.link")

TICK_SECONDS = 60
# Minutes a pairing code works, as the Link server makes them.
CODE_MINUTES = 30
# A site's id, as the Link server makes them.
SITE_ID = re.compile(r"^[0-9a-f]{1,64}\Z")


def server_container(plan: Plan) -> str:
    return container_name(plan, "link", comp.LINK_HOST)


def consumers(plan: Plan) -> list[str]:
    return [container_name(plan, component, service) for component, service in comp.LINK_CONSUMERS]


def route_in_place(text: str, via: str) -> bool:
    """Whether ``ip route show <range>`` printed the range's route through ``via``."""
    for line in text.splitlines():
        parts = line.split()
        if parts and parts[0] == comp.LINK_PREFIX and "via" in parts and parts[parts.index("via") + 1] == via:
            return True
    return False


def route_script(via: str) -> str:
    return f"ip route replace {comp.LINK_PREFIX} via {via}"


def keep_routes(plan: Plan, driver: Driver) -> list[str]:
    """Puts the route to the Link server in every farm service that is running without it. Returns the
    containers it set up; a container not running, or the Link server without an address yet, is left for the
    next check."""
    if comp.link_mode(plan) is not Mode.MANAGED:
        return []
    from manager.apply.engine import network_name

    via = driver.address(server_container(plan), network_name(plan))
    if not via:
        return []
    done = []
    for name in consumers(plan):
        found = driver.inspect(name)
        if found is None or not found.running:
            continue
        try:
            code, text = driver.exec(name, ("ip", "route", "show", comp.LINK_PREFIX))
            if code == 0 and route_in_place(text, via):
                continue
            code, out = driver.exec(name, ("sh", "-c", route_script(via)), privileged=True, user="root")
        except InstallerError as exc:
            log.warning("could not route printer sites for %s: %s", name, exc)
            continue
        if code != 0:
            log.warning("could not route printer sites for %s: %s", name, out[-300:])
            continue
        log.info("%s reaches printer sites through the Link server at %s", name, via)
        done.append(name)
    return done


def _call(
    http: Callable[[], httpx.Client],
    secrets: SecretStore,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> Any:
    headers = {"Authorization": f"Bearer {secrets.get(comp.LINK_ADMIN_TOKEN)}"}
    try:
        with http() as client:
            response = client.request(method, f"{comp.link_api_url()}{path}", headers=headers, json=body)
    except httpx.HTTPError as exc:
        raise InstallerError("LINK_UNREACHABLE", f"{comp.link_api_url()}: {exc}") from exc
    if method == "DELETE" and response.status_code == 404:
        return None  # already gone: what was asked for
    if response.status_code != 200:
        raise InstallerError("LINK_UNREACHABLE", f"{path} answered {response.status_code}")
    return response.json()


def status(http: Callable[[], httpx.Client], secrets: SecretStore) -> dict[str, Any]:
    """The Link server's own account of the sites paired with it and their printers."""
    return dict(_call(http, secrets, "GET", "/api/status", None))


def pairing_code(http: Callable[[], httpx.Client], secrets: SecretStore, name: str = "") -> str:
    """A new one-time code for a site to pair with. The Link server keeps only its hash."""
    made = _call(http, secrets, "POST", "/api/pairing-codes", {"name": name})
    return str(made["code"])


def remove_site(http: Callable[[], httpx.Client], secrets: SecretStore, site_id: str) -> None:
    """Ends one printer site's access: the Link server drops its connection, with everything through it, now
    and refuses its key from then on. A site that is already gone counts as removed."""
    if not SITE_ID.match(site_id):
        raise InstallerError("LINK_SITE_UNKNOWN", site_id[:40])
    _call(http, secrets, "DELETE", f"/api/sites/{site_id}", None)


def docker_command(hub_url: str, code: str) -> str:
    """The command that runs the site connector on a Linux machine with Docker at the printer site. Host
    networking, so it hears printers announce themselves."""
    return (
        "docker run -d --name artisanhub-link --restart unless-stopped --network host "
        f"-e LINK_HUB={hub_url} -e LINK_PAIR_CODE={code} -v artisanhub-link:/data {comp.LINK_SITE_IMAGE}"
    )


def commands(hub_url: str, code: str) -> list[dict[str, str]]:
    """What pairs a site on each kind of computer: what to do first, and the one line to run. Windows and the
    Mac are installed from the releases page; the line then gives Link the hub's address and the code, also
    on a computer that was paired before (V2-LINK-04)."""
    windows = (
        '$d="$env:ProgramData\\OpenPrintHQ Link"; '
        f"Set-Content \"$d\\config.ini\" '[link]','hub={hub_url}','code={code}'; "
        'Remove-Item "$d\\site.json" -ErrorAction Ignore; Restart-Service OpenPrintHQLink'
    )
    return [
        {
            "id": "windows",
            "label": "Windows",
            "first": (
                "Download Link and run its installer. Then right-click Start, choose Terminal (Admin) or "
                "Windows PowerShell (Admin), and run this:"
            ),
            "command": windows,
        },
        {
            "id": "mac",
            "label": "Mac",
            "first": "Download Link and open its installer. Then open Terminal and run this:",
            "command": f"sudo openprinthq-link connect {hub_url} {code}",
        },
        {
            "id": "docker",
            "label": "Linux with Docker",
            "first": "Nothing to download. Run this:",
            "command": docker_command(hub_url, code),
        },
    ]


def describe(found: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """The connected sites, and one line per printer reachable through them: its name, its site and its
    address there. Not the 198.18 address the Link server gives it, which nobody needs to see (B43)."""
    connected = [s for s in found.get("sites", []) if s.get("connected")]
    lines = []
    for site in connected:
        for p in site.get("printers", []):
            if not p.get("online"):
                continue
            what = p.get("name") or p.get("model") or p.get("family") or "printer"
            lines.append(f"{what} at {site.get('name')}")
    return connected, lines


# The OrcaSlicer desktops know Link's printers by name (B46): <printer>.<site>.link, as the Link server last
# reported them, kept here by the minute's check for the desktops' own.
DOMAIN = "link"
HOSTS: list[tuple[str, str]] = []


def _slug(text: str) -> str:
    out = "".join(c if c.isalnum() else "-" for c in text.lower().strip())
    return "-".join(p for p in out.split("-") if p)[:40] or "printer"


def printer_names(found: dict[str, Any]) -> dict[str, str]:
    """Each Link printer's name for the desktops, by its 198.18 address: <printer>.<site>.link."""
    names: dict[str, str] = {}
    taken: set[str] = set()
    for site in found.get("sites", []):
        for p in sorted(site.get("printers", []), key=lambda p: str(p.get("overlay"))):
            address = str(p.get("overlay") or "")
            if not address:
                continue
            printer = _slug(str(p.get("name") or p.get("model") or p.get("family") or ""))
            where = f"{_slug(str(site.get('name') or 'site'))}.{DOMAIN}"
            name, n = f"{printer}.{where}", 2
            while name in taken:
                name, n = f"{printer}-{n}.{where}", n + 1
            taken.add(name)
            names[address] = name
    return names


class Upkeep:
    """Every minute, the farm's routes to the Link server (``keep_routes``)."""

    def __init__(self, installer: Any) -> None:
        self.installer = installer
        self._stop = threading.Event()

    def tick(self) -> None:
        state = self.installer.load()
        if state.plan is None or not state.hub_setup_done:
            return
        keep_routes(state.plan, self.installer.driver())
        # The printers' names for the OrcaSlicer desktops (B46).
        if comp.orcaslicer_mode(state.plan) is Mode.MANAGED:
            ctx = self.installer._ctx(state)  # noqa: SLF001
            if ctx.secrets.has(comp.LINK_ADMIN_TOKEN):
                try:
                    found = status(ctx.http, ctx.secrets)
                except InstallerError:
                    return
                HOSTS[:] = sorted((n, a) for a, n in printer_names(found).items())

    def start_ticker(self, interval: float = TICK_SECONDS) -> threading.Thread:
        def loop() -> None:
            while not self._stop.wait(interval):
                try:
                    self.tick()
                except Exception:  # noqa: BLE001 - the ticker must outlive any one failure
                    log.exception("keeping the routes to printer sites failed")

        thread = threading.Thread(target=loop, name="link", daemon=True)
        thread.start()
        return thread

    def stop_ticker(self) -> None:
        self._stop.set()

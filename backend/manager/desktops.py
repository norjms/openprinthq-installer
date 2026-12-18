"""A desktop per person: OrcaSlicer in the browser, one desktop for each person (V2-ORCA-09, V2-ORCA-10).

With the plan's ``desktops`` option at ``per-person`` (manager.components), nobody shares the desktop. Each
person gets their own container, ``ahi-<install>-orcaslicer-desk-<login>``, with their own settings volume as
``/config`` (``ahi-<install>-orcaslicer-home-<login>``) and the other mounts ``desktop_mounts`` gives them, on
a network of their own, ``ahi-<install>-orcaslicer-desk-<login>-net``: internal, with only the proxy on it
besides the desktop, where the hub's name is the proxy. That network's subnet is a slice of one range (the
pool, recorded at every apply), and the proxy refuses the whole range everything but the farm's print host,
as it refuses the shared desktop's network (V2-ORCA-06). The manager starts a desktop when its person first
opens ``/apps/orcaslicer``, parks it when nobody is on it (manager.parking), and removes the container
(never the volume) once nobody has been connected to it for ``IDLE_SECONDS``, a day. A desktop is made
again at each start, so a change of groups, and of the folders they give (step 3), takes effect at the next
start.

How a start is asked for, and why only the right person can ask (the gate): the proxy sends a person to
their own desktop by the login Authelia gives it, ``orcaslicer-desk-<login>:3000`` on that person's network.
When there is none, the proxy shows the manager's "Starting your desktop" page instead, which asks the
manager to start it. The manager listens for that on a second port, ``DESKTOP_GATE_PORT``, bound only to its
address on the gate network, an internal network with nothing on it but the manager and the proxy. The
proxy forwards there only ``/apps/orcaslicer/_desktop``, after Authelia has said yes, with the login headers
taken off what the browser sent and set from Authelia's answer. So the login the gate sees is Authelia's,
and nothing but the proxy can reach the gate; the gate itself checks the login and its groups in LLDAP again
before it starts anything, and answers for that login alone. The gate's calls start, stop or describe
desktops and nothing else: no plan, no secret, no other manager call is reachable through it. A person's
desktop cannot reach the gate (it is not on the gate network, and the proxy refuses its range) nor any other
person's desktop (each is alone on its network with the proxy).
"""

import concurrent.futures
import ipaddress
import json
import logging
import re
import socket
import tarfile
import threading
import time
from collections.abc import Callable
from io import BytesIO
from typing import Any

from manager import authelia, egress, gpu, orca_certs
from manager import components as comp
from manager import desktop_mounts as dm
from manager.apply.engine import container_name as stack_container
from manager.apply.engine import own_network_name, prefix
from manager.desktop_apps import CATALOG as APP_CATALOG
from manager.desktop_apps import DesktopApp
from manager.driver.base import (
    COMPONENT_LABEL,
    DESKTOP_LABEL,
    INSTALL_LABEL,
    ContainerSpec,
    Driver,
    HostInfo,
    Mount,
    install_labels,
)
from manager.errors import InstallerError, lookup
from manager.hubclient import HubClient
from manager.plan import Plan
from manager.plan.models import Mode
from manager.preflight import parse_version
from manager.secrets import SecretStore
from manager.state import write_atomic

log = logging.getLogger("manager.desktops")

GIB = 1024**3
# A machine sold with 8 GB reports a little less than that to Docker; 7 GiB or more counts.
PER_PERSON_MIN_MEMORY = 7 * GIB
# Each person's outbox is a folder of one volume, mounted on its own: Docker Engine 26 and newer.
PER_PERSON_MIN_ENGINE = (26, 0)
# What a running desktop is counted at, what is left for the rest of the stack, and the most a desktop may
# use before Docker stops it.
DESKTOP_MEMORY = 1536 * 1024**2
STACK_RESERVE = 2 * GIB
DESKTOP_LIMIT = 3 * GIB
SHM_SIZE = 1 * GIB
# A person's desktop is parked when idle (manager.parking) and taken away after a day without anyone on it.
IDLE_SECONDS = 24 * 60 * 60
TICK_SECONDS = 60
# The ranges a pool may come from: none of Docker's own defaults, each a /20 of 256 people's networks.
POOL_CANDIDATES = tuple(f"10.{a}.{b}.0/20" for a in (250, 251, 252, 253) for b in range(0, 256, 16))
PERSON_PREFIX = 28
OWNER_GROUPS = frozenset({authelia.ADMIN_GROUP})
# Who may open the desktop at all: the same groups Authelia lets through (V2-ORCA-05).
ALLOWED_GROUPS = frozenset({authelia.ADMIN_GROUP, authelia.OPHQ_OWNER_GROUP, authelia.ORCASLICER_GROUP})
STATE_FILE = "desktops.json"
# OrcaSlicer, the first app: every name and default below is its own unless an app is given
# (manager.desktop_apps).
ORCA = APP_CATALOG["orcaslicer"]


def allowed_groups(app: DesktopApp) -> frozenset[str]:
    """Who may open an app's desktop: the owners and the app's own group, as Authelia lets through."""
    return frozenset({authelia.ADMIN_GROUP, authelia.OPHQ_OWNER_GROUP, app.group})


# What the desktop knows about its own connections: its TCP tables.
TCP_TABLES = ("sh", "-c", "cat /proc/net/tcp /proc/net/tcp6 2>/dev/null; true")


# The desktop's web server listens before its page is in place and answers 404 until then, so a desktop is
# ready only once its page and its health check answer, under its path (SUBFOLDER). Exit 127 means no curl
# in the image: listening has to do.
def serving(app: DesktopApp) -> tuple[str, ...]:
    return (
        "sh",
        "-c",
        f"curl -fsS -o /dev/null --max-time 3 http://127.0.0.1:{comp.ORCASLICER_PORT}{app.path}/"
        f" && curl -fsS -o /dev/null --max-time 3"
        f" http://127.0.0.1:{comp.ORCASLICER_PORT}{app.path}/api/health",
    )


SERVING = serving(ORCA)


# Names


def checked(uid: str) -> str:
    return dm.checked_name("person", uid)


def desk_prefix(plan: Plan, app: DesktopApp = ORCA) -> str:
    """What every person's desktop container and network of an app starts with."""
    return f"{prefix(plan)}-{app.id}-desk-"


def container_name(plan: Plan, uid: str, app: DesktopApp = ORCA) -> str:
    return f"{desk_prefix(plan, app)}{checked(uid)}"


def network_name(plan: Plan, uid: str, app: DesktopApp = ORCA) -> str:
    return f"{desk_prefix(plan, app)}{checked(uid)}-net"


def alias(uid: str, app: DesktopApp = ORCA) -> str:
    return f"{app.desk_alias}{checked(uid)}"


def _home_source(uid: str, app: DesktopApp) -> str:
    return f"person:{uid}" if app.id == "orcaslicer" else f"home:{app.id}/{uid}"


def home_volume(plan: Plan, uid: str, app: DesktopApp = ORCA) -> str:
    return dm.volume_name(plan, _home_source(checked(uid), app))


def home_prefix(plan: Plan, app: DesktopApp = ORCA) -> str:
    return dm.volume_name(plan, _home_source("x", app))[:-1]


def gate_network(plan: Plan, app: DesktopApp = ORCA) -> str:
    return own_network_name(plan, app.gate_network)


def gate_alias(app: DesktopApp = ORCA) -> str:
    """The manager's name on an app's gate network. Each app's has its own, since the proxy is on all of
    them: OrcaSlicer's keeps the name it had."""
    return comp.DESKTOP_GATE_HOST if app.id == "orcaslicer" else f"{comp.DESKTOP_GATE_HOST}-{app.id}"


def proxy_container(plan: Plan) -> str:
    return f"{prefix(plan)}-proxy-{comp.CADDY_HOST}"


def shared_config_volume(plan: Plan, app: DesktopApp = ORCA) -> str:
    return dm.volume_name(plan, dm.SRC_CONFIG if app.id == "orcaslicer" else f"{app.id}:config")


# What the machine allows


def per_person_refused(host: HostInfo) -> str | None:
    """Why this machine cannot give each person a desktop, as a catalogue code, or None when it can."""
    if host.memory_bytes < PER_PERSON_MIN_MEMORY:
        return "ORCASLICER_PER_PERSON_NEEDS_MEMORY"
    found = parse_version(host.engine_version)
    if found is None or found < PER_PERSON_MIN_ENGINE:
        return "ORCASLICER_PER_PERSON_NEEDS_DOCKER"
    return None


def refused_by_preflight(results: dict[str, Any]) -> str | None:
    """``per_person_refused`` from what preflight found: the memory and Docker Engine checks' details."""
    from manager.preflight import GB

    memory = results.get("preflight.memory")
    engine = results.get("preflight.docker_engine")
    try:
        total = int(float((memory.detail if memory else "").split()[0]) * GB)
    except (ValueError, IndexError):
        total = 0
    return per_person_refused(HostInfo(engine_version=engine.detail if engine else "", arch="", os="",
                                       root_dir="", memory_bytes=total))  # fmt: skip


def default_desktops(host: HostInfo) -> str:
    return comp.DESKTOPS_SHARED if per_person_refused(host) else comp.DESKTOPS_PER_PERSON


def capacity(host: HostInfo) -> int:
    """How many desktops may run at once: what the machine has beyond the stack, at DESKTOP_MEMORY each."""
    return max(1, int((host.memory_bytes - STACK_RESERVE) // DESKTOP_MEMORY))


# The pool of people's networks


def choose_pool(taken: list[str], host_address: str = "") -> str:
    """A range no network on this machine uses, nor this machine's own network."""
    used = []
    for subnet in taken:
        if subnet and ":" not in subnet:
            used.append(ipaddress.ip_network(subnet, strict=False))
    try:
        if host_address:
            used.append(ipaddress.ip_network(f"{host_address}/16", strict=False))
    except ValueError:
        pass
    for candidate in POOL_CANDIDATES:
        net = ipaddress.ip_network(candidate)
        if not any(net.overlaps(u) for u in used):
            return candidate
    raise InstallerError("ORCASLICER_DESKTOP_POOL_UNAVAILABLE", ", ".join(sorted(map(str, used)))[:300])


def person_subnet(pool: str, index: int) -> str:
    net = ipaddress.ip_network(pool)
    size = 2 ** (PERSON_PREFIX - net.prefixlen)
    if not 0 <= index < size:
        raise InstallerError("ORCASLICER_DESKTOP_POOL_FULL", pool)
    first = int(net.network_address) + index * 2 ** (32 - PERSON_PREFIX)
    return f"{ipaddress.ip_address(first)}/{PERSON_PREFIX}"


def record_pool(
    plan: Plan, driver: Driver, secrets: SecretStore, host_address: str = "", app: DesktopApp = ORCA
) -> bool:
    """Keep, or choose, the range people's desktop networks come from (V2-ORCA-09), recorded beside the
    secrets for the proxy's configuration. Kept while nothing else on the machine overlaps it. Returns
    whether the store changed."""
    if not comp.app_per_person(plan, app.id):
        if secrets.has(app.pool_ref):
            secrets.discard(app.pool_ref)
            return True
        return False
    # Every other network on the machine, another installation's desktops included: only this one's own
    # desktop networks come from the pool.
    others = [
        n.subnet
        for n in driver.list_networks({})
        if not (DESKTOP_LABEL in n.labels and n.labels.get(INSTALL_LABEL) == plan.install_id)
    ]
    # Every other app's people's range too: each app's desktops come out of a range of their own.
    others += [comp.app_pool(secrets, a) for a in APP_CATALOG.values() if a.id != app.id]
    current = comp.app_pool(secrets, app)
    if current:
        net = ipaddress.ip_network(current)
        if not any(net.overlaps(ipaddress.ip_network(s, strict=False)) for s in others if s and ":" not in s):
            return False
    secrets.put(app.pool_ref, choose_pool(others, host_address))
    return True


# What a desktop says about its port


def parse_tcp(text: str, port: int) -> tuple[bool, int]:
    """From /proc/net/tcp and tcp6: whether ``port`` is listening, and how many connections it has."""
    listening, connected = False, 0
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 4 or ":" not in fields[1]:
            continue
        try:
            local = int(fields[1].rsplit(":", 1)[1], 16)
        except ValueError:
            continue
        if local != port:
            continue
        if fields[3] == "0A":
            listening = True
        elif fields[3] == "01":
            connected += 1
    return listening, connected


def join_proxy(plan: Plan, driver: Driver) -> None:
    """The proxy on every person's desktop network: a new proxy container, after an apply, is not."""
    proxy = driver.inspect(proxy_container(plan))
    if proxy is None:
        return
    for n in driver.list_networks({INSTALL_LABEL: plan.install_id}):
        if DESKTOP_LABEL in n.labels and n.name not in proxy.networks:
            driver.connect(n.name, proxy.name, (plan.hostnames["hub"],))


# Internet for the desktops (V2-ORCA-13, manager.egress)

# How often the installation's own names are looked up again, and how long a look-up may take.
HAIRPIN_SECONDS = 600
HAIRPIN_TIMEOUT = 3.0
_hairpin: dict[tuple[str, ...], tuple[float, tuple[str, ...]]] = {}


def router_container(plan: Plan, app: DesktopApp = ORCA) -> str:
    return stack_container(plan, app.id, app.egress_host)


def shared_container(plan: Plan, app: DesktopApp = ORCA) -> str:
    return stack_container(plan, app.id, app.host)


def join_router(plan: Plan, driver: Driver, net: str, app: DesktopApp = ORCA) -> None:
    """The router on a person's desktop network, under no name: the desktop only routes through it."""
    router = driver.inspect(router_container(plan, app))
    if router is not None and net not in router.networks:
        driver.connect(net, router.name, ())


def router_ready(plan: Plan, driver: Driver, app: DesktopApp = ORCA) -> bool:
    """The router is running and its rules are loaded: nothing is routed through it before."""
    name = router_container(plan, app)
    state = driver.inspect(name)
    if state is None or not state.running:
        return False
    try:
        code, _ = driver.exec(name, egress.ROUTER_READY)
    except InstallerError:
        return False
    return code == 0


def _lookup(name: str) -> list[str]:
    try:
        return [i[4][0] for i in socket.getaddrinfo(name, 443, socket.AF_INET, socket.SOCK_STREAM)]
    except OSError:
        return []


def hairpin(plan: Plan, clock: Callable[[], float] = time.monotonic) -> tuple[str, ...]:
    """The public addresses the installation's own names have, which a desktop must not reach from the
    outside either (out of the machine and back in). Looked up at most every HAIRPIN_SECONDS, in time; a
    name that does not answer adds nothing, and the hub's name still goes to the proxy (/etc/hosts)."""
    names = tuple(sorted({h for h in plan.hostnames.values() if h}))
    now = clock()
    cached = _hairpin.get(names)
    if cached is not None and now - cached[0] < HAIRPIN_SECONDS:
        return cached[1]
    found: set[str] = set()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(names)))
    try:
        futures = [pool.submit(_lookup, n) for n in names]
        done, _ = concurrent.futures.wait(futures, timeout=HAIRPIN_TIMEOUT)
        for f in done:
            found.update(a for a in f.result() if egress.is_public(a))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    result = tuple(sorted(found))
    _hairpin[names] = (now, result)
    return result


def ensure_egress(plan: Plan, driver: Driver, box: str, net: str, app: DesktopApp = ORCA) -> bool:
    """A running desktop routed through the router, its own rules first; done again when its route or its
    marker is missing, as after it or Docker restarted. Nothing is done before the router's own rules are
    there, so a desktop that cannot be set up has no way out at all. Returns whether it is set up."""
    state = driver.inspect(box)
    if state is None or not state.running:
        return False
    if not router_ready(plan, driver, app):
        log.warning("the %s desktops' router is not ready; %s stays without internet for now", app.title, box)
        return False
    # OpenPrintHQ Link's printers (B46): through the Link server, which joins the desktop's network first.
    link_server = ""
    if comp.link_mode(plan) is Mode.MANAGED:
        from manager import link

        link_server = link.server_container(plan)
        server = driver.inspect(link_server)
        if server is not None and net not in server.networks:
            driver.connect(net, server.name, ())
    router = driver.address(router_container(plan, app), net)
    proxy = driver.address(proxy_container(plan), net)
    subnet = next(
        (n.subnet for n in driver.list_networks({INSTALL_LABEL: plan.install_id}) if n.name == net), ""
    )
    if not (router and proxy and subnet):
        log.warning("%s: the router or the proxy is not on %s yet; no internet for now", box, net)
        return False
    hub, extra = plan.hostnames["hub"], hairpin(plan)
    link_address = driver.address(link_server, net) if link_server else ""
    printers: tuple[tuple[str, str], ...] = ()
    if link_address:
        from manager import link

        printers = tuple(link.HOSTS)
    try:
        code, text = driver.exec(box, egress.CHECK)
    except InstallerError:
        return False
    if code == 0 and egress.in_place(text, router, subnet, hub, proxy, extra, link_address, printers):
        return True
    script = egress.desktop_script(subnet, router, hub, proxy, extra, link_address, printers)
    try:
        code, out = driver.exec(box, ("sh", "-c", script), privileged=True, user="root")
    except InstallerError as exc:
        log.warning("could not give %s its way out: %s", box, exc)
        return False
    if code != 0:
        log.warning("could not give %s its way out: %s", box, out[-400:])
        return False
    log.info("%s goes out through the router, public addresses only", box)
    return True


def keep_shared(plan: Plan, driver: Driver, app: DesktopApp = ORCA) -> bool:
    """The shared desktop's way out, when people share one."""
    if comp.app_mode(plan, app.id) is not Mode.MANAGED or comp.app_per_person(plan, app.id):
        return False
    net = own_network_name(plan, app.network)
    return ensure_egress(plan, driver, shared_container(plan, app), net, app)


def share_volumes(plan: Plan, driver: Driver) -> list[str]:
    """The slugs of the shared folders with a volume here (V2-ORCA-11)."""
    start = dm.share_prefix(plan)
    return sorted(
        v.name[len(start) :]
        for v in driver.list_volumes({INSTALL_LABEL: plan.install_id})
        if v.name.startswith(start)
    )


def homes(plan: Plan, driver: Driver, app: DesktopApp = ORCA) -> list[str]:
    """The logins with a desktop volume here, whether or not their desktop is running."""
    start = home_prefix(plan, app)
    found = []
    for volume in driver.list_volumes({INSTALL_LABEL: plan.install_id}):
        if volume.name.startswith(start):
            found.append(volume.name[len(start) :])
    return sorted(found)


class Desktops:
    """Starts, stops and describes people's desktops. One per manager; the gate and the ticker use it."""

    def __init__(
        self,
        installer: Any,
        clock: Callable[[], float] = time.time,
        idle_seconds: float = IDLE_SECONDS,
        directory: Callable[[SecretStore], Any] | None = None,
        app: DesktopApp = ORCA,
    ) -> None:
        self.installer = installer
        # The app these are desktops of (manager.desktop_apps): one Desktops for each.
        self.app = app
        self.clock = clock
        self.idle_seconds = idle_seconds
        self._directory = directory
        self.lock = threading.RLock()
        # When each running desktop last had a connection, by login. Lost with a restart: a desktop
        # running then counts from the restart.
        self.last_active: dict[str, float] = {}
        self.gate: Any = None
        self._stop = threading.Event()

    # Context

    def _context(self) -> tuple[Plan, SecretStore, Driver] | None:
        state = self.installer.load()
        plan = state.plan
        if plan is None or not state.hub_setup_done:
            return None
        return plan, self.installer.store.load_secrets(), self.installer.driver()

    def _per_person(self) -> tuple[Plan, SecretStore, Driver]:
        ctx = self._context()
        if ctx is None or not comp.app_per_person(ctx[0], self.app.id):
            raise InstallerError("ORCASLICER_DESKTOP_NOT_PER_PERSON")
        return ctx

    def _state_file(self) -> Any:
        name = STATE_FILE if self.app.id == "orcaslicer" else f"desktops-{self.app.id}.json"
        return self.installer.settings.data_dir / name

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self._state_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data.setdefault("people", {})
        return data

    def _save(self, data: dict[str, Any]) -> None:
        write_atomic(self._state_file(), json.dumps(data, indent=2, sort_keys=True))

    def _index(self, uid: str) -> int:
        data = self._load()
        people: dict[str, int] = data["people"]
        if uid not in people:
            used = set(people.values())
            people[uid] = next(i for i in range(len(used) + 1) if i not in used)
            self._save(data)
        return int(people[uid])

    # Who someone is

    def _directory_client(self, secrets: SecretStore) -> Any:
        if self._directory is not None:
            return self._directory(secrets)
        from manager.apply.runner import directory_client

        factory = getattr(self.installer, "_apply_overrides", {}).get("directory_client")
        return directory_client(secrets, factory)

    def person(self, secrets: SecretStore, uid: str) -> dict[str, Any] | None:
        """The login's name and groups in LLDAP, or None when there is no such login."""
        found = self._directory_client(secrets).user(uid)
        if found is None:
            return None
        groups = frozenset(g.get("displayName", "") for g in found.get("groups") or [])
        return {"uid": uid, "name": found.get("displayName") or uid, "groups": groups}

    def _people(self, secrets: SecretStore) -> dict[str, dict[str, Any]]:
        return {uid: {"name": name} for uid, name in self._directory_client(secrets).people().items()}

    def caller(self, uid: str) -> tuple[tuple[Plan, SecretStore, Driver], dict[str, Any]]:
        """The context and the person for a login the gate was given; refused when they may not use it."""
        ctx = self._per_person()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,62}", uid or ""):
            raise InstallerError("ORCASLICER_DESKTOP_NOT_ALLOWED", "no usable login")
        found = self.person(ctx[1], uid)
        if found is None or not (found["groups"] & allowed_groups(self.app)):
            raise InstallerError("ORCASLICER_DESKTOP_NOT_ALLOWED", uid)
        return ctx, found

    @staticmethod
    def is_owner(person: dict[str, Any]) -> bool:
        return bool(person["groups"] & OWNER_GROUPS)

    # Running desktops

    def _mine(self, container: Any) -> bool:
        """A person's desktop of this app (OrcaSlicer's from before the catalog carry its component too)."""
        return container.labels.get(COMPONENT_LABEL, "orcaslicer") == self.app.id

    def running(self, plan: Plan, driver: Driver) -> dict[str, Any]:
        """Running desktops of this app, by login."""
        out = {}
        for c in driver.list_containers({INSTALL_LABEL: plan.install_id}):
            uid = c.labels.get(DESKTOP_LABEL)
            if uid and c.running and self._mine(c):
                out[uid] = c
        return out

    def running_count(self, plan: Plan, driver: Driver) -> int:
        """Every app's running desktops: the machine's memory is shared by all of them. A parked desktop
        (manager.parking) does not count: its memory can go to swap."""
        parking = getattr(self.installer, "parking", None)
        return sum(
            1
            for c in driver.list_containers({INSTALL_LABEL: plan.install_id})
            if c.labels.get(DESKTOP_LABEL) and c.running and not (parking and parking.is_parked(c.name))
        )

    def _ready(self, driver: Driver, name: str) -> bool:
        try:
            code, text = driver.exec(name, TCP_TABLES)
        except InstallerError:
            return False
        if code != 0 or not parse_tcp(text, comp.ORCASLICER_PORT)[0]:
            return False
        try:
            code, _ = driver.exec(name, serving(self.app))
        except InstallerError:
            return False
        return code in (0, 127)

    def status(self, uid: str) -> dict[str, Any]:
        (plan, secrets, driver), person = self.caller(uid)
        name = container_name(plan, uid, self.app)
        current = driver.inspect(name)
        out: dict[str, Any] = {"person": uid, "owner": self.is_owner(person)}
        if current is not None and current.running:
            out["state"] = "ready" if self._ready(driver, name) else "starting"
            return out
        running = self.running(plan, driver)
        if self.running_count(plan, driver) >= capacity(driver.host_info()):
            out.update(state="busy", **self._busy(plan, secrets, running))
            return out
        out["state"] = "stopped"
        return out

    def _busy(self, plan: Plan, secrets: SecretStore, running: dict[str, Any]) -> dict[str, Any]:
        try:
            names = self._people(secrets)
        except InstallerError:
            names = {}
        now = self.clock()
        return {
            "running": [
                {
                    "person": uid,
                    "name": names.get(uid, {}).get("name", uid),
                    "idle_minutes": int((now - self.last_active.get(uid, now)) // 60),
                }
                for uid in sorted(running)
            ]
        }

    def start(self, uid: str) -> dict[str, Any]:
        (plan, secrets, driver), person = self.caller(uid)
        with self.lock:
            name = container_name(plan, uid, self.app)
            current = driver.inspect(name)
            if current is None or not current.running:
                running = self.running(plan, driver)
                if self.running_count(plan, driver) >= capacity(driver.host_info()):
                    return {"person": uid, "owner": self.is_owner(person), "state": "busy",
                            **self._busy(plan, secrets, running)}  # fmt: skip
                self._launch(plan, secrets, driver, uid, person["groups"])
            self.last_active[uid] = self.clock()
        return self.status(uid)

    def _launch(
        self, plan: Plan, secrets: SecretStore, driver: Driver, uid: str, groups: frozenset[str]
    ) -> None:
        app = self.app
        orca = app.id == "orcaslicer"
        pool = comp.app_pool(secrets, app)
        if not pool:
            raise InstallerError("ORCASLICER_DESKTOP_POOL_UNAVAILABLE", "not recorded yet")
        labels = install_labels(plan.install_id)
        name = container_name(plan, uid, app)
        if driver.inspect(name) is not None:
            driver.remove(name)  # stopped: made again, with today's mounts and groups
        net = self._network(plan, driver, uid, person_subnet(pool, self._index(uid)))
        self._join_proxy(plan, driver, net)
        join_router(plan, driver, net, app)
        driver.create_volume(home_volume(plan, uid, app), labels)
        if orca:
            # The farm engine's Bambu slicer certificate, for OrcaSlicer's Bambu Cloud (V2-ORCA-18).
            orca_certs.copy(plan, driver, home_volume(plan, uid, app), f"orcaslicer-certs-{uid}-seed")
        outbox = dm.volume_name(plan, dm.SRC_OUTBOX_PEOPLE)
        driver.create_volume(outbox, labels)
        self._own_folder(plan, driver, outbox, uid)
        if orca:
            # Their own folder of the inbox the farm sends files to (B49), made before it is mounted.
            inbox = dm.volume_name(plan, dm.SRC_INBOX_PEOPLE)
            driver.create_volume(inbox, labels)
            self._own_folder(plan, driver, inbox, uid)
        # Their web sign-ins, one folder of theirs for every app's desktop (OPHQ-163), made before it is
        # mounted.
        browser = dm.volume_name(plan, dm.SRC_BROWSER_PEOPLE)
        driver.create_volume(browser, labels)
        self._own_folder(plan, driver, browser, uid)
        shares = self._shares(secrets)
        extra = {} if orca else {"app_id": app.id}
        wanted = dm.desktop_mounts(plan, secrets, uid, groups, shares=shares, **extra)
        for m in wanted:
            if m.source.startswith("share:"):
                # A shared folder this person may use (V2-ORCA-11): its volume, made the first time anyone
                # needs it, with the folder desktops mount owned by the desktop's user.
                volume = dm.volume_name(plan, m.source)
                driver.create_volume(volume, labels)
                self._own_folder(plan, driver, volume, dm.SHARE_FILES)
        mounts = tuple(
            Mount(
                volume=dm.volume_name(plan, m.source),
                target=m.target,
                read_only=m.read_only,
                subpath=m.subpath,
            )  # fmt: skip
            for m in wanted
        )
        image = comp.app_image(plan, app.id)
        if not driver.image_present(image):
            driver.pull(image)
        card = gpu.desktop_gpu()
        spec = ContainerSpec(
            name=name,
            image=image,
            env=tuple(sorted({**comp._desktop_env(app, plan), **gpu.env(card)}.items())),
            network=net,
            aliases=(alias(uid, app),),
            mounts=mounts,
            labels=tuple(sorted({**labels, COMPONENT_LABEL: app.id, DESKTOP_LABEL: uid}.items())),
            # Started by the manager when its person opens it, never by Docker on its own.
            restart="no",
            shm_size=SHM_SIZE,
            memory=DESKTOP_LIMIT,
            gpus=card,
        )
        driver.create_container(spec.with_spec_label())
        driver.start(name)
        log.info("started the %s desktop of %s", app.title, uid)
        # Its way to the internet (V2-ORCA-13); the ticker tries again if the router is not ready yet.
        ensure_egress(plan, driver, name, net, app)

    def _shares(self, secrets: SecretStore) -> list[dict[str, Any]]:
        """The hub's shared folders, read with the hub key the manager already holds (step 3). The hub never
        calls the manager; the manager asks. A hub that cannot be asked starts the desktop without shared
        folders, logged, rather than not starting it."""
        try:
            hub = getattr(self.installer, "_hub", None) or HubClient(comp.hub_url())
            key = secrets.get(comp.HUB_API_KEY)
            if not key:
                log.warning("no hub key yet: starting the desktop without shared folders")
                return []
            return hub.shares(key)
        except InstallerError as exc:
            log.warning("the hub's shared folders could not be read (%s): starting without them", exc.code)
            return []

    # Shared folders on the installer's summary (V2-ORCA-12)

    def _hub(self) -> Any:
        return getattr(self.installer, "_hub", None) or HubClient(comp.hub_url())

    def _hub_shares(self, secrets: SecretStore) -> list[dict[str, Any]]:
        key = secrets.get(comp.HUB_API_KEY)
        if not key:
            raise InstallerError("ORCASLICER_SHARES_UNAVAILABLE", "no hub key yet")
        try:
            return self._hub().shares(key)
        except InstallerError as exc:
            raise InstallerError("ORCASLICER_SHARES_UNAVAILABLE", exc.code) from exc

    def shares_view(self) -> dict[str, Any]:
        """Every shared folder the hub lists or that has files here, and which the owner may remove the
        files of: those the hub marked for removal, and those the hub no longer knows."""
        plan, secrets, driver = self._per_person()
        on_disk = set(share_volumes(plan, driver))
        error = None
        try:
            listed = self._hub_shares(secrets)
        except InstallerError as exc:
            entry = lookup(exc.code)
            listed, error = [], {"code": exc.code, "message": entry.message, "check": list(entry.check)}
        rows = []
        for s in listed:
            slug = dm.share_slug(s)
            if slug is None:
                continue
            rows.append({"slug": slug, "name": dm.share_folder(s), "deleting": bool(s.get("deleting")),
                         "known": True, "files": slug in on_disk})  # fmt: skip
        known = {r["slug"] for r in rows}
        for slug in sorted(on_disk - known):
            if error is None:
                rows.append({"slug": slug, "name": slug, "deleting": True, "known": False, "files": True})
        return {"shares": rows, "error": error}

    def remove_share(self, slug: str, typed: str) -> dict[str, Any]:
        """Remove a shared folder's files, for good, after the owner typed its name: only one the hub
        marked for removal, or one it no longer knows. Then the hub is told to forget it. The manager never
        removes a share's files on its own, an apply included."""
        plan, secrets, driver = self._per_person()
        slug = dm.checked_name("share", slug)
        listed = {dm.share_slug(s): s for s in self._hub_shares(secrets)}
        share = listed.get(slug)
        on_disk = slug in share_volumes(plan, driver)
        if share is None and not on_disk:
            raise InstallerError("ORCASLICER_SHARE_NOT_FOUND", slug)
        if share is not None and not share.get("deleting"):
            raise InstallerError("ORCASLICER_SHARE_NOT_MARKED", slug)
        expected = dm.share_folder(share) if share is not None else slug
        if " ".join((typed or "").split()) != expected:
            raise InstallerError("ORCASLICER_SHARE_NAME_MISMATCH", slug)
        with self.lock:
            if on_disk:
                try:
                    driver.remove_volume(dm.volume_name(plan, f"share:{slug}"))
                except InstallerError as exc:
                    if exc.code == "DRIVER_OPERATION_FAILED":
                        raise InstallerError("ORCASLICER_SHARE_IN_USE", slug) from exc
                    raise
                log.info("removed the files of the shared folder %s", slug)
        if share is not None:
            try:
                self._hub().forget_share(secrets.get(comp.HUB_API_KEY), slug)
            except InstallerError as exc:
                raise InstallerError("ORCASLICER_SHARE_HUB_NOT_TOLD", f"{slug}: {exc.code}") from exc
        return self.shares_view()

    def _network(self, plan: Plan, driver: Driver, uid: str, subnet: str) -> str:
        net = network_name(plan, uid, self.app)
        found = next(
            (n for n in driver.list_networks({INSTALL_LABEL: plan.install_id}) if n.name == net), None
        )
        if found is not None and (found.subnet != subnet or not found.internal):
            self._drop_network(plan, driver, net)
            found = None
        if found is None:
            labels = {**install_labels(plan.install_id), DESKTOP_LABEL: uid}
            driver.create_network(net, labels, internal=True, subnet=subnet)
        return net

    def _join_proxy(self, plan: Plan, driver: Driver, net: str) -> None:
        """The proxy on a person's network, where the hub's name is the proxy, as on the shared desktop's."""
        proxy = driver.inspect(proxy_container(plan))
        if proxy is not None and net not in proxy.networks:
            driver.connect(net, proxy.name, (plan.hostnames["hub"],))

    def _drop_network(self, plan: Plan, driver: Driver, net: str) -> None:
        driver.disconnect(net, proxy_container(plan))
        driver.disconnect(net, router_container(plan, self.app))
        if comp.link_mode(plan) is Mode.MANAGED:
            from manager import link

            driver.disconnect(net, link.server_container(plan))
        driver.remove_network(net)

    def _own_folder(self, plan: Plan, driver: Driver, volume: str, uid: str) -> None:
        """The person's own folder of the people's outbox or inbox, owned by the desktop's user, made before
        it is mounted."""
        from manager.backups import helper

        buffer = BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            info = tarfile.TarInfo(uid)
            info.type, info.mode = tarfile.DIRTYPE, 0o755
            info.uid = info.gid = int(comp.ORCASLICER_UID)
            tar.addfile(info)
        buffer.seek(0)
        with helper(
            driver, plan.install_id, "orcaslicer-outbox-folder", mounts=(Mount(volume, "/o"),)
        ) as name:
            driver.copy_to(name, "/o", buffer)

    def stop(self, uid: str, by: str | None = None) -> dict[str, Any]:
        """Stop a desktop: its person's own, or anyone's by an owner."""
        if by is not None:
            (plan, _, driver), person = self.caller(by)
            if by != uid and not self.is_owner(person):
                raise InstallerError("ORCASLICER_DESKTOP_NOT_ALLOWED", f"{by} stopping {uid}")
        else:
            plan, _, driver = self._per_person()
        with self.lock:
            self._remove(plan, driver, checked(uid))
        return {"person": uid, "state": "stopped"}

    def _remove(self, plan: Plan, driver: Driver, uid: str) -> None:
        name = container_name(plan, uid, self.app)
        if driver.inspect(name) is not None:
            driver.remove(name)
            log.info("stopped the %s desktop of %s", self.app.title, uid)
        net = network_name(plan, uid, self.app)
        if any(n.name == net for n in driver.list_networks({INSTALL_LABEL: plan.install_id})):
            self._drop_network(plan, driver, net)
        self.last_active.pop(uid, None)

    # People's desktop files (V2-ORCA-10)

    def list_homes(self, by: str) -> list[dict[str, Any]]:
        (plan, secrets, driver), person = self.caller(by)
        if not self.is_owner(person):
            raise InstallerError("ORCASLICER_DESKTOP_NOT_ALLOWED", f"{by} listing desktops")
        people = self._people(secrets)
        running = self.running(plan, driver)
        return [
            {
                "person": uid,
                "name": people.get(uid, {}).get("name", uid),
                "current": uid in people,
                "running": uid in running,
            }
            for uid in homes(plan, driver, self.app)
        ]

    def remove_home(self, uid: str, by: str) -> list[dict[str, Any]]:
        """An owner removes a person's desktop and its files, after confirming on People."""
        (plan, _, driver), person = self.caller(by)
        if not self.is_owner(person):
            raise InstallerError("ORCASLICER_DESKTOP_NOT_ALLOWED", f"{by} removing {uid}")
        uid = checked(uid)
        if uid not in homes(plan, driver, self.app):
            raise InstallerError("ORCASLICER_DESKTOP_NOT_FOUND", uid)
        with self.lock:
            self._remove(plan, driver, uid)
            driver.remove_volume(home_volume(plan, uid, self.app))
            data = self._load()
            if data["people"].pop(uid, None) is not None:
                self._save(data)
        log.info("%s removed the %s desktop files of %s", by, self.app.title, uid)
        return self.list_homes(by)

    # Keeping up

    def tick(self) -> None:
        """Every minute: stop desktops idle for IDLE_SECONDS, take away those that stopped on their own, and
        keep the proxy on every running desktop's network (a new proxy container is not)."""
        ctx = self._context()
        if ctx is None:
            return
        plan, _, driver = ctx
        if not comp.app_per_person(plan, self.app.id):
            self._remove_all(plan, driver)
            keep_shared(plan, driver, self.app)
            return
        now = self.clock()
        with self.lock:
            for c in driver.list_containers({INSTALL_LABEL: plan.install_id}):
                uid = c.labels.get(DESKTOP_LABEL)
                if not uid or not self._mine(c):
                    continue
                if not c.running:
                    self._remove(plan, driver, uid)
                    continue
                try:
                    _, text = driver.exec(c.name, TCP_TABLES)
                    connected = parse_tcp(text, comp.ORCASLICER_PORT)[1]
                except InstallerError:
                    connected = 0
                if connected:
                    self.last_active[uid] = now
                elif now - self.last_active.setdefault(uid, now) >= self.idle_seconds:
                    log.info("the %s desktop of %s has been idle; stopping it", self.app.title, uid)
                    self._remove(plan, driver, uid)
                    continue
                net = network_name(plan, uid, self.app)
                self._join_proxy(plan, driver, net)
                join_router(plan, driver, net, self.app)
                ensure_egress(plan, driver, c.name, net, self.app)

    def _remove_all(self, plan: Plan, driver: Driver) -> None:
        with self.lock:
            for c in driver.list_containers({INSTALL_LABEL: plan.install_id}):
                uid = c.labels.get(DESKTOP_LABEL)
                if uid and self._mine(c):
                    self._remove(plan, driver, uid)
            start = desk_prefix(plan, self.app)
            for n in driver.list_networks({INSTALL_LABEL: plan.install_id}):
                if DESKTOP_LABEL in n.labels and n.name.startswith(start):
                    self._drop_network(plan, driver, n.name)

    def reconcile(self) -> None:
        """At start, and after every apply: the gate up or down with the mode, the shared desktop's settings
        carried over to the owner's own the first time, and the desktops kept up."""
        ctx = self._context()
        if ctx is None:
            self.stop_gate()
            return
        plan, _, driver = ctx
        if not comp.app_per_person(plan, self.app.id):
            self.stop_gate()
            self._remove_all(plan, driver)
            self._leave_gate(plan, driver)
            keep_shared(plan, driver, self.app)
            return
        self.migrate(plan, driver)
        self.start_gate(plan, driver)
        self.tick()

    def migrate(self, plan: Plan, driver: Driver) -> bool:
        """Going from a shared desktop to one per person: the shared desktop's settings become the owner's
        own, copied, never moved. The shared volume stays until the next full backup that has the owner's
        copy (``after_backup``)."""
        data = self._load()
        if data.get("migrated"):
            return False
        volumes = {v.name for v in driver.list_volumes({INSTALL_LABEL: plan.install_id})}
        shared, owner = shared_config_volume(plan, self.app), home_volume(plan, comp.owner(plan), self.app)
        if shared in volumes and owner not in volumes:
            from manager.backups import helper

            driver.create_volume(owner, install_labels(plan.install_id))
            mounts = (Mount(shared, "/from", read_only=True), Mount(owner, "/to"))
            image = comp.app_image(plan, self.app.id)
            copy = ("-c", "cp -a /from/. /to/")
            with helper(
                driver, plan.install_id, f"{self.app.id}-desk-copy", image=image, command=copy,
                entrypoint=("sh",), mounts=mounts,
            ) as name:  # fmt: skip
                driver.start(name)
                if driver.wait(name, timeout=1800) != 0:
                    raise InstallerError("ORCASLICER_DESKTOP_COPY_FAILED", shared)
            data["shared_kept"] = True
            log.info("copied the shared %s desktop's settings to the owner's own", self.app.title)
        data["migrated"] = True
        self._save(data)
        return True

    def after_backup(self, tier: str) -> bool:
        """After a full backup that holds the owner's copy, the shared desktop's settings volume goes."""
        if tier != "full":
            return False
        ctx = self._context()
        data = self._load()
        if ctx is None or not comp.app_per_person(ctx[0], self.app.id) or not data.get("shared_kept"):
            return False
        plan, _, driver = ctx
        shared = shared_config_volume(plan, self.app)
        if any(v.name == shared for v in driver.list_volumes({INSTALL_LABEL: plan.install_id})):
            driver.remove_volume(shared)
            log.info(
                "removed the shared %s desktop's settings, now in the owner's own and backed up",
                self.app.title,
            )
        data["shared_kept"] = False
        self._save(data)
        return True

    # The gate

    def _self(self) -> str | None:
        return self.installer.settings.self_container

    def start_gate(self, plan: Plan, driver: Driver) -> None:
        me = self._self()
        if not me:
            return  # not in a container (development): nothing can reach a gate
        net = gate_network(plan, self.app)
        state = driver.inspect(me)
        if state is None:
            return
        if net not in state.networks:
            driver.connect(net, me, (gate_alias(self.app),))
        address = driver.address(me, net)
        if not address:
            raise InstallerError("ORCASLICER_GATE_UNAVAILABLE", net)
        if self.gate is not None and self.gate.address == address and self.gate.alive():
            return
        self.stop_gate()
        from manager.desktop_gate import GateServer

        self.gate = GateServer(self, address, comp.DESKTOP_GATE_PORT)
        self.gate.start()

    def stop_gate(self) -> None:
        if self.gate is not None:
            self.gate.stop()
            self.gate = None

    def _leave_gate(self, plan: Plan, driver: Driver) -> None:
        me = self._self()
        if me:
            net = gate_network(plan, self.app)
            if any(n.name == net for n in driver.list_networks({INSTALL_LABEL: plan.install_id})):
                driver.disconnect(net, me)

    def start_ticker(self, interval: float = TICK_SECONDS) -> threading.Thread:
        def loop() -> None:
            while not self._stop.wait(interval):
                try:
                    self.tick()
                except Exception:  # noqa: BLE001 - the ticker must outlive any one failure
                    log.exception("keeping the %s desktops up failed", self.app.title)

        thread = threading.Thread(target=loop, name=f"desktops-{self.app.id}", daemon=True)
        thread.start()
        return thread

    def stop_ticker(self) -> None:
        self._stop.set()
        self.stop_gate()

"""Parking desktops nobody has open (V2-APPS-07): their apps frozen where they are, their memory free to go to
swap, woken the moment someone opens them again.

A desktop app holds gigabytes of memory while it runs, whether or not anyone is looking at it (two Windows
apps under Wine take about 5 GB each). A desktop with no connection for the grace period the owner chose (5
minutes unless changed on the installer's settings, or never) is parked: every process of the desktop's person
(``abc``, the app, its window manager and the web desktop's encoder) is stopped with SIGSTOP. Nothing is
closed, so nothing is lost, unsaved work included; the kernel moves the stopped processes' memory to swap when
anything else needs it. A person opening the desktop again makes a connection the manager sees within
``PARKED_POLL_SECONDS``, and it wakes the desktop with SIGCONT. On the Selkies 2 desktops (OrcaSlicer
from 2.6.0-ls59) the web server is Selkies itself, which runs as ``abc`` and is parked too: the kernel
still accepts the connection, so the manager still sees it, and the first request waits up to
``PARKED_POLL_SECONDS`` for the wake (about 2 seconds on hub02, Dec 20, 2026). Desktops still on nginx
keep answering while parked.

Both kinds of desktop are parked: an app's shared desktop, and with a desktop per person each person's (whose
container is taken away only after ``manager.desktops`` idle time, a day by default). A parked desktop does
not count toward how many desktops the machine can run.

A stopped process's memory goes to swap only when the machine runs short, so the manager moves it at once
(OPHQ-162): right after parking a desktop it runs a short-lived helper container, from the small image the
preflight already uses, with the host's cgroup tree mounted (``/sys/fs/cgroup``, nothing else) and every
capability dropped, which writes the desktop's ``memory.current`` into its ``memory.reclaim`` and exits. The
kernel then writes the desktop's memory to swap, or with no swap drops only what it can read back from disk.
The helper runs beside the parking loop, never in it, so waking another desktop is not held up; a host
without ``memory.reclaim`` (cgroup v1, or Linux before 5.19) leaves the desktop parked as before.

The hub's page for a desktop app lets go of it shortly after its browser tab is hidden (the hub's
docs/apps.md), so a person switching tabs leaves it to be parked.
"""

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from manager import components as comp
from manager.desktops import TCP_TABLES, parse_tcp, shared_container
from manager.driver.base import DESKTOP_LABEL, INSTALL_LABEL, Driver, Mount
from manager.errors import InstallerError
from manager.plan.models import Mode
from manager.state import write_atomic

log = logging.getLogger("manager.parking")

SETTINGS_FILE = "parking.json"
# The grace periods the owner may choose, in minutes; 0 is never.
CHOICES = (0, 2, 5, 15, 30, 60)
DEFAULT_MINUTES = 5
# How often a parked desktop is looked at (how long waking can take), and an awake one.
PARKED_POLL_SECONDS = 2
AWAKE_POLL_SECONDS = 15
PERSON = "abc"
FREEZE = ("sh", "-c", f"pkill -STOP -u {PERSON}; true")
WAKE = ("sh", "-c", f"pkill -CONT -u {PERSON}; true")
# Moving a parked desktop's memory to swap (OPHQ-162): the host's cgroup tree, mounted in the helper, and
# the longest the helper may take.
CGROUP_HOST = "/sys/fs/cgroup"
CGROUP_TARGET = "/host-cgroup"
RECLAIM_TIMEOUT = 180
# Docker puts a container's cgroup under systemd's slice (its systemd cgroup driver, the default on systemd
# hosts) or under docker/ (its cgroupfs driver). Asking for all of memory.current is asking for as much as
# the kernel can move; it says no (EAGAIN) once it has moved what it can, which is not a failure.
RECLAIM_SCRIPT = (
    f'for d in "{CGROUP_TARGET}/system.slice/docker-$1.scope" "{CGROUP_TARGET}/docker/$1"; do '
    '[ -f "$d/memory.reclaim" ] || continue; '
    'before=$(cat "$d/memory.current"); '
    'echo "$before" 2>/dev/null > "$d/memory.reclaim"; '
    'echo "moved to swap: $before bytes before, $(cat "$d/memory.current") after"; exit 0; '
    'done; echo "no memory.reclaim for this container"; exit 3'
)


def _in_thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="parking-reclaim", daemon=True).start()


class Parking:
    """Parks and wakes every desktop of the installation. One per manager."""

    def __init__(
        self,
        installer: Any,
        clock: Callable[[], float] = time.monotonic,
        spawn: Callable[[Callable[[], None]], None] = _in_thread,
    ) -> None:
        self.installer = installer
        self.clock = clock
        # How a reclaim runs: on its own thread, or (in tests) at once.
        self.spawn = spawn
        # The desktops whose memory is being moved to swap now, by container name.
        self.reclaiming: set[str] = set()
        self.lock = threading.RLock()
        # By container name: when it last had a connection, and when it was last looked at.
        self.last_active: dict[str, float] = {}
        self.looked: dict[str, float] = {}
        # The desktops parked now, by container name.
        self.parked: set[str] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # The owner's choice

    def _settings_file(self) -> Any:
        return self.installer.settings.data_dir / SETTINGS_FILE

    def minutes(self) -> int:
        try:
            value = int(json.loads(self._settings_file().read_text(encoding="utf-8"))["minutes"])
        except (OSError, ValueError, KeyError, TypeError):
            return DEFAULT_MINUTES
        return value if value in CHOICES else DEFAULT_MINUTES

    def view(self) -> dict[str, Any]:
        return {"minutes": self.minutes(), "choices": list(CHOICES), "parked": sorted(self.parked)}

    def set_minutes(self, minutes: int) -> dict[str, Any]:
        if minutes not in CHOICES:
            choices = ", ".join(map(str, CHOICES))
            raise InstallerError("INTERVIEW_ANSWER_INVALID", f"parking: one of {choices}")
        write_atomic(self._settings_file(), json.dumps({"minutes": minutes}))
        if minutes == 0:
            self.wake_all()
        return self.view()

    # The desktops

    def _context(self) -> tuple[Any, Driver] | None:
        state = self.installer.load()
        if state.plan is None or not state.hub_setup_done:
            return None
        return state.plan, self.installer.driver()

    @staticmethod
    def desktops(plan: Any, driver: Driver) -> list[str]:
        """Every desktop container running now: each app's shared desktop and every person's."""
        names = []
        for app in comp.installed_apps(plan):
            if comp.app_mode(plan, app.id) is Mode.MANAGED and not comp.app_per_person(plan, app.id):
                names.append(shared_container(plan, app))
        names += [
            c.name
            for c in driver.list_containers({INSTALL_LABEL: plan.install_id})
            if c.labels.get(DESKTOP_LABEL) and c.running
        ]
        return names

    def _connections(self, driver: Driver, name: str) -> int | None:
        """Connections to the desktop's web server, or None when it cannot be asked (stopped, or gone)."""
        try:
            code, text = driver.exec(name, TCP_TABLES)
        except InstallerError:
            return None
        if code != 0:
            return None
        listening, connected = parse_tcp(text, comp.ORCASLICER_PORT)
        return connected if listening else None

    def _signal(self, driver: Driver, name: str, command: tuple[str, ...]) -> bool:
        try:
            code, _ = driver.exec(name, command, user="root")
        except InstallerError:
            return False
        return code == 0

    def park(self, driver: Driver, name: str) -> None:
        if self._signal(driver, name, FREEZE):
            self.parked.add(name)
            log.info("%s has had nobody on it for %d minutes; parked", name, self.minutes())
            self._reclaim_later(driver, name)

    def _reclaim_later(self, driver: Driver, name: str) -> None:
        with self.lock:
            if name in self.reclaiming:
                return
            self.reclaiming.add(name)

        def work() -> None:
            try:
                self.reclaim(driver, name)
            except Exception:  # noqa: BLE001 - a reclaim that fails leaves the desktop parked, nothing more
                log.exception("moving %s to swap failed", name)
            finally:
                with self.lock:
                    self.reclaiming.discard(name)

        self.spawn(work)

    def reclaim(self, driver: Driver, name: str) -> bool:
        """Move a parked desktop's memory to swap now, with the one-shot helper; True when the host did."""
        state = driver.inspect(name)
        install_id = state.labels.get(INSTALL_LABEL) if state is not None else None
        if state is None or not state.id or not install_id or name not in self.parked:
            return False
        from manager.backups import helper  # backups pulls in much of the manager; only needed here

        suffix = "reclaim-" + hashlib.sha256(name.encode()).hexdigest()[:12]
        try:
            with helper(
                driver,
                install_id,
                suffix,
                command=("sh", "-c", RECLAIM_SCRIPT, "reclaim", state.id),
                mounts=(Mount(CGROUP_HOST, CGROUP_TARGET, bind=True),),
                cap_drop=("ALL",),
            ) as helper_name:
                driver.start(helper_name)
                code = driver.wait(helper_name, timeout=RECLAIM_TIMEOUT)
                said = [line for line in driver.logs(helper_name, tail=5).splitlines() if line.strip()]
        except InstallerError as exc:
            log.warning("could not move %s to swap: %s", name, exc.code)
            return False
        log.info("%s: %s", name, said[-1] if said else f"helper exited {code}")
        return code == 0

    def wake(self, driver: Driver, name: str) -> None:
        self._signal(driver, name, WAKE)
        self.parked.discard(name)
        self.last_active[name] = self.clock()
        log.info("%s woken", name)

    def wake_all(self) -> None:
        """Every parked desktop woken: parking turned off, or the manager starting (it does not know which
        were parked before it stopped, so it wakes them all)."""
        ctx = self._context()
        if ctx is None:
            return
        plan, driver = ctx
        with self.lock:
            for name in self.desktops(plan, driver):
                self.wake(driver, name)

    def tick(self) -> None:
        """Every PARKED_POLL_SECONDS: wake a parked desktop someone has opened, and park one nobody has had
        open for the grace period. Awake desktops are looked at every AWAKE_POLL_SECONDS."""
        ctx = self._context()
        if ctx is None:
            return
        plan, driver = ctx
        grace = self.minutes() * 60
        now = self.clock()
        with self.lock:
            here = set(self.desktops(plan, driver))
            for gone in (set(self.last_active) | self.parked) - here:
                self.last_active.pop(gone, None)
                self.looked.pop(gone, None)
                self.parked.discard(gone)
            for name in sorted(here):
                parked = name in self.parked
                if not parked and now - self.looked.get(name, -AWAKE_POLL_SECONDS) < AWAKE_POLL_SECONDS:
                    continue
                self.looked[name] = now
                connected = self._connections(driver, name)
                if connected is None:
                    continue
                if parked:
                    if connected:
                        self.wake(driver, name)
                    continue
                if connected:
                    self.last_active[name] = now
                elif grace and now - self.last_active.setdefault(name, now) >= grace:
                    self.park(driver, name)

    def is_parked(self, name: str) -> bool:
        return name in self.parked

    # Running

    def start(self, interval: float = PARKED_POLL_SECONDS) -> threading.Thread:
        try:
            self.wake_all()
        except InstallerError as exc:
            log.warning("could not wake the desktops at start: %s", exc.code)

        def loop() -> None:
            while not self._stop.wait(interval):
                try:
                    self.tick()
                except Exception:  # noqa: BLE001 - the parking loop must outlive any one failure
                    log.exception("parking the desktops failed")

        self._thread = threading.Thread(target=loop, name="parking", daemon=True)
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        self._stop.set()

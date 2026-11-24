"""Parking desktops nobody has open (V2-APPS-07): their apps frozen where they are, their memory free to go to
swap, woken the moment someone opens them again.

A desktop app holds gigabytes of memory while it runs, whether or not anyone is looking at it (two Windows
apps under Wine take about 5 GB each). A desktop with no connection for the grace period the owner chose (5
minutes unless changed on the installer's settings, or never) is parked: every process of the desktop's person
(``abc``, the app, its window manager and the web desktop's encoder) is stopped with SIGSTOP. Nothing is
closed, so nothing is lost, unsaved work included; the kernel moves the stopped processes' memory to swap when
anything else needs it. The desktop's web server (nginx, which does not run as ``abc``) keeps answering, so a
person opening the desktop again makes a connection the manager sees within ``PARKED_POLL_SECONDS``, and it
wakes the desktop with SIGCONT before the page has finished loading.

Both kinds of desktop are parked: an app's shared desktop, and with a desktop per person each person's (whose
container is taken away only after ``manager.desktops`` idle time, a day by default). A parked desktop does
not count toward how many desktops the machine can run. The hub's page for a desktop app lets go of it shortly
after its browser tab is hidden (the hub's docs/apps.md), so a person switching tabs leaves it to be parked.
"""

import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from manager import components as comp
from manager.desktops import TCP_TABLES, parse_tcp, shared_container
from manager.driver.base import DESKTOP_LABEL, INSTALL_LABEL, Driver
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


class Parking:
    """Parks and wakes every desktop of the installation. One per manager."""

    def __init__(self, installer: Any, clock: Callable[[], float] = time.monotonic) -> None:
        self.installer = installer
        self.clock = clock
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

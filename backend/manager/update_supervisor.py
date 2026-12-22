"""Swaps the manager for a newer one and puts the old one back if it does not work (V2-TRAIN-05).

A manager cannot replace itself, so an update runs in a second container, ``<manager>-updater``, made from the
image the manager runs now: known good code, whatever the new release holds. It has the manager's data volume
and the Docker socket, no network and no ports, and it outlives a restart of the machine.

It works through the update's own file, ``update/run.json``, which only it writes once it has started:

- ``switching``: the old manager is stopped and kept as ``<manager>-previous``, and a container like it is
  made from the new image under the manager's name.
- ``installing``: the new manager applies its release and checks it (manager.updater), then writes its verdict
  to ``update/verdict.json``. The supervisor waits for that, for as long as the work moves.
- ``installed``: done. The old manager stays, stopped, until the next update.
- ``restoring``: the new manager failed, never came up or stopped moving. It is removed, the manager's own
  files from before the update go back, and the old manager starts under its name again. It puts back the
  databases the new release changed, applies the release it pins, and writes a verdict of its own.
- ``rolled_back``, ``stopped`` (nothing had been installed yet) or ``broken`` (going back did not finish).

Each step can be cut off anywhere and run again: it looks at what is there and does what is left.
"""

import json
import logging
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from manager.components import MANAGER_ALIAS
from manager.driver.base import Driver
from manager.errors import InstallerError
from manager.state import write_atomic

log = logging.getLogger("manager.update")

RUN_FILE = "run.json"
VERDICT_FILE = "verdict.json"
HEARTBEAT_FILE = "heartbeat"
STATE_DIR = "state"
# The states in which the update is still going on, and those only the supervisor moves on from.
SUPERVISED = ("switching", "installing", "restoring")
ACTIVE = ("preparing", *SUPERVISED)
UPDATER_LABEL = "openprinthq.updater"

HEALTH_SECONDS = 300  # for a manager just started to answer
QUIET_SECONDS = 1800  # with nothing moving, not even a download's progress
POLL_SECONDS = 3


def updater_name(manager: str) -> str:
    return f"{manager}-updater"


def previous_name(manager: str) -> str:
    return f"{manager}-previous"


def read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class Supervisor:
    def __init__(
        self,
        data_dir: Path,
        driver: Driver,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.data_dir = data_dir
        self.dir = data_dir / "update"
        self.driver = driver
        self.clock = clock
        self.sleep = sleep

    # Its file

    def load(self) -> dict[str, Any]:
        return read_json(self.dir / RUN_FILE)

    def save(self, run: dict[str, Any], state: str | None = None) -> None:
        if state is not None:
            run["state"] = state
            run["since"] = self.clock()
            log.info("update %s: %s", run.get("id"), state)
        write_atomic(self.dir / RUN_FILE, json.dumps(run, indent=2))

    def run(self) -> int:
        run = self.load()
        while run.get("state") in SUPERVISED:
            {"switching": self._switch, "installing": self._watch, "restoring": self._restore}[run["state"]](
                run
            )
        # Docker starts it again after a restart of the machine only while there is work left.
        name = (run.get("manager") or {}).get("name")
        if name:
            try:
                self.driver.set_restart(updater_name(name), "no")
            except InstallerError as exc:
                log.warning("could not end the updater's restarts: %s", exc.code)
        return 0

    # Forward

    def _switch(self, run: dict[str, Any]) -> None:
        manager = run["manager"]
        name, previous = manager["name"], previous_name(manager["name"])
        try:
            current = self.driver.inspect(name)
            if current is not None and current.id == manager["id"]:
                if self.driver.inspect(previous) is not None:
                    self.driver.remove(previous)  # the one the update before this left
                self.driver.stop(name)
                self.driver.set_restart(name, "no")
                self.driver.rename(name, previous)
                current = None
            if current is None:
                self.driver.clone(
                    previous,
                    name,
                    run["to"]["installer"],
                    aliases=(MANAGER_ALIAS,),
                    restart=manager["restart"],
                )
            self.driver.start(name)
        except InstallerError as exc:
            self._back(run, exc)
            return
        self.save(run, "installing")

    def _watch(self, run: dict[str, Any]) -> None:
        verdict = self._verdict(run, "install")
        if verdict.get("ok"):
            self.save(run, "installed")
        else:
            self._back(run, verdict.get("error"), bool(verdict.get("untouched")))

    def _back(self, run: dict[str, Any], error: Any, untouched: bool = False) -> None:
        run["error"] = error.to_dict() if isinstance(error, InstallerError) else error
        run["untouched"] = untouched
        self.save(run, "restoring")

    # Back. A Docker error here is left to stop the container: Docker starts it again and it carries on.

    def _restore(self, run: dict[str, Any]) -> None:
        manager = run["manager"]
        name, previous = manager["name"], previous_name(manager["name"])
        current = self.driver.inspect(name)
        if current is None or current.id != manager["id"]:
            if current is not None:
                self.driver.remove(name)
            self._put_files_back()
            self.driver.rename(previous, name)
        self.driver.set_restart(name, manager["restart"])
        self.driver.start(name)
        verdict = self._verdict(run, "restore")
        if verdict.get("ok"):
            self.save(run, "stopped" if run.get("untouched") else "rolled_back")
        else:
            run["restore_error"] = verdict.get("error")
            self.save(run, "broken")

    def _put_files_back(self) -> None:
        """The manager's own files as they were just before the switch: a newer manager may have written them
        in a way the older one does not read."""
        for saved in sorted((self.dir / STATE_DIR).glob("*.json")):
            target = self.data_dir / saved.name
            fresh = target.with_name(f".{saved.name}.back")
            shutil.copy2(saved, fresh)
            fresh.replace(target)

    # Waiting for the manager

    def _moved(self) -> float:
        """When the work last showed a sign of moving: the apply's journal, or the manager's heartbeat."""
        found = 0.0
        for path in (self.data_dir / "apply.json", self.dir / HEARTBEAT_FILE):
            try:
                found = max(found, path.stat().st_mtime)
            except OSError:
                pass
        return found

    def _verdict(self, run: dict[str, Any], stage: str) -> dict[str, Any]:
        """The manager's word on ``stage``, or one of our own when it does not come up or stops moving."""
        name = run["manager"]["name"]
        down_since: float | None = None
        while True:
            said = read_json(self.dir / VERDICT_FILE)
            if said.get("run") == run["id"] and said.get("stage") == stage:
                return said
            now = self.clock()
            state = self.driver.inspect(name)
            if state is not None and state.running and state.health in ("", "healthy"):
                down_since = None
            else:
                down_since = down_since if down_since is not None else now
                if now - down_since >= HEALTH_SECONDS:
                    health = "missing" if state is None else state.health or "not running"
                    return self._own("UPDATE_MANAGER_UNHEALTHY", f"{name}: {health}")
            if now - max(self._moved(), run["since"]) >= QUIET_SECONDS:
                return self._own(
                    "UPDATE_TIMED_OUT", f"{stage}: nothing moved for {QUIET_SECONDS // 60} minutes"
                )
            self.sleep(POLL_SECONDS)

    @staticmethod
    def _own(code: str, detail: str) -> dict[str, Any]:
        return {"ok": False, "error": InstallerError(code, detail).to_dict()}

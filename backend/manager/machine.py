"""The machine itself: its system updates and a restart, from the owner's page (V2-MACH-01 to V2-MACH-03).

The manager runs in a container, so it asks the machine through a one-shot helper: the preflight's
busybox image with the host's process list, entering the host as root (``nsenter``) for one of the four
scripts below. Nothing a person types ever goes into a script. The helper is gone when its script ends,
and no service of the installation ever runs this way.

Updates are the distribution's own, from its own package manager, and never remove a package. They run as a
unit of the machine's systemd and not in the helper, because a new Docker among them restarts every
container, this one too. How far they are is read back from the machine.
"""

import json
import logging
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from manager.driver.base import Driver
from manager.errors import InstallerError
from manager.preflight import PROBE_IMAGE
from manager.state import write_atomic

log = logging.getLogger("manager.machine")

JOURNAL_FILE = "machine.json"
ENTER = ("nsenter", "-t", "1", "-m", "-u", "-i", "-n", "-p", "--", "/bin/sh", "-c")
UNIT = "openprinthq-system-update"
RESULT_FILE = "/run/openprinthq-system-update"

STATUS_TIMEOUT = 90
CHECK_TIMEOUT = 300
# How long a restart may take before the page stops saying the machine is restarting.
RESTART_SECONDS = 900

# Appliances (TrueNAS, Proxmox) bring their updates themselves: apt there breaks them.
_STATUS = f"""
. /etc/os-release 2>/dev/null
echo "os=$PRETTY_NAME"
echo "kernel=$(uname -r)"
echo "boot=$(cat /proc/sys/kernel/random/boot_id)"
echo "started=$(sed -n 's/^btime //p' /proc/stat)"
[ -d /run/systemd/system ] && echo "systemd=yes"
if [ -e /run/reboot-required ]; then echo "restart=yes"; fi
if command -v midclt >/dev/null 2>&1 || command -v pveversion >/dev/null 2>&1; then echo "appliance=yes"
elif command -v apt-get >/dev/null 2>&1; then
  echo "apt=yes"
  LC_ALL=C apt-get -s -o Debug::NoLocking=1 upgrade --with-new-pkgs 2>/dev/null | grep '^Inst '
fi
if systemctl is-active --quiet {UNIT}; then echo "update=running"
elif [ -e {RESULT_FILE} ]; then echo "update=$(cat {RESULT_FILE})"
fi
echo "end=yes"
"""

STATUS_SCRIPT = _STATUS
CHECK_SCRIPT = f"""
LC_ALL=C apt-get -q update >/dev/null 2>&1 || echo "lists=failed"
{_STATUS}"""

# Settings files the owner changed stay as they are, and nothing asks a question nobody can answer.
_UPGRADE = (
    f"rm -f {RESULT_FILE}; "
    "export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a; "
    "apt-get -q -o DPkg::Lock::Timeout=600 update && "
    "apt-get -q -y -o DPkg::Lock::Timeout=600 -o Dpkg::Options::=--force-confdef "
    "-o Dpkg::Options::=--force-confold upgrade --with-new-pkgs; "
    f"code=$?; echo $code > {RESULT_FILE}; exit $code"
)
UPDATE_SCRIPT = f"""
systemctl reset-failed {UNIT} 2>/dev/null
exec systemd-run --quiet --collect --unit={UNIT} --description="System updates, asked for in OpenPrintHQ" \\
  /bin/sh -c '{_UPGRADE}'
"""
RESTART_SCRIPT = """
exec systemd-run --quiet --collect --on-active=5 systemctl reboot
"""

# Inst libc6 [2.39-0ubuntu8.6] (2.39-0ubuntu8.7 Ubuntu:24.04/noble-security [amd64])
_INST = re.compile(r"^Inst (\S+) (?:\[([^\]]*)\] )?\((\S+) ([^\[)]*)")


def parse(text: str) -> dict[str, Any]:
    """What the status script said. MACHINE_UNREADABLE when it did not get to its end."""
    facts: dict[str, str] = {}
    updates = []
    for line in text.splitlines():
        found = _INST.match(line)
        if found:
            name, old, new, source = found.groups()
            updates.append({"name": name, "from": old, "to": new, "security": "security" in source.lower()})
        elif "=" in line:
            key, _, value = line.partition("=")
            facts[key] = value.strip()
    if facts.get("end") != "yes":
        raise InstallerError(
            "MACHINE_UNREADABLE", (text.strip().splitlines() or ["it said nothing"])[-1][:200]
        )
    update = facts.get("update")
    return {
        "os": facts.get("os") or "Linux",
        "kernel": facts.get("kernel") or "",
        "boot": facts.get("boot") or "",
        "started_at": _time(facts.get("started")),
        "restart_needed": facts.get("restart") == "yes",
        "can_restart": facts.get("systemd") == "yes",
        "can_update": facts.get("systemd") == "yes" and facts.get("apt") == "yes",
        "appliance": facts.get("appliance") == "yes",
        "lists_failed": facts.get("lists") == "failed",
        "updates": sorted(updates, key=lambda u: (not u["security"], u["name"])),
        "update": {None: "none", "running": "running", "0": "done"}.get(update, "failed"),
    }


def _time(seconds: str | None) -> str | None:
    if not (seconds or "").isdigit():
        return None
    return datetime.fromtimestamp(int(seconds or 0), UTC).isoformat()


class Machine:
    """One per manager. Reads the machine when its page is open, and changes it only when the owner asks."""

    def __init__(self, installer: Any, wall: Callable[[], float] = time.time) -> None:
        self.installer = installer
        self.wall = wall
        self.lock = threading.Lock()

    # The manager's note of what was asked for

    def _file(self) -> Any:
        return self.installer.settings.data_dir / JOURNAL_FILE

    def _journal(self) -> dict[str, Any]:
        try:
            found = json.loads(self._file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def _note(self, **changes: Any) -> dict[str, Any]:
        journal = {**self._journal(), **changes}
        write_atomic(self._file(), json.dumps(journal, indent=2))
        return journal

    def _now(self) -> str:
        return datetime.fromtimestamp(self.wall(), UTC).isoformat()

    # Asking the machine

    def _ask(self, script: str, timeout: float) -> str:
        """Runs one of this module's scripts on the machine, as root, and gives what it printed."""
        from manager.backups import helper  # backups pulls in much of the manager; only needed here

        state = self.installer.load()
        if state.plan is None:
            raise InstallerError("MACHINE_UNREADABLE", "nothing is installed yet")
        driver: Driver = self.installer.driver()
        with (
            self.lock,
            helper(
                driver,
                state.plan.install_id,
                "machine",
                image=PROBE_IMAGE,
                command=(*ENTER, script),
                host_root=True,
            ) as name,
        ):
            driver.start(name)
            code = driver.wait(name, timeout=timeout)
            said = driver.logs(name, tail=3000)
        if code != 0:
            last = (said.strip().splitlines() or [""])[-1][:200]
            raise InstallerError("MACHINE_UNREADABLE", f"exited {code}: {last}")
        return said

    def _view(self, found: dict[str, Any]) -> dict[str, Any]:
        journal = self._journal()
        asked = journal.get("restart") or {}
        restarting = False
        if asked:
            if (
                asked.get("boot") != found["boot"]
                or self.wall() - float(asked.get("at") or 0) > RESTART_SECONDS
            ):
                self._note(restart=None)
            else:
                restarting = True
        view = {k: v for k, v in found.items() if k not in ("boot", "lists_failed")}
        return {**view, "restarting": restarting, "checked_at": journal.get("checked_at")}

    def status(self) -> dict[str, Any]:
        """The machine as it is now, with the updates its package lists already name."""
        return self._view(parse(self._ask(STATUS_SCRIPT, STATUS_TIMEOUT)))

    def check(self) -> dict[str, Any]:
        """Reads the package lists again first."""
        found = parse(self._ask(CHECK_SCRIPT, CHECK_TIMEOUT))
        if found["lists_failed"]:
            if found["can_update"]:
                raise InstallerError("MACHINE_LISTS_UNREACHABLE")
        else:
            self._note(checked_at=self._now())
        return self._view(found)

    # Changing it

    def _gate(self) -> dict[str, Any]:
        """Nothing else going on, and no printer at work, so far as the farm can say. A farm that does not
        answer watches no prints, and a restart may be what it needs."""
        self.installer.guard_idle()
        try:
            names = self.installer.updater.printing()
        except InstallerError:
            names = []
        if names:
            raise InstallerError("MACHINE_PRINTING", ", ".join(names))
        found = parse(self._ask(STATUS_SCRIPT, STATUS_TIMEOUT))
        if found["update"] == "running":
            raise InstallerError("MACHINE_UPDATE_RUNNING")
        return found

    def update(self) -> dict[str, Any]:
        found = self._gate()
        if not found["can_update"]:
            raise InstallerError("MACHINE_NO_UPDATES", found["os"])
        self._ask(UPDATE_SCRIPT, STATUS_TIMEOUT)
        log.info("installing the system's updates: %s packages", len(found["updates"]))
        return self._view({**found, "update": "running"})

    def restart(self) -> dict[str, Any]:
        found = self._gate()
        if not found["can_restart"]:
            raise InstallerError("MACHINE_NO_RESTART", found["os"])
        self._note(restart={"boot": found["boot"], "at": self.wall()})
        try:
            self._ask(RESTART_SCRIPT, STATUS_TIMEOUT)
        except InstallerError:
            self._note(restart=None)
            raise
        log.info("restarting the machine")
        return self._view(found)

"""A pretend machine behind the one-shot helper that enters the host (V2-MACH-01)."""

from manager import machine
from manager.driver.fake import FakeDriver

INST = """\
Inst libc6 [2.39-0ubuntu8.6] (2.39-0ubuntu8.7 Ubuntu:24.04/noble-security [amd64])
Inst curl [8.5.0-2ubuntu10.6] (8.5.0-2ubuntu10.7 Ubuntu:24.04/noble-updates [amd64])
Inst linux-image-6.8.0-160-generic (6.8.0-160.160 Ubuntu:24.04/noble-security [amd64])
"""


class FakeMachine:
    """``looks`` is how many times an update is seen going on before it is done."""

    def __init__(self, driver: FakeDriver, looks: int = 1) -> None:
        self.driver, self.looks = driver, looks
        self.scripts: list[str] = []
        self.specs: list = []
        self.boot, self.waiting, self.update, self.restart = "boot-1", INST, "", False
        self.kind = "systemd=yes\napt=yes\n"
        self.lists = ""
        self.code = 0
        self.before = driver.behaviour
        driver.behaviour = self._run

    def status(self) -> str:
        if self.update == "running":
            self.looks -= 1
            if self.looks < 0:
                self.update, self.waiting, self.restart = "0", "", True
        return (
            "os=Ubuntu 24.04.5 LTS\nkernel=6.8.0-155-generic\nstarted=1798300000\n"
            + f"boot={self.boot}\n{self.kind}"
            + ("restart=yes\n" if self.restart else "")
            + self.waiting
            + (f"update={self.update}\n" if self.update else "")
            + "end=yes\n"
        )

    def _run(self, spec, driver):
        if not spec.host_root:
            return self.before(spec, driver)
        self.specs.append(spec)
        script = spec.command[-1]
        self.scripts.append(script)
        if self.code:
            return self.code, "nsenter: permission denied"
        if script == machine.UPDATE_SCRIPT:
            self.update = "running"
            return 0, ""
        if script == machine.RESTART_SCRIPT:
            return 0, ""
        return 0, (self.lists if script == machine.CHECK_SCRIPT else "") + self.status()

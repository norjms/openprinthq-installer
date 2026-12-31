"""Preflight (decision 7, V1-PRE-01 to 03).

Runs before any question. Each check becomes a verification in the plan under ``preflight.<name>``, with
its catalogue code, so the result is shown with what to check and can be run again. A check below a floor
fails and blocks the interview; one below a recommendation passes with a warning code.

Thresholds are decision 83.
"""

import re
import shutil
import socket
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from manager.driver.base import Driver, install_labels
from manager.errors import InstallerError, lookup
from manager.plan.models import StepStatus, Verification
from manager.printers import Printer, identify

DOCKER_FLOOR = (24, 0)
COMPOSE_FLOOR = (2, 20)
SUPPORTED_ARCH = {"x86_64", "amd64", "aarch64", "arm64"}
# 64-bit ARM runs everything, OpenPrintHQ Farm included since its slicer is built for ARM too (round 30),
# except the OrcaSlicer desktop, which linuxserver.io publishes for amd64 only (the retheme).
ARM_ARCH = {"aarch64", "arm64"}
GB = 1000**3
DISK_FLOOR = 20 * GB
DISK_RECOMMENDED = 50 * GB
# Memory the host reports, measured on 2026-12-31 (OPHQ-333): the hub with its farm, without a store or a
# desktop app, takes 1.3 GB with nobody using it, and slicing one small model 1 GB more for a moment. So 2 GB
# is the least it runs in and 4 GB is recommended. A machine sold as 2 or 4 GB reports a little less, so both
# sit below that.
MEMORY_FLOOR = 1700 * 1000**2
MEMORY_RECOMMENDED = 3600 * 1000**2
PROXY_PORTS = (80, 443)
DEFAULT_PRINTER_PORT = 80
# When the printer is not one manager.printers recognises, these ports show whether anything answers at all
# (B3). A Bambu Lab printer has no web interface, so port 80 alone missed it.
PRINTER_PORTS = (
    (80, "web interface"),  # PrusaLink, OctoPrint, Mainsail, Fluidd
    (7125, "Moonraker"),  # Klipper
    (8883, "Bambu Lab"),  # Bambu Lab's MQTT
    (990, "Bambu Lab"),  # Bambu Lab's file transfer
    (3030, "Elegoo"),  # Elegoo's SDCP
    (443, "web interface"),
)
PRINTER_TIMEOUT = 3.0

# A tiny image used only to try publishing a port. Pinned by digest, pulled when needed, never bundled.
PROBE_IMAGE = "busybox:1.37@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec"

CHECK_TITLES = {
    "preflight.docker_engine": "Docker Engine version",
    "preflight.compose": "Docker Compose version",
    "preflight.arch": "Processor type",
    "preflight.disk": "Free disk space",
    "preflight.memory": "Memory",
    "preflight.port_80": "Port 80 is free",
    "preflight.port_443": "Port 443 is free",
    "preflight.printer": "A printer is reachable from this machine",
}
# The order checks are shown in: Docker first, then the machine, then the ports, then the optional printer.
CHECK_ORDER = tuple(CHECK_TITLES)

# What each check looks for, shown beside its result. Made from the thresholds above, so they cannot drift.
CHECK_REQUIREMENTS = {
    "preflight.docker_engine": f"needs {DOCKER_FLOOR[0]}.{DOCKER_FLOOR[1]} or newer",
    "preflight.compose": f"needs {COMPOSE_FLOOR[0]}.{COMPOSE_FLOOR[1]} or newer",
    "preflight.arch": "needs amd64 (x86_64) or arm64 (aarch64)",
    "preflight.disk": f"needs {DISK_FLOOR // GB} GB, {DISK_RECOMMENDED // GB} GB or more recommended",
    "preflight.memory": "needs 2 GB, 4 GB or more recommended, and 1.5 GB for each desktop app open",
    **{
        f"preflight.port_{port}": "needed only if the installer runs the reverse proxy"
        for port in PROXY_PORTS
    },
}

VERSION_RE = re.compile(r"(\d+)\.(\d+)")


def parse_version(text: str | None) -> tuple[int, int] | None:
    match = VERSION_RE.search(text or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def _tcp_connect(host: str, port: int, timeout: float) -> None:
    with socket.create_connection((host, port), timeout=timeout):
        pass


@dataclass
class PreflightEnv:
    driver: Driver
    data_dir: Path
    install_id: str
    # The host's `docker compose version --short`, passed in by the documented start command. The manager
    # runs in a container and cannot see the host's command line tools for itself.
    compose_version: str | None = None
    free_bytes: Callable[[Path], int] = lambda path: shutil.disk_usage(path).free
    connect: Callable[[str, int, float], None] = _tcp_connect
    # What kind of printer answers (B3); tests replace it.
    identify: Callable[[str, int | None], Printer | None] = identify
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))


def _result(env: PreflightEnv, status: StepStatus, detail: str, code: str | None = None) -> Verification:
    if code is not None:
        lookup(code)  # an unknown code fails here, not later in the plan
    if status is StepStatus.PASSED:
        return Verification(status=status, at=env.clock(), warning_code=code, detail=detail)
    return Verification(status=status, at=env.clock(), error_code=code, detail=detail)


def _docker(env: PreflightEnv, engine_version: str) -> Verification:
    found = parse_version(engine_version)
    if found is None:
        return _result(env, StepStatus.FAILED, engine_version or "unknown", "PRE_DOCKER_VERSION_UNKNOWN")
    if found < DOCKER_FLOOR:
        return _result(env, StepStatus.FAILED, engine_version, "PRE_DOCKER_TOO_OLD")
    return _result(env, StepStatus.PASSED, engine_version)


def _compose(env: PreflightEnv) -> Verification:
    if not env.compose_version:
        return _result(env, StepStatus.PASSED, "not reported", "PRE_COMPOSE_UNKNOWN")
    found = parse_version(env.compose_version)
    if found is None or found < COMPOSE_FLOOR:
        return _result(env, StepStatus.FAILED, env.compose_version, "PRE_COMPOSE_TOO_OLD")
    return _result(env, StepStatus.PASSED, env.compose_version)


def _arch(env: PreflightEnv, arch: str) -> Verification:
    if arch.lower() not in SUPPORTED_ARCH:
        return _result(env, StepStatus.FAILED, arch or "unknown", "PRE_ARCH_UNSUPPORTED")
    if arch.lower() in ARM_ARCH:
        # Everything installs on ARM, the OrcaSlicer desktop too since linuxserver.io publishes it for arm64.
        return _result(env, StepStatus.PASSED, "arm64")
    return _result(env, StepStatus.PASSED, "amd64")


def is_arm(results: dict[str, Verification]) -> bool:
    found = results.get("preflight.arch")
    return found is not None and found.detail == "arm64"


def _memory(env: PreflightEnv, total: int) -> Verification:
    if not total:
        return _result(env, StepStatus.PASSED, "not reported")
    detail = f"{total / GB:.1f} GB"
    if total < MEMORY_FLOOR:
        return _result(env, StepStatus.FAILED, detail, "PRE_MEMORY_TOO_SMALL")
    if total < MEMORY_RECOMMENDED:
        return _result(env, StepStatus.PASSED, detail, "PRE_MEMORY_BELOW_RECOMMENDED")
    return _result(env, StepStatus.PASSED, detail)


def _disk(env: PreflightEnv) -> Verification:
    # The manager's data folder is a named volume, so it sits on the filesystem where Docker keeps its data.
    free = env.free_bytes(env.data_dir)
    detail = f"{free / GB:.1f} GB free"
    if free < DISK_FLOOR:
        return _result(env, StepStatus.FAILED, detail, "PRE_DISK_TOO_SMALL")
    if free < DISK_RECOMMENDED:
        return _result(env, StepStatus.PASSED, detail, "PRE_DISK_BELOW_RECOMMENDED")
    return _result(env, StepStatus.PASSED, detail)


def _port(env: PreflightEnv, port: int) -> Verification:
    # A busy port only matters if the installer runs the proxy, which is asked later, so it warns here.
    if env.driver.port_free(port, PROBE_IMAGE, install_labels(env.install_id)):
        return _result(env, StepStatus.PASSED, f"port {port} free")
    return _result(env, StepStatus.PASSED, f"port {port} in use", "PRE_PORT_IN_USE")


def split_address(address: str, default: int | None = DEFAULT_PRINTER_PORT) -> tuple[str, int | None]:
    text = address.strip()
    text = re.sub(r"^[a-z]+://", "", text).split("/", 1)[0]
    host, sep, port = text.rpartition(":")
    if sep and port.isdigit() and host and not host.endswith(":"):
        return host.strip("[]"), int(port)
    return text.strip("[]"), default


def _reason(exc: OSError) -> str:
    """Plain words for why a connection failed, without Python's error numbers."""
    if isinstance(exc, ConnectionRefusedError):
        return "refused"
    if isinstance(exc, TimeoutError):
        return "no answer"
    return (exc.strerror or str(exc) or type(exc).__name__).strip().lower()


def _printer(env: PreflightEnv, address: str) -> Verification:
    host, port = split_address(address, default=None)
    # Whether anything answers at all is asked at the same time as what kind of printer it is, so an address
    # with nothing behind it costs one wait, not two.
    ports = ((port, ""),) if port else PRINTER_PORTS

    def attempt(item: tuple[int, str]) -> OSError | None:
        try:
            env.connect(host, item[0], PRINTER_TIMEOUT)
        except OSError as exc:
            return exc
        return None

    pool = ThreadPoolExecutor(max_workers=len(ports))
    try:
        pending = [pool.submit(attempt, item) for item in ports]
        printer = env.identify(host, port)
        if printer:
            return _result(env, StepStatus.PASSED, f"{printer.describe()} at {host}, port {printer.port}")
        outcomes = [future.result() for future in pending]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    refused, failed = [], []
    for (candidate, kind), exc in zip(ports, outcomes, strict=True):
        if exc is None:
            found = f"{host} answers on port {candidate}" + (f" ({kind})" if kind else "")
            return _result(
                env,
                StepStatus.PASSED,
                f"{found}, but not as a printer the installer knows",
                "PRE_PRINTER_UNKNOWN",
            )
        (refused if isinstance(exc, ConnectionRefusedError) else failed).append((candidate, _reason(exc)))
    tried = ", ".join(str(candidate) for candidate, _ in ports)
    noun = "port" if len(ports) == 1 else "ports"
    if refused and not failed:
        # The machine answered, so it is on the network: nothing listens on the ports tried.
        detail = f"{host} is on the network but refused {noun} {tried}"
        return _result(env, StepStatus.PASSED, detail, "PRE_PRINTER_NO_PORT")
    reason = failed[0][1] if failed else refused[0][1]
    detail = f"{host} did not answer on {noun} {tried} ({reason})"
    return _result(env, StepStatus.PASSED, detail, "PRE_PRINTER_UNREACHABLE")


def run_preflight(env: PreflightEnv, printer_address: str | None = None) -> dict[str, Verification]:
    try:
        host = env.driver.host_info()
    except InstallerError as exc:
        failed = _result(env, StepStatus.FAILED, exc.detail, exc.code)
        return {"preflight.docker_engine": failed}
    results = {
        "preflight.docker_engine": _docker(env, host.engine_version),
        "preflight.compose": _compose(env),
        "preflight.arch": _arch(env, host.arch),
        "preflight.disk": _disk(env),
        "preflight.memory": _memory(env, host.memory_bytes),
    }
    for port in PROXY_PORTS:
        results[f"preflight.port_{port}"] = _port(env, port)
    if printer_address and printer_address.strip():
        results["preflight.printer"] = _printer(env, printer_address)
    return results


def ordered(results: dict[str, Verification]) -> list[tuple[str, Verification]]:
    """The checks in the order they are shown (CHECK_ORDER); any other check comes last, by name."""
    rank = {cid: i for i, cid in enumerate(CHECK_ORDER)}
    return sorted(results.items(), key=lambda item: (rank.get(item[0], len(rank)), item[0]))


def blocking(results: dict[str, Verification]) -> list[str]:
    return sorted(name for name, v in results.items() if v.status is not StepStatus.PASSED)

"""Preflight: what is checked, the thresholds, and how results are kept (V1-PRE-01 to 03)."""

import dataclasses
from pathlib import Path

import pytest

from manager.driver.base import HostInfo
from manager.driver.fake import DEFAULT_HOST, FakeDriver
from manager.errors import lookup
from manager.plan import StepStatus
from manager.preflight import PreflightEnv, blocking, parse_version, run_preflight, split_address
from manager.printers import Printer
from tests.support.samples import FIXED_TIME
from tests.support.v1 import make_installer

GB = 1000**3


def _env(driver=None, free_gb=120.0, compose="2.29.7", reachable=True):
    def connect(host, port, timeout):
        if not reachable:
            raise OSError("No route to host")

    return PreflightEnv(
        driver=driver or FakeDriver(),
        data_dir=Path("/data"),
        install_id="pre-1",
        compose_version=compose,
        free_bytes=lambda path: int(free_gb * GB),
        connect=connect,
        # A printer the installer recognises answers wherever the network does (manager.printers).
        identify=lambda host, port: (
            Printer("prusalink", "Prusa (PrusaLink)", port or 80) if reachable else None
        ),
        clock=lambda: FIXED_TIME,
    )


@pytest.mark.req("V1-PRE-01")
def test_preflight_checks_docker_compose_arch_disk_ports_and_a_printer():
    results = run_preflight(_env(), printer_address="192.0.2.50")
    assert set(results) == {
        "preflight.docker_engine",
        "preflight.compose",
        "preflight.arch",
        "preflight.disk",
        "preflight.memory",
        "preflight.port_80",
        "preflight.port_443",
        "preflight.printer",
    }
    assert all(v.status is StepStatus.PASSED and v.warning_code is None for v in results.values())
    assert results["preflight.docker_engine"].detail == "27.3.1"
    assert results["preflight.printer"].detail == "Prusa (PrusaLink) at 192.0.2.50, port 80"


@pytest.mark.req("V1-PRE-01")
def test_the_printer_check_runs_only_when_an_address_is_given():
    assert "preflight.printer" not in run_preflight(_env(), printer_address="  ")


@pytest.mark.req("V1-PRE-01")
def test_busy_ports_and_an_unreachable_printer_warn():
    results = run_preflight(_env(driver=FakeDriver(busy_ports=[443]), reachable=False), "printer.lan:7125")
    assert results["preflight.port_80"].warning_code is None
    assert results["preflight.port_443"].warning_code == "PRE_PORT_IN_USE"
    assert results["preflight.printer"].warning_code == "PRE_PRINTER_UNREACHABLE"
    assert results["preflight.printer"].detail == "printer.lan did not answer on port 7125 (no route to host)"
    assert blocking(results) == []


@pytest.mark.req("V1-PRE-01")
@pytest.mark.parametrize(
    "address, expected",
    [
        ("192.0.2.5", ("192.0.2.5", 80)),
        ("http://192.0.2.5:7125/path", ("192.0.2.5", 7125)),
        ("printer.lan:8080", ("printer.lan", 8080)),
        ("[2001:db8::5]:80", ("2001:db8::5", 80)),
    ],
)
def test_printer_addresses_are_read_with_or_without_scheme_and_port(address, expected):
    assert split_address(address) == expected


@pytest.mark.req("V1-PRE-02")
@pytest.mark.parametrize(
    "engine, code",
    [
        ("24.0.0", None),
        ("27.3.1", None),
        ("23.0.15", "PRE_DOCKER_TOO_OLD"),
        ("", "PRE_DOCKER_VERSION_UNKNOWN"),
    ],
)
def test_docker_engine_floor_is_24_0(engine, code):
    host = HostInfo(engine_version=engine, arch="x86_64", os="Linux", root_dir="/var/lib/docker")
    result = run_preflight(_env(driver=FakeDriver(host=host)))["preflight.docker_engine"]
    assert result.error_code == code
    assert (result.status is StepStatus.PASSED) == (code is None)


@pytest.mark.req("V1-PRE-02")
@pytest.mark.parametrize(
    "compose, status, error, warning",
    [
        ("2.20.0", StepStatus.PASSED, None, None),
        ("v2.29.7", StepStatus.PASSED, None, None),
        ("2.19.1", StepStatus.FAILED, "PRE_COMPOSE_TOO_OLD", None),
        ("1.29.2", StepStatus.FAILED, "PRE_COMPOSE_TOO_OLD", None),
        (None, StepStatus.PASSED, None, "PRE_COMPOSE_UNKNOWN"),
    ],
)
def test_compose_floor_is_2_20_and_an_unreported_version_warns(compose, status, error, warning):
    result = run_preflight(_env(compose=compose))["preflight.compose"]
    assert (result.status, result.error_code, result.warning_code) == (status, error, warning)


@pytest.mark.req("V1-PRE-02")
@pytest.mark.parametrize(
    "arch, ok, detail, warning",
    [
        ("x86_64", True, "amd64", None),
        ("amd64", True, "amd64", None),
        # 64-bit ARM runs everything but the farm (round 29).
        ("aarch64", True, "arm64", "PRE_ARCH_ARM_NO_FARM"),
        ("arm64", True, "arm64", "PRE_ARCH_ARM_NO_FARM"),
        ("armv7l", False, "armv7l", None),
    ],
)
def test_amd64_and_64_bit_arm_are_supported(arch, ok, detail, warning):
    host = HostInfo(engine_version="27.3.1", arch=arch, os="Linux", root_dir="/var/lib/docker")
    result = run_preflight(_env(driver=FakeDriver(host=host)))["preflight.arch"]
    assert (result.status is StepStatus.PASSED) is ok
    assert result.error_code == (None if ok else "PRE_ARCH_UNSUPPORTED")
    assert (result.detail, result.warning_code) == (detail, warning)


@pytest.mark.req("V1-PRE-02")
@pytest.mark.parametrize(
    "memory, status, error, warning",
    [
        (8 * GB, StepStatus.PASSED, None, None),
        (int(1.95 * GB), StepStatus.PASSED, None, None),
        (int(1.8 * GB), StepStatus.PASSED, None, "PRE_MEMORY_BELOW_RECOMMENDED"),
        # What a machine sold as 1 GB reports.
        (int(0.96 * GB), StepStatus.PASSED, None, "PRE_MEMORY_BELOW_RECOMMENDED"),
        (int(0.5 * GB), StepStatus.FAILED, "PRE_MEMORY_TOO_SMALL", None),
        (0, StepStatus.PASSED, None, None),  # not reported
    ],
)
def test_memory_floor_is_1_gb_and_2_gb_is_recommended(memory, status, error, warning):
    host = HostInfo(
        engine_version="27.3.1", arch="x86_64", os="Linux", root_dir="/var/lib/docker", memory_bytes=memory
    )
    result = run_preflight(_env(driver=FakeDriver(host=host)))["preflight.memory"]
    assert (result.status, result.error_code, result.warning_code) == (status, error, warning)


@pytest.mark.req("V1-PRE-02", "V1-OPHQ-01")
def test_on_arm_the_farm_is_refused_and_the_rest_installs(tmp_path):
    from manager.errors import InstallerError
    from manager.interview import ComponentChoice
    from manager.plan import Farm

    arm = HostInfo(engine_version="27.3.1", arch="aarch64", os="Linux", root_dir="/var/lib/docker",
                   memory_bytes=4 * GB)  # fmt: skip
    from tests.support.v1 import all_images_present

    driver = all_images_present()
    driver.host = arm
    installer, *_ = make_installer(tmp_path, driver=driver)
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.OPENPRINTHQ, "ARM workshop")
    installer.answer_access(False, "hub.workshop.lan")
    need = ComponentChoice(choice="need")
    with pytest.raises(InstallerError) as excinfo:
        installer.answer_components({"database": need, "proxy": need, "spoolman": need, "openprinthq": need})
    assert excinfo.value.code == "OPHQ_NOT_ON_ARM"
    # The farm the user runs elsewhere is fine, and everything else installs.
    installer.answer_components(
        {"database": need, "proxy": need, "spoolman": need, "openprinthq": ComponentChoice(choice="have")}
    )
    assert installer.start_apply(background=False)["apply"]["state"] == "done"


@pytest.mark.req("V1-PRE-02")
@pytest.mark.parametrize(
    "free_gb, status, error, warning",
    [
        (120, StepStatus.PASSED, None, None),
        (50, StepStatus.PASSED, None, None),
        (49.9, StepStatus.PASSED, None, "PRE_DISK_BELOW_RECOMMENDED"),
        (20, StepStatus.PASSED, None, "PRE_DISK_BELOW_RECOMMENDED"),
        (19.9, StepStatus.FAILED, "PRE_DISK_TOO_SMALL", None),
    ],
)
def test_disk_floor_is_20_gb_and_50_gb_is_recommended(free_gb, status, error, warning):
    result = run_preflight(_env(free_gb=free_gb))["preflight.disk"]
    assert (result.status, result.error_code, result.warning_code) == (status, error, warning)


@pytest.mark.req("V1-PRE-02")
def test_a_floor_blocks_and_a_recommendation_only_warns():
    results = run_preflight(_env(free_gb=30, compose="2.10.0"))
    assert blocking(results) == ["preflight.compose"]


@pytest.mark.req("V1-PRE-02")
def test_version_parsing():
    assert parse_version("27.3.1") == (27, 3)
    assert parse_version("v2.29.7-desktop.1") == (2, 29)
    assert parse_version("garbage") is None


@pytest.mark.req("V1-PRE-03")
def test_results_are_recorded_with_codes_shown_with_what_to_check_and_can_run_again(tmp_path):
    installer, driver, _, _ = make_installer(tmp_path, free_gb=30)
    driver.busy_ports.add(80)
    view = installer.preflight("192.0.2.9")
    checks = {c["id"]: c for c in view["preflight"]["checks"]}
    disk = checks["preflight.disk"]
    assert disk["status"] == "passed"
    assert disk["warning"]["code"] == "PRE_DISK_BELOW_RECOMMENDED"
    assert disk["warning"]["check"] == list(lookup("PRE_DISK_BELOW_RECOMMENDED").check)
    assert checks["preflight.port_80"]["warning"]["code"] == "PRE_PORT_IN_USE"
    assert view["preflight"]["printer_address"] == "192.0.2.9"

    # Recorded in the plan once it is built: the verifications carry the preflight results.
    state = installer.load()
    assert state.verifications["preflight.disk"].warning_code == "PRE_DISK_BELOW_RECOMMENDED"

    # Fixed and run again: the new result replaces the old, and the printer check goes when not asked.
    driver.busy_ports.clear()
    view = installer.preflight(None)
    checks = {c["id"]: c for c in view["preflight"]["checks"]}
    assert "warning" not in checks["preflight.port_80"]
    assert "preflight.printer" not in checks


@pytest.mark.req("V1-PRE-03")
def test_a_failed_check_blocks_continuing_until_it_passes(tmp_path):
    installer, driver, _, _ = make_installer(tmp_path)
    driver.host = HostInfo(engine_version="20.10.24", arch="x86_64", os="Linux", root_dir="/var/lib/docker")
    view = installer.preflight(None)
    failed = [c for c in view["preflight"]["checks"] if c["status"] == "failed"]
    assert [c["error"]["code"] for c in failed] == ["PRE_DOCKER_TOO_OLD"]
    with pytest.raises(Exception) as excinfo:
        installer.continue_preflight()
    assert excinfo.value.code == "PRE_BLOCKED"
    driver.host = DEFAULT_HOST
    installer.preflight(None)
    assert installer.continue_preflight()["stage"] == "farm"


@pytest.mark.req("V1-PRE-01")
def test_no_docker_at_all_is_a_failed_check_not_a_crash(tmp_path):
    from manager.errors import InstallerError

    installer, _, _, _ = make_installer(tmp_path)

    def broken():
        raise InstallerError("DRIVER_DOCKER_UNAVAILABLE", "socket not mounted")

    installer._driver_factory = broken
    view = installer.preflight(None)
    assert [c["error"]["code"] for c in view["preflight"]["checks"]] == ["DRIVER_DOCKER_UNAVAILABLE"]


@pytest.mark.req("V1-PRE-01")
def test_checks_are_shown_in_a_fixed_order_with_what_each_needs(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = installer.preflight("192.0.2.9")
    checks = view["preflight"]["checks"]
    assert [c["id"] for c in checks] == [
        "preflight.docker_engine",
        "preflight.compose",
        "preflight.arch",
        "preflight.disk",
        "preflight.memory",
        "preflight.port_80",
        "preflight.port_443",
        "preflight.printer",
    ]
    needs = {c["id"]: c["requirement"] for c in checks}
    # The thresholds come from the checks themselves (decision 83), not from the screen.
    assert needs["preflight.docker_engine"] == "needs 24.0 or newer"
    assert needs["preflight.compose"] == "needs 2.20 or newer"
    assert needs["preflight.arch"] == "needs amd64 (x86_64) or arm64 (aarch64)"
    assert needs["preflight.memory"] == "needs 1 GB, 2 GB recommended with the store or the farm"
    assert needs["preflight.disk"] == "needs 20 GB, 50 GB or more recommended"
    assert "reverse proxy" in needs["preflight.port_443"]
    assert needs["preflight.printer"] is None
    assert all(c["detail"] for c in checks)
    # Kept in that order after a reload from the saved state, too.
    assert [c["id"] for c in installer.view()["preflight"]["checks"]] == [c["id"] for c in checks]


def _env_listening(open_ports, refuse_others=True):
    """A printer that accepts connections only on open_ports; other ports are refused or get no answer."""
    tried = []

    def connect(host, port, timeout):
        tried.append(port)
        if port in open_ports:
            return
        raise (
            ConnectionRefusedError(111, "Connection refused") if refuse_others else TimeoutError("timed out")
        )

    return dataclasses.replace(_env(), connect=connect, identify=lambda host, port: None), tried


@pytest.mark.req("V1-PRE-01")
def test_a_recognised_printer_passes_with_its_name_and_no_warning():
    """B3: the person installing gives an address only; the check says what kind of printer is there."""
    found = Printer("bambu", "Bambu Lab H2D", 8883, "serial 0948AD5C0204357")
    env = dataclasses.replace(_env(), identify=lambda host, port: found if port is None else None)
    result = run_preflight(env, "192.0.2.224")["preflight.printer"]
    assert result.status is StepStatus.PASSED and result.warning_code is None
    assert result.detail == "Bambu Lab H2D (serial 0948AD5C0204357) at 192.0.2.224, port 8883"


@pytest.mark.req("V1-PRE-01")
def test_something_that_answers_but_is_not_a_known_printer_warns_and_says_where():
    env, tried = _env_listening({8883, 990})
    result = run_preflight(env, "192.0.2.224")["preflight.printer"]
    assert result.warning_code == "PRE_PRINTER_UNKNOWN"
    assert (
        result.detail
        == "192.0.2.224 answers on port 8883 (Bambu Lab), but not as a printer the installer knows"
    )
    assert sorted(tried) == [80, 443, 990, 3030, 7125, 8883]


@pytest.mark.req("V1-PRE-01")
def test_a_machine_that_refuses_every_printer_port_is_on_the_network_but_not_a_printer():
    env, tried = _env_listening(set())
    result = run_preflight(env, "192.0.2.224")["preflight.printer"]
    assert result.warning_code == "PRE_PRINTER_NO_PORT"
    assert result.detail == "192.0.2.224 is on the network but refused ports 80, 7125, 8883, 990, 3030, 443"
    assert "Errno" not in result.detail
    assert sorted(tried) == [80, 443, 990, 3030, 7125, 8883]


@pytest.mark.req("V1-PRE-01")
def test_a_port_in_the_address_is_the_only_one_tried():
    env, tried = _env_listening(set(), refuse_others=False)
    result = run_preflight(env, "192.0.2.224:7125")["preflight.printer"]
    assert result.warning_code == "PRE_PRINTER_UNREACHABLE"
    assert result.detail == "192.0.2.224 did not answer on port 7125 (no answer)"
    assert tried == [7125]

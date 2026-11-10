"""Preflight: what is checked, the thresholds, and how results are kept (V1-PRE-01 to 03)."""

from pathlib import Path

import pytest

from manager.driver.base import HostInfo
from manager.driver.fake import DEFAULT_HOST, FakeDriver
from manager.errors import lookup
from manager.plan import StepStatus
from manager.preflight import PreflightEnv, blocking, parse_version, run_preflight, split_address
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
        "preflight.port_80",
        "preflight.port_443",
        "preflight.printer",
    }
    assert all(v.status is StepStatus.PASSED and v.warning_code is None for v in results.values())
    assert results["preflight.docker_engine"].detail == "27.3.1"
    assert results["preflight.printer"].detail == "192.0.2.50:80 reachable"


@pytest.mark.req("V1-PRE-01")
def test_the_printer_check_runs_only_when_an_address_is_given():
    assert "preflight.printer" not in run_preflight(_env(), printer_address="  ")


@pytest.mark.req("V1-PRE-01")
def test_busy_ports_and_an_unreachable_printer_warn():
    results = run_preflight(_env(driver=FakeDriver(busy_ports=[443]), reachable=False), "printer.lan:7125")
    assert results["preflight.port_80"].warning_code is None
    assert results["preflight.port_443"].warning_code == "PRE_PORT_IN_USE"
    assert results["preflight.printer"].warning_code == "PRE_PRINTER_UNREACHABLE"
    assert "printer.lan:7125" in results["preflight.printer"].detail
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
    "arch, ok", [("x86_64", True), ("amd64", True), ("aarch64", False), ("armv7l", False)]
)
def test_only_amd64_is_supported(arch, ok):
    host = HostInfo(engine_version="27.3.1", arch=arch, os="Linux", root_dir="/var/lib/docker")
    result = run_preflight(_env(driver=FakeDriver(host=host)))["preflight.arch"]
    assert (result.status is StepStatus.PASSED) is ok
    assert result.error_code == (None if ok else "PRE_ARCH_UNSUPPORTED")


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
        "preflight.port_80",
        "preflight.port_443",
        "preflight.printer",
    ]
    needs = {c["id"]: c["requirement"] for c in checks}
    # The thresholds come from the checks themselves (decision 83), not from the screen.
    assert needs["preflight.docker_engine"] == "needs 24.0 or newer"
    assert needs["preflight.compose"] == "needs 2.20 or newer"
    assert needs["preflight.arch"] == "needs amd64 (x86_64)"
    assert needs["preflight.disk"] == "needs 20 GB, 50 GB or more recommended"
    assert "reverse proxy" in needs["preflight.port_443"]
    assert needs["preflight.printer"] is None
    assert all(c["detail"] for c in checks)
    # Kept in that order after a reload from the saved state, too.
    assert [c["id"] for c in installer.view()["preflight"]["checks"]] == [c["id"] for c in checks]

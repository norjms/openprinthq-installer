import os
import uuid
from pathlib import Path

import pytest

from manager.driver.fake import FakeDriver
from manager.steps.base import StepContext, load_steps
from tests.support.demo import fake_world
from tests.support.samples import FIXED_TIME

load_steps()


@pytest.fixture
def fake() -> FakeDriver:
    return FakeDriver(behaviour=fake_world)


@pytest.fixture
def ctx(tmp_path) -> StepContext:
    return StepContext(data_dir=tmp_path / "data", clock=lambda: FIXED_TIME)


@pytest.fixture(scope="session")
def docker_driver():
    from manager.driver import real_driver

    return real_driver()


@pytest.fixture
def e2e_install_id() -> str:
    run = os.environ.get("AHI_E2E_RUN", "local").lower()
    return f"e2e-{run}-{uuid.uuid4().hex[:6]}"


# A test that is skipped in CI proves nothing, yet the run still shows green. In CI (AHI_CI, set by
# scripts/ci/lib.sh) every skip fails the run unless the test is listed, with its reason, in
# allowed-skips.txt.
ALLOWED_SKIPS = Path(__file__).with_name("allowed-skips.txt")
_skipped: list[tuple[str, str]] = []


def _allowed_skips() -> set[str]:
    lines = ALLOWED_SKIPS.read_text(encoding="utf-8").splitlines() if ALLOWED_SKIPS.exists() else []
    return {line.split("#", 1)[0].strip() for line in lines if line.split("#", 1)[0].strip()}


def pytest_runtest_logreport(report):
    if report.skipped and not hasattr(report, "wasxfail"):
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
        _skipped.append((report.nodeid, reason))


def pytest_sessionfinish(session, exitstatus):
    if not os.environ.get("AHI_CI"):
        return
    allowed = _allowed_skips()
    unexpected = sorted({(n, r) for n, r in _skipped if n.split("[", 1)[0] not in allowed})
    if not unexpected:
        return
    out = session.config.pluginmanager.get_plugin("terminalreporter")
    if out is not None:
        out.write_sep("=", "skipped in CI without being allowed (tests/allowed-skips.txt)", red=True)
        for nodeid, reason in unexpected:
            out.write_line(f"{nodeid}: {reason}")
    session.exitstatus = pytest.ExitCode.TESTS_FAILED

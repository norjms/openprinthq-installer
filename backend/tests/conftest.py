import os
import uuid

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

import pytest

from manager.apply import apply_plan, teardown
from manager.driver import INSTALL_LABEL
from tests.support.demo import DEMO_CATALOGUE, stack_serves
from tests.support.samples import sample_plan

pytestmark = pytest.mark.e2e_docker


@pytest.mark.req("V0-TEST-03")
def test_a_real_two_container_stack_comes_up_and_tears_down_cleanly(docker_driver, e2e_install_id):
    plan = sample_plan(install_id=e2e_install_id, hub="real.example.test")
    selector = {INSTALL_LABEL: e2e_install_id}
    try:
        apply_plan(plan, docker_driver, DEMO_CATALOGUE)
        running = docker_driver.list_containers(selector)
        assert [c.name.rsplit("-", 1)[-1] for c in running] == ["kv", "web"]
        assert all(c.running and c.restart == "unless-stopped" for c in running)
        assert stack_serves(docker_driver, plan) == "real.example.test"
        assert apply_plan(plan, docker_driver, DEMO_CATALOGUE).changes == []
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True)
    assert docker_driver.list_containers(selector) == []
    assert docker_driver.list_volumes(selector) == []
    assert docker_driver.list_networks(selector) == []

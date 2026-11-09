"""The flagship test (decision 48): install, back up, destroy, restore onto a different hostname, and
assert the stack works. Against the fake driver in the unit suite, and against real Docker in e2e."""

from dataclasses import asdict

import pytest

from manager.apply import apply_plan, desired_stack, teardown
from manager.backup import RestoreChanges, create_backup, restore
from manager.driver import INSTALL_LABEL, Driver
from manager.plan import StepStatus
from manager.plan.answers import ComponentAnswer, InterviewAnswers, plan_from_answers
from manager.steps.base import StepContext, registry, run_step
from tests.support.demo import DEMO_CATALOGUE, stack_serves
from tests.support.http import replay
from tests.support.samples import FIXED_TIME

PASSPHRASE = "a long passphrase set at install"
OLD_HOST = "hub-one.example.test"
NEW_HOST = "hub-two.example.test"


def _install(install_id: str, driver: Driver, tmp_path):
    answers = InterviewAnswers(
        install_id=install_id,
        farm="openprinthq",
        hub_hostname=OLD_HOST,
        components={
            "demo": ComponentAnswer(choice="need"),
            "spoolman": ComponentAnswer(choice="have", url=f"http://{OLD_HOST}:7912"),
        },
    )
    plan = plan_from_answers(answers)
    ctx = StepContext(data_dir=tmp_path / "data", http=replay("service_health_ok"), clock=lambda: FIXED_TIME)
    plan, _ = run_step(plan, "local.data_dir_writable", {}, ctx)
    plan, _ = run_step(plan, "example.service_health", {"url": f"http://{OLD_HOST}:7912"}, ctx)
    plan, _ = run_step(plan, "example.api_token", {"token": "tok_" + "B2" * 16}, ctx)
    apply_plan(plan, driver, DEMO_CATALOGUE)
    config = tmp_path / "old-host" / "config"
    config.mkdir(parents=True)
    (config / "settings.toml").write_text('channel = "stable"\n', encoding="utf-8")
    return plan, ctx.secrets, config


def run_flagship(install_id: str, driver: Driver, tmp_path) -> None:
    plan, secrets, config = _install(install_id, driver, tmp_path)
    assert stack_serves(driver, plan) == OLD_HOST

    blob = create_backup(plan, secrets, PASSPHRASE, config)

    # Destroy: the containers, network and volumes go, as if the host were lost.
    teardown(install_id, driver, remove_data=True)
    selector = {INSTALL_LABEL: install_id}
    assert driver.list_containers(selector) == []
    assert driver.list_volumes(selector) == []
    assert driver.list_networks(selector) == []

    new_config = tmp_path / "new-host" / "config"
    result = restore(
        blob,
        PASSPHRASE,
        RestoreChanges(hostnames={"hub": NEW_HOST}),
        driver,
        DEMO_CATALOGUE,
        registry(),
        config_dir=new_config,
    )

    # The stack works, on the new hostname.
    assert stack_serves(driver, result.plan) == NEW_HOST

    # Every hostname in the plan was rewritten, including inside connected components' addresses.
    assert result.plan.hostnames == {"hub": NEW_HOST}
    assert result.plan.components["spoolman"].url == f"http://{NEW_HOST}:7912"
    assert OLD_HOST not in result.plan.model_dump_json()

    # Steps that depend on the hostname are marked to run again; the others keep their result.
    assert result.rerun == ("example.service_health",)
    assert result.plan.verifications["local.data_dir_writable"].status is StepStatus.PASSED
    assert result.plan.verifications["example.api_token"].status is StepStatus.PASSED

    # Secrets and config came back, and the restored stack matches the original apart from the hostname.
    assert result.secrets.to_dict() == secrets.to_dict()
    assert (new_config / "settings.toml").read_text(encoding="utf-8") == 'channel = "stable"\n'
    before = asdict(desired_stack(plan, DEMO_CATALOGUE))
    after = asdict(desired_stack(result.plan, DEMO_CATALOGUE))
    assert _without_host(before, OLD_HOST) == _without_host(after, NEW_HOST)
    assert apply_plan(result.plan, driver, DEMO_CATALOGUE).changes == []


def _without_host(stack: dict, host: str) -> dict:
    stack = dict(stack)
    stack["containers"] = [
        {
            **c,
            "env": [(k, "HOST" if v == host else v) for k, v in c["env"]],
            "labels": [(k, v) for k, v in c["labels"] if k != "artisanhub.spec_hash"],
        }
        for c in stack["containers"]
    ]
    return stack


@pytest.mark.req("V0-FLAG-03")
def test_install_backup_destroy_restore_to_a_new_hostname_with_the_fake_driver(fake, tmp_path):
    run_flagship("flagship-1", fake, tmp_path)


@pytest.mark.e2e_docker
@pytest.mark.req("V0-FLAG-04")
def test_install_backup_destroy_restore_to_a_new_hostname_with_real_docker(
    docker_driver, e2e_install_id, tmp_path
):
    try:
        run_flagship(e2e_install_id, docker_driver, tmp_path)
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True)

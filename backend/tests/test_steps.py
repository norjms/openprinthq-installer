import dataclasses

import pytest

from manager.errors import InstallerError
from manager.plan import StepStatus, dump_plan
from manager.steps.base import (
    Step,
    StepResult,
    defer_step,
    finish_install,
    get_step,
    register,
    registry,
    run_step,
    summarise_install,
)
from tests.support.http import replay, unreachable
from tests.support.samples import FIXED_TIME, sample_plan

ALL = ("local.data_dir_writable", "example.service_health", "example.api_token")
TOKEN = "tok_" + "A1" * 16


def _code(excinfo) -> str:
    return excinfo.value.code


@pytest.mark.req("V0-STEP-01")
def test_a_step_has_explain_act_collect_verify_and_record(ctx):
    step = get_step("example.service_health")
    assert {f.name for f in dataclasses.fields(Step)} >= {"explain", "act", "collect", "verify"}
    assert step.explain and step.verify_description
    assert step.act.link and step.act.link.startswith("https://")
    assert [f.name for f in step.collect] == ["url"]
    ctx.http = replay("service_health_ok")
    plan, result = run_step(sample_plan(), "example.service_health", {"url": "http://spoolman.lan:7912"}, ctx)
    assert result == StepResult.passed()
    record = plan.verifications["example.service_health"]
    assert (record.status, record.at, record.error_code) == (StepStatus.PASSED, FIXED_TIME, None)


@pytest.mark.req("V0-STEP-01")
def test_a_failed_check_is_recorded_with_its_error_code(ctx):
    ctx.http = replay("service_health_degraded")
    plan, result = run_step(sample_plan(), "example.service_health", {"url": "http://spoolman.lan"}, ctx)
    assert not result.ok
    record = plan.verifications["example.service_health"]
    assert (record.status, record.error_code) == (StepStatus.FAILED, "CHECK_HTTP_BAD_RESPONSE")


@pytest.mark.req("V0-STEP-01")
def test_a_missing_required_field_fails_without_calling_verify(ctx):
    ctx.http = unreachable()
    _, result = run_step(sample_plan(), "example.service_health", {"url": "  "}, ctx)
    assert result.error_code == "STEP_FIELD_MISSING"


@pytest.mark.req("V0-STEP-02")
def test_steps_register_by_decorator_under_stable_ids():
    assert set(ALL) <= set(registry())
    with pytest.raises(InstallerError) as excinfo:
        register(dataclasses.replace(get_step("example.api_token")))
    assert _code(excinfo) == "STEP_DUPLICATE_ID"
    with pytest.raises(InstallerError) as excinfo:
        get_step("no.such.step")
    assert _code(excinfo) == "STEP_UNKNOWN"


@pytest.mark.req("V0-STEP-03")
def test_an_install_finishes_with_deferred_steps_pending_and_they_resume_later(ctx):
    plan, _ = run_step(sample_plan(), "local.data_dir_writable", {}, ctx)
    ctx.http = replay("service_health_ok")
    plan, _ = run_step(plan, "example.service_health", {"url": "http://spoolman.lan"}, ctx)
    plan = defer_step(plan, "example.api_token", ctx)
    summary = finish_install(plan, ALL)
    assert summary.complete and summary.pending == ("example.api_token",)

    plan, result = run_step(plan, "example.api_token", {"token": TOKEN}, ctx)
    assert result.ok
    assert summarise_install(plan, ALL).pending == ()


@pytest.mark.req("V0-STEP-03")
def test_a_required_step_cannot_be_deferred_and_blocks_finishing(ctx):
    with pytest.raises(InstallerError) as excinfo:
        defer_step(sample_plan(), "local.data_dir_writable", ctx)
    assert _code(excinfo) == "STEP_NOT_DEFERRABLE"
    with pytest.raises(InstallerError) as excinfo:
        finish_install(sample_plan(), ALL)
    assert _code(excinfo) == "STEP_REQUIRED_NOT_PASSED"


@pytest.mark.req("V0-STEP-04")
def test_the_local_example_checks_the_data_folder(ctx, tmp_path):
    _, result = run_step(sample_plan(), "local.data_dir_writable", {}, ctx)
    assert result.ok and ctx.data_dir.is_dir()
    blocked = tmp_path / "a-file"
    blocked.write_text("not a folder")
    ctx.data_dir = blocked / "data"
    _, result = run_step(sample_plan(), "local.data_dir_writable", {}, ctx)
    assert result.error_code == "CHECK_DATA_DIR_NOT_WRITABLE"


@pytest.mark.req("V0-STEP-04")
def test_the_http_example_is_verified_against_recorded_fixtures(ctx):
    ctx.http = replay("service_health_ok")
    assert run_step(sample_plan(), "example.service_health", {"url": "http://x.lan/"}, ctx)[1].ok
    ctx.http = unreachable()
    _, result = run_step(sample_plan(), "example.service_health", {"url": "http://x.lan"}, ctx)
    assert result.error_code == "CHECK_HTTP_UNREACHABLE"


@pytest.mark.req("V0-STEP-04")
def test_a_collected_secret_goes_to_the_secret_store_not_the_plan(ctx):
    plan, result = run_step(sample_plan(), "example.api_token", {"token": TOKEN}, ctx)
    assert result.ok
    assert ctx.secrets.get("secret:example.api_token.token") == TOKEN
    assert TOKEN not in dump_plan(plan)
    _, bad = run_step(sample_plan(), "example.api_token", {"token": "short"}, ctx)
    assert bad.error_code == "CHECK_TOKEN_FORMAT"

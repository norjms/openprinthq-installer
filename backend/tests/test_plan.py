import json

import pytest
from pydantic import ValidationError

from manager.errors import InstallerError
from manager.plan import Component, Farm, Mode, StepStatus, Verification, dump_plan, load_plan, migrations
from manager.secrets import SecretStore
from tests.support.samples import FIXED_TIME, GOLDEN, sample_plan


def _raw():
    return json.loads(dump_plan(sample_plan()))


def _code(excinfo) -> str:
    return excinfo.value.code


@pytest.mark.req("V0-PLAN-01")
def test_the_plan_is_one_document_that_round_trips():
    plan = sample_plan().model_copy(
        update={
            "verifications": {
                "local.data_dir_writable": Verification(status=StepStatus.PASSED, at=FIXED_TIME)
            }
        }
    )
    text = dump_plan(plan)
    assert load_plan(text) == plan
    assert dump_plan(load_plan(text)) == text
    assert set(json.loads(text)) == {
        "schema_version",
        "install_id",
        "farm",
        "workspace_name",
        "hostnames",
        "components",
        "features",
        "verifications",
        "orcaslicer",
    }


@pytest.mark.req("V0-PLAN-01")
def test_unknown_fields_and_bad_json_are_rejected():
    with pytest.raises(InstallerError) as excinfo:
        load_plan({**_raw(), "surprise": 1})
    assert _code(excinfo) == "PLAN_INVALID"
    with pytest.raises(InstallerError) as excinfo:
        load_plan("{not json")
    assert _code(excinfo) == "PLAN_INVALID"


@pytest.mark.req("V0-PLAN-02")
@pytest.mark.parametrize("farm", ["missing", "legacy_farm", ["openprinthq"], "both", "octoprint", ""])
def test_a_plan_has_exactly_one_known_farm(farm):
    raw = _raw()
    if farm == "missing":
        del raw["farm"]
    else:
        raw["farm"] = farm
    with pytest.raises(InstallerError) as excinfo:
        load_plan(raw)
    assert _code(excinfo) == "PLAN_INVALID"


@pytest.mark.req("V0-PLAN-02")
def test_openprinthq_farm_is_the_only_farm():
    assert [f.value for f in Farm] == ["openprinthq"]
    raw = _raw()
    raw["farm"] = "openprinthq"
    assert load_plan(raw).farm is Farm.OPENPRINTHQ


@pytest.mark.req("V0-PLAN-03")
def test_a_component_mode_is_connect_managed_or_skip():
    assert {m.value for m in Mode} == {"connect", "managed", "skip"}
    assert Component(mode="connect", url="http://spoolman.lan:7912").mode is Mode.CONNECT
    assert Component(mode="managed").mode is Mode.MANAGED
    assert Component(mode="skip").mode is Mode.SKIP
    with pytest.raises(ValidationError):
        Component(mode="pull")
    with pytest.raises(ValidationError, match="needs the url"):
        Component(mode="connect")
    with pytest.raises(ValidationError, match="only a connected component"):
        Component(mode="managed", url="http://x.lan")


@pytest.mark.req("V0-PLAN-04")
def test_the_plan_never_contains_a_secret_value():
    value = "tok_" + "Z9" * 20
    store = SecretStore()
    ref = store.put("secret:spoolman.token", value)
    plan = sample_plan()
    components = dict(plan.components)
    components["spoolman"] = Component(
        mode=Mode.CONNECT, url="http://spoolman.lan", secret_refs={"token": ref}
    )
    plan = plan.model_copy(update={"components": components})
    text = dump_plan(plan)
    assert ref in text
    assert value not in text
    assert value not in repr(store)
    with pytest.raises(ValidationError, match="secret values never go in the plan"):
        Component(mode=Mode.CONNECT, url="http://spoolman.lan", secret_refs={"token": value})


@pytest.mark.req("V0-PLAN-05")
def test_a_version_0_plan_migrates_forward():
    raw = json.loads((GOLDEN / "plans" / "v0-fixture.json").read_text(encoding="utf-8"))
    assert "schema_version" not in raw
    plan = load_plan(raw)
    assert plan.schema_version == 2
    assert plan.farm is Farm.OPENPRINTHQ
    assert plan.hostnames == {"hub": "hub.example.test"}


@pytest.mark.req("V0-PLAN-05")
def test_a_plan_from_a_newer_schema_is_refused():
    raw = _raw()
    raw["schema_version"] = 99
    with pytest.raises(InstallerError) as excinfo:
        load_plan(raw)
    assert _code(excinfo) == "PLAN_SCHEMA_TOO_NEW"


@pytest.mark.req("V0-PLAN-05")
def test_a_missing_migration_is_reported(monkeypatch):
    monkeypatch.setattr(migrations, "MIGRATIONS", {})
    with pytest.raises(InstallerError) as excinfo:
        load_plan({"install_id": "old-1", "farm_choice": "openprinthq", "hostname": "hub.lan"})
    assert _code(excinfo) == "PLAN_MIGRATION_MISSING"

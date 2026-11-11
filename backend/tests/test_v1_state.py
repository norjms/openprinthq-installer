"""What the manager keeps in its data volume: progress that survives a restart (V1-MGR-02) and secrets
that never leave the secret file (V1-MGR-03)."""

import json
import logging
import stat

import pytest
from fastapi.testclient import TestClient

from manager import components as comp
from manager.interview import ComponentChoice
from manager.main import create_app
from manager.plan import Farm, load_plan
from manager.secrets import SecretStore
from manager.state import SECRETS_FILE, StateStore
from tests.support.v1 import make_installer


def _mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _installed(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.LEGACY_FARM, "Shop")
    installer.answer_access(False, "hub.example.test")
    installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "auth": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="need"),
        }
    )
    installer.start_apply(background=False)
    return installer, driver, hub, pg


@pytest.mark.req("V1-MGR-02")
def test_a_new_manager_on_the_same_data_folder_resumes_the_interview_where_it_was(tmp_path):
    first, *_ = make_installer(tmp_path)
    first.preflight("192.0.2.7")
    first.continue_preflight()
    first.answer_farm(Farm.OPENPRINTHQ, "Resumed workshop")
    before = first.view()

    second, *_ = make_installer(tmp_path)
    after = second.view()
    assert after == before
    assert after["stage"] == "access"
    assert after["install_id"] == before["install_id"]
    assert after["farm"]["workspace_name"] == "Resumed workshop"


@pytest.mark.req("V1-MGR-02")
def test_the_install_id_is_fixed_from_the_first_look(tmp_path):
    first, *_ = make_installer(tmp_path)
    install_id = first.view()["install_id"]
    second, *_ = make_installer(tmp_path)
    assert second.view()["install_id"] == install_id


@pytest.mark.req("V1-MGR-02")
def test_state_files_are_replaced_whole_never_written_in_place(tmp_path):
    store = StateStore(tmp_path)
    store.save_interview({"a": 1})
    store.save_interview({"a": 2})
    assert json.loads((tmp_path / "interview.json").read_text()) == {"a": 2}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["interview.json"]


@pytest.mark.req("V1-MGR-03")
def test_the_secret_file_is_readable_only_by_the_manager(tmp_path):
    store = StateStore(tmp_path)
    store.save_secrets(SecretStore({"secret:x.y": "value"}))
    assert _mode(tmp_path / SECRETS_FILE) == 0o600
    (tmp_path / SECRETS_FILE).chmod(0o644)
    assert store.load_secrets().get("secret:x.y") == "value"
    assert _mode(tmp_path / SECRETS_FILE) == 0o600


@pytest.mark.req("V1-MGR-03")
def test_secrets_never_reach_the_plan_the_state_or_api_responses(tmp_path):
    installer, *_ = _installed(tmp_path)
    secrets = installer.store.load_secrets()
    values = list(secrets.to_dict().values())
    assert len(values) >= 4  # database password, session secret, setup token, installer key
    assert secrets.has(comp.HUB_API_KEY)

    plan_text = (tmp_path / "data" / "interview.json").read_text()
    journal_text = (tmp_path / "data" / "apply.json").read_text()
    client = TestClient(create_app(installer.settings, installer))
    responses = [
        client.get("/api/v1/install/state").text,
        client.get("/api/v1/install/apply").text,
        client.get("/api/openapi.json").text,
    ]
    for value in values:
        assert value not in plan_text
        assert value not in journal_text
        for body in responses:
            assert value not in body
    view = client.get("/api/v1/install/state").json()
    assert view["secrets"][comp.DATABASE_PASSWORD] is True
    assert set(view["secrets"].values()) == {True}
    plan = load_plan(view["plan"])
    assert plan.components["database"].secret_refs == {}


@pytest.mark.req("V1-MGR-03")
def test_secrets_never_reach_the_logs(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    installer, *_ = _installed(tmp_path)
    values = installer.store.load_secrets().to_dict().values()
    assert caplog.records, "the apply logs nothing, so this test would prove nothing"
    for value in values:
        assert value not in caplog.text

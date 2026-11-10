import pytest
from fastapi.testclient import TestClient

from manager import __version__
from manager.config import DEFAULT_PORT, Settings
from manager.main import create_app
from tests.support.api import signed_in


def _settings(tmp_path) -> Settings:
    return Settings.from_env({"AHI_DATA_DIR": str(tmp_path / "data"), "AHI_BACKUP_SCHEDULE": "0"})


@pytest.mark.req("V0-SCAF-01")
def test_health_reports_service_version_and_build_kind(tmp_path):
    response = TestClient(create_app(_settings(tmp_path))).get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "artisanhub-manager",
        "version": __version__,
        "build": "source",
    }


@pytest.mark.req("V0-CON-01")
def test_default_port_is_18367_and_the_bind_address_is_configurable():
    defaults = Settings.from_env({})
    assert defaults.port == DEFAULT_PORT == 18367
    custom = Settings.from_env({"AHI_BIND": "127.0.0.1", "AHI_PORT": "18400"})
    assert (custom.bind, custom.port) == ("127.0.0.1", 18400)


@pytest.mark.req("V0-BUILD-04")
def test_the_registry_lists_routes_steps_and_error_codes(tmp_path):
    body = signed_in(create_app(_settings(tmp_path))).get("/api/v0/meta/registry").json()
    assert {"GET /health", "GET /api/v0/meta/registry", "POST /api/v0/plans/validate"} <= set(body["routes"])
    assert {"local.data_dir_writable", "example.service_health", "example.api_token"} <= set(body["steps"])
    assert "PLAN_INVALID" in body["error_codes"]

"""The manual install guide (V1-DOC-01) and catalogue-only errors (V1-DOC-02)."""

import json

import pytest
from fastapi.testclient import TestClient

from manager import components as comp
from manager.apply.runner import PHASES
from manager.config import Settings
from manager.errors import catalogue
from manager.guide import PHASE_MANUAL, render_install_guide
from manager.interview import ComponentChoice
from manager.main import create_app
from manager.plan import Farm
from manager.steps.base import registry
from tests.support.samples import check_golden
from tests.support.v1 import make_installer

V1_STEP_MODULES = ("database", "spoolman", "proxy", "reach", "auth", "backup")


def _v1_steps():
    return [s for k, s in sorted(registry().items()) if k.split(".")[0] in V1_STEP_MODULES]


@pytest.mark.req("V1-DOC-01")
def test_the_install_guide_covers_every_v1_step_and_phase_and_matches_the_golden_file():
    steps = _v1_steps()
    assert {s.id for s in steps} >= {
        "database.adopt", "database.manual", "spoolman.connect", "proxy.adopt", "reach.outside",
        "auth.connect", "auth.blueprint", "auth.signin", "backup.setup",
    }  # fmt: skip
    guide = render_install_guide(steps)
    check_golden("manual/install-guide.md", guide)
    for step in steps:
        assert f"Step ID: `{step.id}`" in guide and step.verify_description in guide
    # Every apply phase has its manual counterpart, in order.
    assert set(PHASE_MANUAL) == {pid for pid, _ in PHASES}
    positions = [guide.index(f"**{title}.**") for _, title in PHASES]
    assert positions == sorted(positions)
    # Every component the installer can run is there, by its pinned image.
    for image in (
        comp.HUB_IMAGE,
        comp.POSTGRES_IMAGE,
        comp.SPOOLMAN_IMAGE,
        comp.NPMPLUS_IMAGE,
        comp.AUTHENTIK_IMAGE,
    ):
        assert f"`{image}`" in guide
    # Secrets are described, never given.
    assert "<secret: database.password>" in guide and "<secret: auth.client_secret>" in guide
    assert "BEGIN" not in guide and chr(0x2014) not in guide


def _walk(node, path=""):
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("error", "warning") and isinstance(value, dict):
                yield f"{path}.{key}", value
            yield from _walk(value, f"{path}.{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _walk(value, f"{path}[{i}]")


@pytest.mark.req("V1-DOC-02")
def test_every_failure_the_state_shows_is_a_catalogue_entry_with_its_message_and_checks(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path, compose_version=None)
    installer.preflight("192.0.2.1:1")
    installer.continue_preflight()
    installer.answer_farm(Farm.OPENPRINTHQ, "Errors workshop")
    installer.answer_access(False, "hub.workshop.lan")
    installer.answer_components(
        {
            "database": ComponentChoice(choice="have", method="manual"),
            "spoolman": ComponentChoice(choice="need"),
            "auth": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
        }
    )
    view = installer.verify_step("database.manual", {"url": "postgresql://hub@db:5432/hub", "password": "x"})
    found = list(_walk(view))
    assert len(found) >= 2, json.dumps(view, indent=1)[:2000]
    codes = catalogue()
    for where, error in found:
        assert error["code"] in codes, where
        entry = codes[error["code"]]
        assert error["message"] == entry.message and error["check"] == list(entry.check), where


@pytest.mark.req("V1-DOC-02")
def test_every_error_the_api_returns_is_a_catalogue_entry_never_free_text(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    settings = Settings(
        bind="127.0.0.1", port=18367, data_dir=tmp_path / "data", resume_apply=False, backup_schedule=False
    )
    app = create_app(settings, installer)

    @app.get("/api/v1/install/boom-for-test")
    def boom():
        raise RuntimeError("a message that must not reach the user: secret-value-123")

    codes = catalogue()
    with TestClient(app, raise_server_exceptions=False) as client:
        cases = [
            (client.get("/api/v1/install/no-such-thing"), 404, "API_NOT_FOUND"),
            (client.delete("/api/v1/install/state"), 405, "API_METHOD_NOT_ALLOWED"),
            (client.post("/api/v1/install/farm", json={"farm": "both"}), 422, "REQUEST_INVALID"),
            (client.post("/api/v1/install/apply"), 400, None),
            (client.get("/api/v1/install/boom-for-test"), 500, "INTERNAL_ERROR"),
        ]
        for response, status, code in cases:
            assert response.status_code == status, response.text
            error = response.json()["error"]
            assert error["code"] in codes and (code is None or error["code"] == code)
            assert error["message"] == codes[error["code"]].message
            assert "secret-value-123" not in response.text


@pytest.mark.req("V1-DOC-02")
def test_the_errors_the_ui_makes_itself_are_catalogue_entries_with_the_same_words():
    import re
    from pathlib import Path

    frontend = Path(__file__).resolve().parents[2] / "frontend" / "src"
    codes = catalogue()
    found = set()
    for path in [*frontend.rglob("*.js"), *frontend.rglob("*.svelte")]:
        found |= set(re.findall(r"code: '([A-Z][A-Z0-9_]+)'", path.read_text(encoding="utf-8")))
    assert found >= {"MANAGER_UNREACHABLE", "INTERNAL_ERROR"}
    assert found <= set(codes), found - set(codes)
    api = (frontend / "lib" / "api.js").read_text(encoding="utf-8")
    assert codes["MANAGER_UNREACHABLE"].message in api
    for item in codes["MANAGER_UNREACHABLE"].check:
        assert item in api

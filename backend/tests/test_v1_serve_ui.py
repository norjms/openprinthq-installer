"""The manager serves the built installer screens on its own port (V1-UI-05), without catching the API."""

import pytest
from fastapi.testclient import TestClient

from manager.config import Settings
from manager.main import create_app
from tests.support.api import signed_in

pytestmark = pytest.mark.req("V1-UI-05")

INDEX = "<!doctype html><title>index</title>"
SHELL = "<!doctype html><title>shell</title>"
ASSET = "/_app/immutable/entry/start.abc123.js"


def _client(tmp_path, ui_dir=None) -> TestClient:
    env = {"AHI_DATA_DIR": str(tmp_path / "data"), "AHI_RESUME_APPLY": "0", "AHI_BACKUP_SCHEDULE": "0"}
    if ui_dir is not None:
        env["AHI_UI_DIR"] = str(ui_dir)
    return signed_in(create_app(Settings.from_env(env)))


@pytest.fixture
def ui(tmp_path):
    root = tmp_path / "ui"
    (root / "_app" / "immutable" / "entry").mkdir(parents=True)
    (root / "index.html").write_text(INDEX)
    (root / "200.html").write_text(SHELL)
    (root / ASSET.lstrip("/")).write_text("export const start = 1;\n")
    (root / "_app" / "version.json").write_text('{"version":"1"}')
    (tmp_path / "secrets").write_text("outside the UI folder")
    return root


def _catalogue(response, status: int, code: str) -> None:
    assert response.status_code == status
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["error"]["code"] == code


def test_the_root_serves_the_index_page_uncached(tmp_path, ui):
    response = _client(tmp_path, ui).get("/")
    assert response.status_code == 200
    assert response.text == INDEX
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["cache-control"] == "no-cache"


def test_a_deep_link_serves_the_app_shell_or_its_prerendered_page(tmp_path, ui):
    client = _client(tmp_path, ui)
    # Under /manage (B45); a screen asked for at the root is sent there.
    assert client.get("/restore", follow_redirects=False).headers["location"] == "/manage/restore"
    for path in ("/restore", "/restore/", "/guide/step/3"):
        response = client.get("/manage" + path, follow_redirects=False)
        assert response.status_code == 200, path
        assert response.text == SHELL, path
        assert response.headers["cache-control"] == "no-cache"
    (ui / "restore.html").write_text("<!doctype html><title>restore</title>")
    assert "restore" in client.get("/manage/restore").text
    assert (
        client.get("/manage/restore/").text == SHELL
    )  # its relative asset paths would not resolve from there
    (ui / "summary").mkdir()
    (ui / "summary" / "index.html").write_text("<!doctype html><title>summary</title>")
    assert "summary" in client.get("/manage/summary").text


def test_hashed_assets_are_cached_for_good_and_typed(tmp_path, ui):
    client = _client(tmp_path, ui)
    response = client.get("/manage" + ASSET)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/javascript; charset=utf-8"
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    version = client.get("/manage/_app/version.json")
    assert version.headers["content-type"] == "application/json"
    assert "immutable" not in version.headers.get("cache-control", "")


def test_head_is_answered_without_a_body(tmp_path, ui):
    response = _client(tmp_path, ui).head("/")
    assert response.status_code == 200
    assert response.content == b""


def test_a_missing_asset_is_a_404_not_the_app_shell(tmp_path, ui):
    _catalogue(_client(tmp_path, ui).get("/_app/immutable/missing.js"), 404, "API_NOT_FOUND")


def test_the_api_and_health_are_never_caught(tmp_path, ui):
    client = _client(tmp_path, ui)
    _catalogue(client.get("/api/nope"), 404, "API_NOT_FOUND")
    _catalogue(client.get("/api"), 404, "API_NOT_FOUND")
    _catalogue(client.post("/api/v0/plans/nope"), 404, "API_NOT_FOUND")
    _catalogue(client.get("/api/v0/plans/validate"), 405, "API_METHOD_NOT_ALLOWED")
    _catalogue(client.post("/health"), 405, "API_METHOD_NOT_ALLOWED")
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/api/openapi.json").status_code == 200


def test_other_methods_on_screens_keep_the_catalogue_answer(tmp_path, ui):
    client = _client(tmp_path, ui)
    _catalogue(client.post("/"), 404, "API_NOT_FOUND")
    _catalogue(client.delete("/restore"), 404, "API_NOT_FOUND")


@pytest.mark.parametrize(
    "path", ["/../secrets", "/%2e%2e/secrets", "/_app/%2e%2e/%2e%2e/secrets", "/..%2fsecrets"]
)
def test_paths_never_leave_the_ui_folder(tmp_path, ui, path):
    response = _client(tmp_path, ui).get(path)
    assert "outside the UI folder" not in response.text
    assert response.status_code in (200, 404)
    if response.status_code == 200:
        assert response.text in (INDEX, SHELL)


def test_the_resolver_refuses_traversal_and_symlinks_out(tmp_path, ui):
    from manager.ui import UiFiles

    files = UiFiles(ui)
    assert files.find("/../secrets") is None
    assert files.find("/_app/../../secrets") is None
    assert files.find("/a\x00b") is None
    (ui / "link").symlink_to(tmp_path / "secrets")
    assert files.find("/link") is None


def test_without_a_ui_folder_the_manager_is_api_only(tmp_path, ui):
    _catalogue(_client(tmp_path).get("/"), 404, "API_NOT_FOUND")
    _catalogue(_client(tmp_path, tmp_path / "missing").get("/"), 404, "API_NOT_FOUND")
    assert Settings.from_env({}).ui_dir is None

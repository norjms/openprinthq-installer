"""The Nuitka spike (round 5): the compiled manager must behave exactly like the source build.

Runs only in the build stage, against both images running side by side (scripts/ci/build.sh).
"""

import os
import re

import httpx
import pytest

from tests.support.samples import sample_plan

pytestmark = pytest.mark.build

STEPS = {"local.data_dir_writable", "example.service_health", "example.api_token"}


@pytest.fixture(scope="module")
def source():
    with httpx.Client(base_url=os.environ["AHI_SOURCE_URL"], timeout=10) as client:
        yield client


@pytest.fixture(scope="module")
def compiled():
    with httpx.Client(base_url=os.environ["AHI_COMPILED_URL"], timeout=10) as client:
        yield client


@pytest.mark.req("V0-BUILD-02")
def test_the_compiled_image_answers_health_as_a_compiled_build(source, compiled):
    assert source.get("/health").json()["build"] == "source"
    body = compiled.get("/health").json()
    assert body["status"] == "ok"
    assert body["build"] == "compiled"
    assert body["version"] == source.get("/health").json()["version"]


@pytest.mark.req("V0-BUILD-03")
def test_annotations_survive_compilation(source, compiled):
    assert compiled.get("/api/openapi.json").json() == source.get("/api/openapi.json").json()
    plan = sample_plan().model_dump(mode="json")
    for client in (source, compiled):
        ok = client.post("/api/v0/plans/validate", json=plan)
        assert ok.status_code == 200 and ok.json()["managed"] == ["demo"]
        bad = client.post("/api/v0/plans/validate", json={**plan, "farm": "both"})
        assert bad.status_code == 422
        missing = client.post("/api/v0/plans/validate", json={k: v for k, v in plan.items() if k != "farm"})
        assert missing.status_code == 422
        answers = {"install_id": "built-1", "farm": "legacy_farm", "hub_hostname": "Hub.Lan"}
        made = client.post("/api/v0/plans/from-answers", json=answers)
        assert made.status_code == 200 and made.json()["hostnames"] == {"hub": "hub.lan"}


@pytest.mark.req("V0-BUILD-04")
def test_decorator_registered_modules_are_in_the_compiled_build(source, compiled):
    expected = source.get("/api/v0/meta/registry").json()
    actual = compiled.get("/api/v0/meta/registry").json()
    assert actual == expected
    assert STEPS <= set(actual["steps"])
    assert len(actual["error_codes"]) >= 20


@pytest.mark.req("V0-CON-04")
def test_the_compiled_image_holds_only_first_party_code_on_a_plain_base():
    import docker

    client = docker.from_env()
    image = os.environ["AHI_COMPILED_IMAGE"]
    client.images.pull("debian", tag="bookworm-slim")

    def run(target: str, script: str) -> str:
        out = client.containers.run(target, entrypoint=["sh", "-c", script], remove=True)
        return out.decode().strip()

    packages = "dpkg-query -W -f '${Package}\\n' | sort"
    assert run(image, packages) == run("debian:bookworm-slim", packages), "extra system packages installed"
    assert run(image, "command -v python3 python node nginx redis-server postgres mysqld || true") == ""
    files = run(image, "test -x /app/artisanhub-manager && find /app -name catalogue.toml")
    assert files.endswith("manager/errors/catalogue.toml")


@pytest.mark.req("V1-UI-05")
@pytest.mark.parametrize("build", ["source", "compiled"])
def test_both_images_serve_the_installer_screens_without_catching_the_api(build, source, compiled):
    client = {"source": source, "compiled": compiled}[build]
    home = client.get("/")
    assert home.status_code == 200
    assert home.headers["content-type"].startswith("text/html")
    assert home.headers["cache-control"] == "no-cache"
    assert "_app/immutable/" in home.text and "__sveltekit" in home.text  # the SvelteKit app shell

    deep = client.get("/restore")
    assert deep.status_code == 200 and "__sveltekit" in deep.text

    # Prerendered pages name their assets relative to themselves ("./_app/..."), the fallback absolutely.
    assets = sorted(set(re.findall(r'_app/immutable/[^"\'\s]+\.js', home.text)))
    assert assets, "the app shell names no immutable assets"
    asset = client.get("/" + assets[0])
    assert asset.status_code == 200
    assert asset.headers["content-type"].startswith("text/javascript")
    assert "immutable" in asset.headers["cache-control"]

    missing = client.get("/api/nope")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "API_NOT_FOUND"
    assert client.get("/health").json()["build"] == build

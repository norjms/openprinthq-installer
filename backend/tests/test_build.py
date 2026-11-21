"""The Nuitka spike (round 5): the compiled manager must behave exactly like the source build.

Runs only in the build stage, against both images running side by side (scripts/ci/build.sh).
"""

import os
import re

import docker
import httpx
import pytest

from tests.support.samples import sample_plan

pytestmark = pytest.mark.build

STEPS = {"local.data_dir_writable", "example.service_health", "example.api_token"}


# The host commands, as the owner runs them with docker exec, in each image (V1-MGR-07).
ENTRY = {"source": ["python", "-m", "manager"], "compiled": ["/app/artisanhub-manager"]}
CONTAINER = {"source": "AHI_SOURCE_CONTAINER", "compiled": "AHI_COMPILED_CONTAINER"}
URL = {"source": "AHI_SOURCE_URL", "compiled": "AHI_COMPILED_URL"}
LINK = re.compile(
    r"^Sign in to the installer: open http://<this machine>:18367/manage/signin#([A-Za-z0-9_-]{40,}) ", re.M
)


def host_command(build: str, command: str) -> tuple[int, str, str]:
    container = docker.from_env().containers.get(os.environ[CONTAINER[build]])
    result = container.exec_run([*ENTRY[build], command], demux=True)
    out, err = result.output
    return result.exit_code, (out or b"").decode(), (err or b"").decode()


def _client(build: str):
    code, token, _ = host_command(build, "api-token")
    assert code == 0
    headers = {"Authorization": f"Bearer {token.strip()}"}
    return httpx.Client(base_url=os.environ[URL[build]], timeout=10, headers=headers)


@pytest.fixture(scope="module")
def source():
    with _client("source") as client:
        yield client


@pytest.fixture(scope="module")
def compiled():
    with _client("compiled") as client:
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
        answers = {"install_id": "built-1", "farm": "openprinthq", "hub_hostname": "Hub.Lan"}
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
    # The screens are under /manage (B45), where the hub's proxy serves them; the root sends a browser there.
    moved = client.get("/")
    assert moved.status_code == 307 and moved.headers["location"] == "/manage/"
    home = client.get("/manage/")
    assert home.status_code == 200
    assert home.headers["content-type"].startswith("text/html")
    assert home.headers["cache-control"] == "no-cache"
    assert "_app/immutable/" in home.text and "__sveltekit" in home.text  # the SvelteKit app shell

    deep = client.get("/manage/restore")
    assert deep.status_code == 200 and "__sveltekit" in deep.text

    # Prerendered pages name their assets relative to themselves ("./_app/..."), the fallback absolutely.
    assets = sorted(set(re.findall(r'_app/immutable/[^"\'\s]+\.js', home.text)))
    assert assets, "the app shell names no immutable assets"
    asset = client.get("/manage/" + assets[0])
    assert asset.status_code == 200
    assert asset.headers["content-type"].startswith("text/javascript")
    assert "immutable" in asset.headers["cache-control"]

    missing = client.get("/api/nope")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "API_NOT_FOUND"
    assert client.get("/health").json()["build"] == build


@pytest.mark.req("V1-MGR-06", "V1-MGR-07")
@pytest.mark.parametrize("build", ["source", "compiled"])
def test_both_images_need_the_sign_in_and_their_host_commands_make_links_and_tokens(build, source, compiled):
    signed_in = {"source": source, "compiled": compiled}[build]
    base = os.environ[URL[build]]
    with httpx.Client(base_url=base, timeout=10) as anonymous:
        for method, path in (("GET", "/api/v1/install/state"), ("GET", "/api/openapi.json"),
                             ("POST", "/api/v1/install/preflight")):  # fmt: skip
            refused = anonymous.request(method, path, json={})
            assert refused.status_code == 401, (method, path)
            assert refused.json()["error"]["code"] == "AUTH_REQUIRED"
        assert anonymous.get("/health").status_code == 200
        assert anonymous.get("/api/v1/auth/status").json() == {"signed_in": False}
        # The screens load, so the sign-in screen can show.
        assert anonymous.get("/manage/").status_code == 200

    # The start, with no browser signed in, wrote a link in the log.
    logs = docker.from_env().containers.get(os.environ[CONTAINER[build]]).logs().decode()
    assert LINK.search(logs), "no sign-in link in the manager's log"

    # signin-link: a new one-time link that signs a browser in, once.
    status, out, _ = host_command(build, "signin-link")
    assert status == 0
    code = LINK.search(out).group(1)
    with httpx.Client(base_url=base, timeout=10) as browser:
        answer = browser.post("/api/v1/auth/signin", json={"code": code})
        assert answer.status_code == 200, answer.text
        assert "httponly" in answer.headers["set-cookie"].lower()
        assert browser.get("/api/v1/auth/status").json() == {"signed_in": True}
        assert browser.get("/api/v1/install/state").status_code == 200
        again = httpx.post(f"{base}/api/v1/auth/signin", json={"code": code}, timeout=10)
        assert again.status_code == 401 and again.json()["error"]["code"] == "AUTH_CODE_INVALID"

        # api-token: a new token works and the one before stops; signout-all ends the browser's session.
        status, token, err = host_command(build, "api-token")
        assert status == 0 and "Authorization: Bearer" in err
        assert signed_in.get("/api/v1/install/state").status_code == 401
        fresh = {"Authorization": f"Bearer {token.strip()}"}
        assert httpx.get(f"{base}/api/v1/install/state", headers=fresh, timeout=10).status_code == 200
        signed_in.headers.update(fresh)
        assert host_command(build, "signout-all")[0] == 0
        assert browser.get("/api/v1/install/state").status_code == 401


@pytest.mark.req("V1-LIC-01")
@pytest.mark.parametrize("build", ["source", "compiled"])
def test_both_images_carry_the_license_agreement(build, source, compiled):
    client = {"source": source, "compiled": compiled}[build]
    body = client.get("/api/v1/install/license").json()
    assert body["text"].startswith("# OpenPrintHQ Installer License Agreement"), body
    assert body["sha256"] == source.get("/api/v1/install/license").json()["sha256"]
    assert {c["name"] for c in body["components"]} >= {"OpenPrintHQ", "OpenPrintHQ Farm"}

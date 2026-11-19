"""The manager as shipped: one container started as documented, with only its data volume and the Docker
socket (V1-MGR-01), keeping its progress across restarts (V1-MGR-02) and resuming an apply a restart cut
off without repeating finished work (V1-MGR-05).

Runs in the build stage against the source image (AHI_SOURCE_IMAGE), on the stage's own network.
"""

import json
import os
import re
import socket
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import docker
import httpx
import pytest

from manager import components as comp
from manager.driver.base import INSTALL_LABEL
from tests.support.records import FakeRecordService
from tests.support.v1 import LOGIN

pytestmark = pytest.mark.build

DOCS = Path(__file__).resolve().parents[2] / "docs" / "running-the-manager.md"
# The existing proxy's upstreams are host ports here: a pair picked per run, so two runs on one machine never
# want the same ones.
HUB_PORT = 20000 + 2 * (uuid.uuid4().int % 4999)
AUTH: dict[str, str] = {}


def _documented_command() -> str:
    text = DOCS.read_text(encoding="utf-8")
    block = re.search(r"```sh\n(docker run .*?)\n```", text, re.S)
    assert block, "running-the-manager.md has no docker run block"
    return block.group(1).replace("\\\n", " ")


@pytest.mark.req("V1-MGR-01")
def test_the_documented_command_mounts_only_the_data_volume_and_the_docker_socket():
    command = _documented_command()
    mounts = re.findall(r"(?:-v|--volume)\s+(\S+)", command)
    assert mounts == ["artisanhub-manager:/data", "/var/run/docker.sock:/var/run/docker.sock"]
    assert "-p 18367:18367" in command
    assert "--privileged" not in command and "--network host" not in command
    assert "AHI_HOST_COMPOSE_VERSION" in command
    # B2: the machine's address goes into the sign-in link, so the link opens as printed.
    assert 'AHI_HOST_ADDRESS="$(hostname -I | cut -d" " -f1)"' in command


MANAGER_ENV: dict[str, str] = {"AHI_HOST_COMPOSE_VERSION": "2.29.7"}


@pytest.fixture(scope="module")
def record_service():
    """A stand-in for the license record service (B19), served from this test's own container on the build
    network, so the manager as shipped can accept the agreement without writing a real record."""
    service = FakeRecordService()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers.get("content-length", "0"))) or b"{}")
            answer = service.post(self.path, json=body, timeout=10)
            raw = json.dumps(answer.json()).encode()
            self.send_response(answer.status_code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("0.0.0.0", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    MANAGER_ENV["AHI_LICENSE_RECORD_URL"] = (
        f"http://{socket.gethostname()}:{server.server_port}/v1/acceptances"
    )
    MANAGER_ENV["AHI_LICENSE_RECORD_KEY"] = service.public_key
    try:
        yield service
    finally:
        server.shutdown()


@pytest.fixture
def manager(record_service):
    image = os.environ.get("AHI_SOURCE_IMAGE")
    network = os.environ.get("AHI_BUILD_NETWORK")
    if not image or not network:
        pytest.skip("needs AHI_SOURCE_IMAGE and AHI_BUILD_NETWORK from scripts/ci/build.sh")
    client = docker.from_env()
    tag = uuid.uuid4().hex[:6]
    volume = f"ahi-mgr-{tag}"
    name = f"ahi-mgr-{tag}"
    labels = {"artisanhub.managed": "true", INSTALL_LABEL: f"mgr-{tag}"}
    client.volumes.create(volume, labels=labels)
    # As documented: the data volume, the Docker socket, and the Compose version. The port is reached
    # over the build network here rather than published, so parallel runs cannot collide on it.
    container = client.containers.run(
        image,
        name=name,
        detach=True,
        labels=labels,
        network=network,
        volumes={
            volume: {"bind": "/data", "mode": "rw"},
            "/var/run/docker.sock": {"bind": "/var/run/docker.sock"},
        },
        # The test drives the API from another container, which the closed port refuses after the install
        # (B45, V2-MANAGE-03, tested apart); here it stays open.
        environment={**MANAGER_ENV, "AHI_LOCK_AFTER_INSTALL": "0"},
        restart_policy={"Name": "unless-stopped"},
    )
    base = f"http://{name}:18367"
    _wait_up(base)
    # The manager needs its sign-in (V1-MGR-06): a script uses the API token from the host command.
    made = container.exec_run(["python", "-m", "manager", "api-token"], demux=True)
    assert made.exit_code == 0
    AUTH["Authorization"] = f"Bearer {made.output[0].decode().strip()}"
    # The license agreement comes first (B9), as a script accepts it.
    version = httpx.get(f"{base}/api/v1/install/license", headers=AUTH, timeout=10).json()["version"]
    accepted = httpx.post(f"{base}/api/v1/install/license/accept", json={"version": version}, headers=AUTH)
    assert accepted.status_code == 200, accepted.text
    assert len(record_service.received) == 1, (
        "the acceptance was recorded, with a receipt the manager checked"
    )
    try:
        yield client, container, base
    finally:
        state = (
            httpx.get(f"{base}/api/v1/install/state", headers=AUTH, timeout=10).json() if _up(base) else {}
        )
        install_id = state.get("install_id")
        # By name: the test may have replaced the container, as an upgrade does.
        for c in client.containers.list(all=True, filters={"name": f"^{name}$"}):
            c.remove(force=True)
        if install_id:
            selector = {"label": [f"{INSTALL_LABEL}={install_id}"]}
            for c in client.containers.list(all=True, filters=selector):
                c.remove(force=True)
            for n in client.networks.list(filters=selector):
                n.remove()
            for v in client.volumes.list(filters=selector):
                v.remove(force=True)
        client.volumes.get(volume).remove(force=True)


def _up(base: str) -> bool:
    try:
        return httpx.get(f"{base}/health", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


def _wait_up(base: str, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while not _up(base):
        assert time.monotonic() < deadline, f"the manager at {base} did not come up"
        time.sleep(1)


def _post(base: str, path: str, body: dict | None = None) -> dict:
    response = httpx.post(f"{base}/api/v1/install/{path}", json=body or {}, headers=AUTH, timeout=120)
    assert response.status_code in (200, 202), response.text
    return response.json()


def _restart(container, base: str) -> None:
    container.restart(timeout=2)
    _wait_up(base)


@pytest.mark.req("V1-MGR-01", "V1-MGR-02", "V1-MGR-05")
def test_the_manager_installs_resumes_its_interview_and_its_apply_across_restarts(manager):
    client, container, base = manager
    # B34: the hub is named first; OpenPrintHQ Farm is the only farm, so there is no farm question.
    first = _post(
        base,
        "access",
        {
            "away_from_home": False,
            "hub_hostname": "hub.container.example.test",
            "shop_name": "Container workshop",
        },
    )
    assert first["stage"] == "preflight"

    # V1-MGR-02: a restart in the middle of the interview loses nothing.
    _restart(container, base)
    state = httpx.get(f"{base}/api/v1/install/state", headers=AUTH, timeout=10).json()
    assert (state["install_id"], state["stage"]) == (first["install_id"], "preflight")
    assert state["access"]["shop_name"] == "Container workshop"
    assert "farm" not in state

    checked = _post(base, "preflight")
    assert {c["id"] for c in checked["preflight"]["checks"]} >= {"preflight.docker_engine", "preflight.disk"}
    assert _post(base, "preflight/continue")["stage"] == "components"
    _post(
        base,
        "components",
        {
            "answers": {
                "database": {"choice": "need"},
                "spoolman": {"choice": "need"},
                "proxy": {"choice": "have", "hub_port": HUB_PORT, "auth_port": HUB_PORT + 1},
                "auth": {"choice": "need"},
            }
        },
    )
    # The steps asked before the install (V2-OWNER-01, V2-OWNER-03): the owner's login, and backups left for
    # later, as a script would through the API.
    _post(base, "steps/owner.account/verify", {"values": dict(LOGIN)})
    _post(base, "steps/backup.setup/defer")
    _post(base, "apply")

    # V1-MGR-05: restart while the hub is starting, after the database and Spoolman are done.
    deadline = time.monotonic() + 600
    while True:
        journal = httpx.get(f"{base}/api/v1/install/apply", headers=AUTH, timeout=10).json()
        phases = {p["id"]: p for p in journal.get("phases", [])}
        if phases.get("hub", {}).get("status") in ("running", "done"):
            break
        assert journal.get("state") != "failed", journal
        assert time.monotonic() < deadline, journal
        time.sleep(0.5)
    install_id = state["install_id"]
    db_name = f"ahi-{install_id}-database-postgres"
    db_id = client.containers.get(db_name).id
    done_before = {pid: p.get("finished") for pid, p in phases.items() if p["status"] == "done"}
    _restart(container, base)

    deadline = time.monotonic() + 600
    while True:
        journal = httpx.get(f"{base}/api/v1/install/apply", headers=AUTH, timeout=10).json()
        if journal.get("state") in ("done", "failed"):
            break
        assert time.monotonic() < deadline, journal
        time.sleep(1)
    assert journal["state"] == "done", journal
    phases = {p["id"]: p for p in journal["phases"]}
    for pid, finished in done_before.items():
        assert phases[pid]["finished"] == finished, f"{pid} ran again after the restart"
    assert client.containers.get(db_name).id == db_id
    state = httpx.get(f"{base}/api/v1/install/state", headers=AUTH, timeout=10).json()
    assert state["stage"] == "summary"
    assert state["secrets"][comp.HUB_API_KEY] is True

    # Upgrading means removing the container and running the documented command with a new image. The
    # new container must join the stack network again by itself, or it cannot reach Authentik (found in
    # the hand install on the lab VM).
    data = next(m["Name"] for m in container.attrs["Mounts"] if m["Destination"] == "/data")
    image, name, labels = container.image, container.name, container.labels
    container.remove(force=True)
    container = client.containers.run(
        image,
        name=name,
        detach=True,
        labels=labels,
        network=os.environ["AHI_BUILD_NETWORK"],
        volumes={
            data: {"bind": "/data", "mode": "rw"},
            "/var/run/docker.sock": {"bind": "/var/run/docker.sock"},
        },
        # The test drives the API from another container, which the closed port refuses after the install
        # (B45, V2-MANAGE-03, tested apart); here it stays open.
        environment={**MANAGER_ENV, "AHI_LOCK_AFTER_INSTALL": "0"},
        restart_policy={"Name": "unless-stopped"},
    )
    _wait_up(base)
    container.reload()
    assert f"ahi-{install_id}-net" in container.attrs["NetworkSettings"]["Networks"]
    # The sign-in is kept in the data volume, so the token still works in the new container.
    link = httpx.post(f"{base}/api/v1/install/auth/password-link", headers=AUTH, timeout=60)
    assert link.status_code == 200, link.text

"""v1 end to end with an Authentik the user already runs: set up with a token (V1-AUTH-01) and from the
generated blueprint (V1-AUTH-03), each followed by a real sign-in (V1-AUTH-02).

The "existing" Authentik is a throwaway one, on its own labelled network, joined to each install's stack
network under the name existing-authentik as a user's would be reachable on theirs. It speaks plain HTTP
there, which the hub and the test both accept for an issuer they reach directly.
"""

import json
import socket
import ssl
import time

import httpx
import pytest

from manager import authentik as ak
from manager import components as comp
from manager.apply.engine import teardown
from manager.config import Settings
from manager.driver.base import ContainerSpec, Mount, install_labels
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.plan import Farm
from tests.support.signin import create_person, sign_in

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
EXISTING = "existing-authentik"
TOKEN = "existing-authentik-token-0123456789abcdef"
BASE = f"http://{EXISTING}:9000"


@pytest.fixture
def existing_authentik(docker_driver, e2e_install_id):
    ak_id = f"{e2e_install_id}-ak"
    labels = install_labels(ak_id)
    net = f"ahi-{ak_id}-net"
    docker_driver.create_network(net, labels)
    env_common = (
        ("AUTHENTIK_POSTGRESQL__HOST", "existing-authentik-db"),
        ("AUTHENTIK_POSTGRESQL__NAME", "authentik"),
        ("AUTHENTIK_POSTGRESQL__USER", "authentik"),
        ("AUTHENTIK_POSTGRESQL__PASSWORD", "existing-db-pw"),
        ("AUTHENTIK_SECRET_KEY", "existing-secret-key-0123456789abcdefghijklmnopqrstuvwxyz"),
        ("AUTHENTIK_BOOTSTRAP_TOKEN", TOKEN),
        ("AUTHENTIK_BOOTSTRAP_EMAIL", "admin@existing.example.test"),
    )
    specs = [
        ContainerSpec(
            name=f"ahi-{ak_id}-db",
            image=comp.POSTGRES_IMAGE,
            env=(
                ("POSTGRES_DB", "authentik"),
                ("POSTGRES_USER", "authentik"),
                ("POSTGRES_PASSWORD", "existing-db-pw"),
            ),
            network=net,
            aliases=("existing-authentik-db",),
            mounts=(Mount(f"ahi-{ak_id}-db", "/var/lib/postgresql/data"),),
            labels=tuple(labels.items()),
        ),
        ContainerSpec(
            name=f"ahi-{ak_id}-server",
            image=comp.AUTHENTIK_IMAGE,
            command=("server",),
            env=env_common,
            network=net,
            aliases=(EXISTING,),
            mounts=(Mount(f"ahi-{ak_id}-data", "/data"),),
            labels=tuple(labels.items()),
        ),
        ContainerSpec(
            name=f"ahi-{ak_id}-worker",
            image=comp.AUTHENTIK_IMAGE,
            command=("worker",),
            env=env_common,
            network=net,
            mounts=(Mount(f"ahi-{ak_id}-data", "/data"),),
            labels=tuple(labels.items()),
        ),
    ]
    try:
        for spec in specs:
            if not docker_driver.image_present(spec.image):
                docker_driver.pull(spec.image)
            docker_driver.create_volume(spec.mounts[0].volume, labels)
            docker_driver.create_container(spec)
            docker_driver.start(spec.name)
        docker_driver.connect(net, ME)
        deadline = time.monotonic() + 300
        while True:
            try:
                with ak.Authentik(BASE, TOKEN) as api:
                    api.ready()
                break
            except Exception:
                assert time.monotonic() < deadline, docker_driver.logs(specs[1].name, tail=40)
                time.sleep(3)
        yield specs[1].name
    finally:
        teardown(ak_id, docker_driver, remove_data=True, detach=(ME,))


def _install(tmp_path, driver, install_id, server, auth_choice, before_apply):
    """Install with the existing Authentik joined to this install's stack network."""
    labels = install_labels(install_id)
    net = f"ahi-{install_id}-net"
    driver.create_network(net, labels)
    driver.connect(net, server, aliases=(EXISTING,))
    data = tmp_path / install_id
    data.mkdir()
    installer = Installer(
        Settings(bind="127.0.0.1", port=18367, data_dir=data, self_container=ME, resume_apply=False),
        driver_factory=lambda: driver,
        apply_overrides={"wait_seconds": 300},
    )
    state = installer.load()
    state.install_id = install_id
    installer.save(state)
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.OPENPRINTHQ, "Existing sign-in")
    installer.answer_access(False, f"hub.{install_id}.example.test")
    installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="skip"),
            "proxy": ComponentChoice(choice="need"),
            "auth": auth_choice,
        }
    )
    before_apply(installer)
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
    return installer


def _step(view, step_id):
    return next(s for s in view["steps"] if s["id"] == step_id)["result"]


def _signs_in(installer, username):
    create_person(BASE, TOKEN, username, "Tester-password-1!")
    hub = f"https://{installer.load().plan.hostnames['hub']}"
    session = sign_in(
        hub, username, "Tester-password-1!", ssl.create_default_context(cadata=installer.ca_certificate())
    )
    me = session.get(f"{hub}/api/me").json()
    assert me["user"]["username"] == username and me["team"]["role"] == "owner"
    assert _step(installer.verify_step("auth.signin", {}), "auth.signin")["status"] == "passed"


def _provider() -> dict:
    with ak.Authentik(BASE, TOKEN) as api:
        found = api._one("/providers/oauth2/", name=ak.PROVIDER_NAME) or {}  # noqa: SLF001
    # Authentik lists a provider's mappings in no fixed order.
    return {**found, "property_mappings": sorted(found.get("property_mappings", []))}


@pytest.mark.req("V1-AUTH-01", "V1-AUTH-02")
def test_an_existing_authentik_set_up_with_a_token_signs_people_in(
    existing_authentik, docker_driver, e2e_install_id, tmp_path
):
    install_id = f"{e2e_install_id}-t"

    def connect(installer):
        values = {"url": BASE, "token": TOKEN}
        assert _step(installer.verify_step("auth.connect", values), "auth.connect")["status"] == "passed"
        before = _provider()
        # Running it again changes nothing in Authentik.
        assert _step(installer.verify_step("auth.connect", values), "auth.connect")["status"] == "passed"
        assert _provider() == before
        assert TOKEN not in json.dumps(installer.store.load_secrets().to_dict())

    try:
        installer = _install(
            tmp_path,
            docker_driver,
            install_id,
            existing_authentik,
            ComponentChoice(choice="have", method="token"),
            connect,
        )
        assert installer.load().plan.components["auth"].options["issuer"] == ak.issuer(BASE)
        _signs_in(installer, "token-tester")
    finally:
        teardown(install_id, docker_driver, remove_data=True, detach=(ME, existing_authentik))


@pytest.mark.req("V1-AUTH-03", "V1-AUTH-02")
def test_an_existing_authentik_set_up_from_the_blueprint_signs_people_in(
    existing_authentik, docker_driver, e2e_install_id, tmp_path
):
    install_id = f"{e2e_install_id}-b"

    def import_blueprint(installer):
        first = _step(installer.verify_step("auth.blueprint", {"url": BASE}), "auth.blueprint")
        assert first["error"]["code"] == "AUTH_NOT_SET_UP"
        text = installer.auth_blueprint()
        # The person running the installer imports it in Authentik; here through Authentik's own import API.
        response = httpx.post(
            f"{BASE}/api/v3/managed/blueprints/import/",
            headers={"Authorization": f"Bearer {TOKEN}"},
            files={"file": ("artisanhub.yaml", text.encode(), "application/x-yaml")},
            timeout=60,
        )
        assert response.status_code == 200 and response.json().get("success") is True, response.text[:500]
        deadline = time.monotonic() + 60
        while True:
            result = _step(installer.verify_step("auth.blueprint", {"url": BASE}), "auth.blueprint")
            if result["status"] == "passed" or time.monotonic() > deadline:
                break
            time.sleep(2)
        assert result["status"] == "passed", result

    try:
        installer = _install(
            tmp_path,
            docker_driver,
            install_id,
            existing_authentik,
            ComponentChoice(choice="have", method="blueprint"),
            import_blueprint,
        )
        assert _provider()["client_secret"] == installer.store.load_secrets().get(comp.AUTH_CLIENT_SECRET)
        _signs_in(installer, "blueprint-tester")
    finally:
        teardown(install_id, docker_driver, remove_data=True, detach=(ME, existing_authentik))

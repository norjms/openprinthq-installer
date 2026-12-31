"""v1 end to end against real Docker: a full install of the hub with a managed database and Spoolman, the
hub driven from outside through its own APIs, and the database and Spoolman steps against throwaway
"existing" services. The test process acts as the manager: it joins the stack network as the manager does.

Every container, network and volume carries this run's install label and is removed afterwards
(V1-ENV-01). Nothing here contacts an existing service.

Needs the pinned hub image present or pullable; CI pulls it before the run (scripts/ci/e2e.sh).
"""

import json
import os
import re
import socket
import time

import httpx
import pytest

from manager import components as comp
from manager.apply.engine import network_name, teardown
from manager.config import Settings
from manager.driver.base import INSTALL_LABEL, ContainerSpec, install_labels
from manager.errors import InstallerError
from manager.hubclient import HubClient
from manager.installer import Installer
from manager.interview import ComponentChoice
from tests.support.v1 import with_login

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()


def _settings(tmp_path) -> Settings:
    data = tmp_path / "data"
    data.mkdir()
    return Settings(bind="127.0.0.1", port=18367, data_dir=data, self_container=ME, resume_apply=False)


def _leftovers(driver, install_id):
    selector = {INSTALL_LABEL: install_id}
    return (
        driver.list_containers(selector),
        driver.list_networks(selector),
        driver.list_volumes(selector),
    )


def _anonymous_volumes(driver, install_id) -> set[str]:
    """The unlabelled volumes the install's containers use: what an image's VOLUME line leaves if a removal
    forgets it. Only this install's: other installs run beside it, in the other end to end shards."""
    names = set()
    for container in driver.list_containers({INSTALL_LABEL: install_id}):
        for mount in driver._api.inspect_container(container.name).get("Mounts") or []:  # noqa: SLF001
            if mount.get("Type") == "volume" and re.fullmatch(r"[0-9a-f]{64}", mount.get("Name", "")):
                names.add(mount["Name"])
    return names


def _still_there(driver, volumes: set[str]) -> set[str]:
    return volumes & {v["Name"] for v in driver._api.volumes().get("Volumes") or []}  # noqa: SLF001


@pytest.fixture(scope="module")
def installed(docker_driver, tmp_path_factory):
    """A full install, made once for the tests in this module, which only read it or try changes it must
    refuse. Torn down afterwards with its data, which is itself checked."""
    import uuid

    e2e_install_id = f"e2e-{os.environ.get('AHI_E2E_RUN', 'local').lower()}-{uuid.uuid4().hex[:6]}"
    tmp_path = tmp_path_factory.mktemp("installed")
    installer = Installer(
        _settings(tmp_path),
        driver_factory=lambda: docker_driver,
        apply_overrides={"wait_seconds": 240},
    )
    state = installer.load()
    state.install_id = e2e_install_id
    installer.save(state)
    try:
        with_login(installer)
        installer.preflight(None)
        installer.answer_access(False, "hub.e2e.example.test", "Test workshop")
        installer.continue_preflight()
        installer.answer_components(
            {
                "database": ComponentChoice(choice="need"),
                "spoolman": ComponentChoice(choice="need"),
                "proxy": ComponentChoice(choice="need"),
            }
        )
        view = installer.start_apply(background=False)
        if view["apply"]["state"] != "done":
            logs = {
                c.name: docker_driver.logs(c.name, tail=40)
                for c in docker_driver.list_containers({INSTALL_LABEL: e2e_install_id})
            }
            pytest.fail(f"apply failed: {json.dumps(view['apply'], indent=1)}\n{json.dumps(logs, indent=1)}")
        yield installer, docker_driver
    finally:
        anonymous = _anonymous_volumes(docker_driver, e2e_install_id)
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))
        assert _leftovers(docker_driver, e2e_install_id) == ([], [], [])
        assert _still_there(docker_driver, anonymous) == set()


def _key(installer) -> str:
    return installer.store.load_secrets().get(comp.HUB_API_KEY)


@pytest.mark.req("V1-FARM-02", "V1-HUB-03", "V1-ENV-01")
def test_a_full_install_sets_up_the_hub_through_its_setup_api(installed):
    installer, driver = installed
    hub = HubClient(comp.hub_url())
    status = hub.setup_status()
    assert (status.complete, status.farm) == (True, "openprinthq")
    assert _key(installer).startswith("ahk_")
    # The one-time setup refuses a second run, from the installer or anyone else.
    with pytest.raises(InstallerError) as excinfo:
        hub.initialize(installer.store.load_secrets().get(comp.HUB_SETUP_TOKEN), "openprinthq", "Again")
    assert excinfo.value.code in ("HUB_SETUP_ALREADY_DONE", "HUB_SETUP_TOKEN_REFUSED")
    # Everything the install made is labelled for it.
    for container in driver.list_containers({INSTALL_LABEL: installer.load().install_id}):
        assert container.labels["artisanhub.managed"] == "true"


@pytest.mark.req("V1-HUB-05", "V1-HUB-01")
def test_the_hub_reports_ready_and_runs_the_pinned_image(installed):
    installer, driver = installed
    body = HubClient(comp.hub_url()).health()
    assert body["database"] == "ok" and body["migrations"] == "done" and body["setup_complete"] is True
    install_id = installer.load().install_id
    hub_containers = [c for c in driver.list_containers({INSTALL_LABEL: install_id}) if "-hub-" in c.name]
    # The hub, its worker and, beside them, its slicer and the program for adjustable models.
    assert sorted(c.image for c in hub_containers) == sorted(
        [comp.HUB_IMAGE, comp.HUB_IMAGE, comp.OPHQ_SLICER_IMAGE, comp.OPENSCAD_IMAGE]
    )
    assert all(c.running for c in hub_containers)


@pytest.mark.req("V1-HUB-01")
def test_no_container_of_a_finished_install_is_unhealthy(installed):
    # The hand install on the lab VM found the hub worker reported unhealthy for good, with the installer
    # saying all was done. Whatever declares a health check must pass it once the install has finished.
    installer, driver = installed
    install_id = installer.load().install_id
    deadline = time.monotonic() + 90
    while True:
        states = [driver.inspect(c.name) for c in driver.list_containers({INSTALL_LABEL: install_id})]
        unhealthy = [s.name for s in states if s and s.health == "unhealthy"]
        starting = [s.name for s in states if s and s.health == "starting"]
        if unhealthy or not starting or time.monotonic() > deadline:
            break
        time.sleep(3)
    assert unhealthy == [] and starting == []
    worker = next(s for s in states if s and s.name.endswith("-hub-hub-worker"))
    assert worker.health == ""


@pytest.mark.req("V1-DB-01")
def test_the_managed_database_is_reachable_only_on_the_stack_network(installed):
    installer, driver = installed
    install_id = installer.load().install_id
    db = driver.inspect(f"ahi-{install_id}-database-postgres")
    assert db is not None and db.running
    assert db.networks == (network_name(installer.load().plan),)
    raw = driver._api.inspect_container(db.name)  # noqa: SLF001 - the published ports, as Docker sees them
    assert not raw["HostConfig"]["PortBindings"]
    assert not any(raw["NetworkSettings"]["Ports"].get(p) for p in raw["NetworkSettings"]["Ports"] or {})
    plan_text = (installer.settings.data_dir / "interview.json").read_text()
    assert installer.store.load_secrets().get(comp.DATABASE_PASSWORD) not in plan_text


@pytest.mark.req("V1-SPOOL-01", "V1-SPOOL-04")
def test_the_managed_spoolman_runs_and_the_hubs_own_connection_test_passes(installed):
    installer, driver = installed
    info = httpx.get(f"{comp.spoolman_url(installer.load().plan)}/api/v1/info", timeout=10).json()
    assert "version" in info
    ok, message = HubClient(comp.hub_url()).test_connection(_key(installer), "spoolman")
    assert ok, message


@pytest.mark.req("V1-FARM-03")
def test_after_setup_the_hub_runs_openprinthq_farm_and_knows_no_other(installed):
    installer, _ = installed
    assert HubClient(comp.hub_url()).setup_status().farm == "openprinthq"
    # The hub knows no other farm: a connection to one is not a service it has.
    with pytest.raises(InstallerError) as excinfo:
        HubClient(comp.hub_url()).set_connection(
            _key(installer), "legacy_farm", {"url": "http://wt.example.test"}
        )
    assert excinfo.value.code == "HUB_BAD_RESPONSE"
    assert "answered 404" in excinfo.value.detail


# Existing services: a throwaway PostgreSQL and Spoolman standing in for ones the user already runs.


@pytest.fixture
def existing(docker_driver, e2e_install_id):
    labels = install_labels(e2e_install_id)
    net = f"ahi-{e2e_install_id}-existing"
    docker_driver.create_network(net, labels)
    services = {
        "existing-db": ContainerSpec(
            name=f"ahi-{e2e_install_id}-existing-db",
            image=comp.POSTGRES_IMAGE,
            env=(("POSTGRES_PASSWORD", "throwaway-admin"),),
            network=net,
            aliases=("existing-db",),
            labels=tuple(labels.items()),
        ),
        "existing-spoolman": ContainerSpec(
            name=f"ahi-{e2e_install_id}-existing-spoolman",
            image=comp.SPOOLMAN_IMAGE,
            network=net,
            aliases=("existing-spoolman",),
            labels=tuple(labels.items()),
        ),
    }
    try:
        for spec in services.values():
            if not docker_driver.image_present(spec.image):
                docker_driver.pull(spec.image)
            docker_driver.create_container(spec)
            docker_driver.start(spec.name)
        docker_driver.connect(net, ME)
        yield
    finally:
        anonymous = _anonymous_volumes(docker_driver, e2e_install_id)
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))
        assert _leftovers(docker_driver, e2e_install_id) == ([], [], [])
        # The stand-in PostgreSQL has nothing mounted at its VOLUME path; its anonymous volume goes too.
        assert _still_there(docker_driver, anonymous) == set()


def _eventually(fn, timeout=120):
    deadline = time.monotonic() + timeout
    while True:
        try:
            return fn()
        except Exception:
            if time.monotonic() > deadline:
                raise
            time.sleep(2)


def _at_steps(tmp_path, docker_driver, database, spoolman):
    installer = Installer(_settings(tmp_path), driver_factory=lambda: docker_driver)
    with_login(installer)
    installer.preflight(None)
    installer.answer_access(False, "hub.e2e.example.test", "Test workshop")
    installer.continue_preflight()
    installer.answer_components(
        {
            "database": database,
            "spoolman": spoolman,
            "proxy": ComponentChoice(choice="have"),
        }
    )
    return installer


@pytest.mark.req("V1-DB-02")
def test_adopting_an_existing_postgres_creates_the_hubs_database_and_forgets_the_admin_login(
    existing, docker_driver, tmp_path
):
    installer = _at_steps(
        tmp_path,
        docker_driver,
        ComponentChoice(choice="have", method="adopt"),
        ComponentChoice(choice="need"),
    )
    values = {"host": "existing-db", "admin_user": "postgres", "admin_password": "throwaway-admin"}

    def verified():
        view = installer.verify_step("database.adopt", values)
        result = view["steps"][1]["result"]
        assert result["status"] == "passed", result
        return result

    result = _eventually(verified)
    assert result["detail"] == "postgresql://artisanhub@existing-db:5432/artisanhub"
    from manager.pg import connect

    conn = connect(
        host="existing-db",
        port=5432,
        user="artisanhub",
        password=installer.store.load_secrets().get(comp.DATABASE_PASSWORD),
        database="artisanhub",
    )
    owner = conn.run("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = 'artisanhub'")
    conn.close()
    assert owner == [["artisanhub"]]
    stored = "".join(p.read_text() for p in installer.settings.data_dir.iterdir() if p.is_file())
    assert "throwaway-admin" not in stored


@pytest.mark.req("V1-SPOOL-02")
def test_connecting_an_existing_spoolman_is_verified_with_a_real_api_call(existing, docker_driver, tmp_path):
    installer = _at_steps(
        tmp_path, docker_driver, ComponentChoice(choice="need"), ComponentChoice(choice="have")
    )

    def verified():
        view = installer.verify_step("spoolman.connect", {"url": "http://existing-spoolman:8000"})
        result = view["steps"][1]["result"]
        assert result["status"] == "passed", result
        return result

    assert _eventually(verified)["detail"].startswith("Spoolman ")
    view = installer.verify_step("spoolman.connect", {"url": "http://existing-db:5432"})
    assert view["steps"][1]["result"]["error"]["code"] in ("SPOOL_UNREACHABLE", "SPOOL_NOT_SPOOLMAN")


@pytest.mark.req("V1-PRE-01")
def test_preflight_reads_the_real_docker_host_and_probes_real_ports(docker_driver, e2e_install_id, tmp_path):
    installer = Installer(_settings(tmp_path), driver_factory=lambda: docker_driver)
    state = installer.load()
    state.install_id = e2e_install_id
    installer.save(state)
    checks = {c["id"]: c for c in installer.preflight("127.0.0.1:9")["preflight"]["checks"]}
    assert checks["preflight.docker_engine"]["status"] == "passed"
    assert checks["preflight.arch"]["status"] == "passed"
    assert checks["preflight.port_80"]["status"] == "passed"
    # Nothing listens on port 9 here, so the machine answers and refuses: on the network, but no printer (B3).
    assert checks["preflight.printer"]["warning"]["code"] == "PRE_PRINTER_NO_PORT"
    assert _leftovers(docker_driver, e2e_install_id)[0] == []  # the port probes cleaned up after themselves


# The managed proxy, for a hub used at home (the install above answers "only at home").


def _hub_https(installer) -> str:
    return f"https://{installer.load().plan.hostnames['hub']}"


@pytest.mark.req("V1-PROXY-03")
def test_the_managed_proxy_serves_the_hub_and_has_no_admin_interface(installed):
    installer, driver = installed
    install_id = installer.load().install_id
    name = f"ahi-{install_id}-proxy-{comp.CADDY_HOST}"
    raw = driver._api.inspect_container(name)  # noqa: SLF001
    published = sorted(p.split("/")[0] for p, b in (raw["HostConfig"]["PortBindings"] or {}).items() if b)
    assert published == ["443", "80"]
    # Caddy's admin API is off: nothing on the stack network can change its configuration.
    with pytest.raises(httpx.HTTPError):
        httpx.get(f"http://{comp.CADDY_HOST}:2019/config/", timeout=5)
    response = httpx.get(f"{_hub_https(installer)}/healthz", verify=False, timeout=10)
    assert response.status_code == 200 and response.json()["setup_complete"] is True


@pytest.mark.req("V1-PROXY-05")
def test_the_hub_certificate_is_trusted_by_a_device_that_trusts_the_installs_authority(installed):
    import ssl

    installer, _ = installed
    ca_pem = installer.ca_certificate()
    trusting = ssl.create_default_context(cadata=ca_pem)
    response = httpx.get(f"{_hub_https(installer)}/healthz", verify=trusting, timeout=10)
    assert response.status_code == 200
    # And not by one that does not.
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"{_hub_https(installer)}/healthz", verify=True, timeout=10)


@pytest.mark.req("V1-PROXY-06")
def test_a_150_mb_upload_reaches_the_hub_through_the_proxy(installed):
    import io

    installer, _ = installed
    body = io.BytesIO(b"\0" * (150 * 1024 * 1024))
    response = httpx.post(
        f"{_hub_https(installer)}/api/models/999999999/files",
        headers={"Authorization": f"Bearer {_key(installer)}"},
        files={"files": ("big.stl", body, "application/octet-stream")},
        verify=False,
        timeout=300,
    )
    # The hub read the whole upload and answered for itself: the model does not exist. A proxy limit would
    # have stopped it with 413 before the hub saw it.
    assert response.status_code != 413
    assert response.headers["content-type"].startswith("application/json"), response.text[:200]
    assert response.status_code == 404


# Signing in, through the Authelia and LLDAP the installer runs (V1-AUTH-04), for real (V1-AUTH-02).


@pytest.mark.req("V1-AUTH-02", "V1-AUTH-04")
def test_a_person_signs_in_through_authelia_and_the_hub_knows_their_role(installed):
    import ssl

    from manager import authelia
    from manager.apply.runner import directory_client
    from tests.support.signin import create_person, sign_in

    installer, driver = installed
    secrets = installer.store.load_secrets()
    directory = directory_client(secrets)
    try:
        create_person(directory, "tester", "Tester-password-1!", (authelia.ADMIN_GROUP, authelia.USER_GROUP))
    finally:
        directory.close()
    trusting = ssl.create_default_context(cadata=installer.ca_certificate())
    session = sign_in(_hub_https(installer), "tester", "Tester-password-1!", trusting)
    me = session.get(f"{_hub_https(installer)}/api/me").json()
    assert me["user"]["username"] == "tester" and me["user"]["kind"] == "user"
    assert me["user"]["platform_admin"] is True
    assert me["team"]["id"] == 1 and me["team"]["role"] == "owner"
    view = installer.verify_step("auth.signin", {})
    result = next(s for s in view["steps"] if s["id"] == "auth.signin")["result"]
    assert result["status"] == "passed", result

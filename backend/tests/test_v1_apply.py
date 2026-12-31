"""Apply against the fake driver, a fake hub and a fake PostgreSQL: the order of work, the hub's setup,
the connections, and resuming after an interruption (V1-MGR-05)."""

from dataclasses import replace
from itertools import groupby

import pytest

from manager import components as comp
from manager.apply.runner import PHASES
from manager.driver.base import COMPONENT_LABEL, ContainerSpec
from manager.interview import ComponentChoice, Stage
from tests.support.v1 import make_installer


def _ready(installer, spoolman="need"):
    installer.preflight(None)
    installer.answer_access(False, "hub.example.test", "Test workshop")
    installer.continue_preflight()
    installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice=spoolman),
        }
    )


def _phases(journal):
    return {p["id"]: p["status"] for p in journal["phases"]}


@pytest.mark.req("V1-MGR-05")
def test_apply_reports_progress_phase_by_phase(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    saved = []
    original = installer.store.save_apply
    installer.store.save_apply = lambda j: (saved.append(_phases(j).copy()), original(j))[1]
    view = installer.start_apply(background=False)
    assert view["stage"] == "summary"
    journal = view["apply"]
    assert journal["state"] == "done"
    assert [p["id"] for p in journal["phases"]] == [pid for pid, _ in PHASES]
    assert all(p["status"] == "done" and p["started"] and p["finished"] for p in journal["phases"])
    assert all(p["title"] for p in journal["phases"])
    # Progress was saved as it went: each phase seen running before it was done, in order. A phase that
    # reports its own progress (each image downloaded) is seen running more than once in a row.
    running = [next(k for k, v in s.items() if v == "running") for s in saved if "running" in s.values()]
    assert [k for k, _ in groupby(running)] == [pid for pid, _ in PHASES]


@pytest.mark.req("V1-MGR-05")
def test_the_stack_comes_up_in_order_database_spoolman_hub(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    installer.start_apply(background=False)
    # The services, in the order they started; one-shot helpers are gone by now.
    started = [name for op, name in driver.calls if op == "start" and name in driver.containers]
    components = [driver.containers[n].spec.label_dict()[COMPONENT_LABEL] for n in started]
    # Authelia's session store comes up just before Authelia, in the same component.
    order = ["database", "spoolman", "directory", "auth", "auth"]
    order += ["hub", "hub", "hub", "hub", "models", "proxy"]
    assert components == order
    assert hub.initialize_calls == 1
    assert hub.farm == "openprinthq"
    assert hub.connections == {"spoolman": {"url": "http://spoolman:8000"}}


@pytest.mark.req("V1-MGR-05")
def test_an_interrupted_apply_resumes_without_repeating_finished_work(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    hub.fail_status_once = True  # the hub vanishes just as setup starts, as on a manager restart
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "failed"
    assert view["apply"]["error"]["code"] == "HUB_UNREACHABLE"
    phases = _phases(view["apply"])
    assert phases["hub"] == "done" and phases["hub_setup"] == "failed"
    assert view["stage"] == "apply"
    work_before = len(driver.mutating_calls())

    # A new manager on the same data folder picks it up.
    again, _, _, _ = make_installer(tmp_path, driver=driver, hub=hub, pg=pg)
    view = again.start_apply(background=False)
    assert view["apply"]["state"] == "done"
    # Only the work not done before ran: the model library and the proxy, which come after the hub's setup.
    # Nothing that was finished (database, Spoolman, hub) was created, started or pulled again.
    later = driver.mutating_calls()[work_before:]
    assert later and all("-proxy-" in name or "-models-" in name for _, name in later)
    assert hub.initialize_calls == 1


@pytest.mark.req("V1-MGR-05")
def test_the_hubs_one_time_setup_is_never_attempted_twice(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    hub.reachable = set()  # the connection test fails after setup has happened
    view = installer.start_apply(background=False)
    assert view["apply"]["error"]["code"] == "SERVICE_NOT_READY"
    assert _phases(view["apply"])["hub_setup"] == "done"
    hub.reachable = {"http://spoolman:8000"}
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done"
    assert hub.initialize_calls == 1


@pytest.mark.req("V1-MGR-05")
def test_a_manager_restarted_mid_apply_resumes_on_startup(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    installer.start_apply(background=False)
    journal = installer.store.load_apply()
    # Make it look as if the manager died while the hub phase was running.
    for phase in journal["phases"][5:]:
        phase["status"] = "pending"
    journal["phases"][5]["status"] = "running"
    journal["state"] = "running"
    installer.store.save_apply(journal)
    state = installer.load()
    state.stage = Stage.APPLY
    installer.save(state)

    again, _, _, _ = make_installer(tmp_path, driver=driver, hub=hub, pg=pg)
    assert again.resume_if_interrupted() is True
    again.wait(10)
    assert again.store.load_apply()["state"] == "done"
    assert again.view()["stage"] == "summary"


@pytest.mark.req("V1-MGR-05")
def test_a_changed_plan_starts_a_fresh_journal(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    hub.fail_status_once = True
    installer.start_apply(background=False)
    digest = installer.store.load_apply()["plan_digest"]
    installer.go_back(Stage.ACCESS)
    installer.answer_access(False, "hub2.example.test", "Test workshop")
    installer.continue_preflight()
    installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="need"),
        }
    )
    view = installer.start_apply(background=False)
    assert view["apply"]["plan_digest"] != digest
    assert view["apply"]["state"] == "done"
    assert view["plan"]["hostnames"] == {"hub": "hub2.example.test"}


@pytest.mark.req("V1-FARM-02")
def test_the_farm_is_set_in_the_hub_through_its_setup_api(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    installer.start_apply(background=False)
    assert (hub.farm, hub.initialize_calls) == ("openprinthq", 1)
    assert installer.store.load_secrets().get(comp.HUB_API_KEY) == hub.key


@pytest.mark.req("V1-FARM-03")
def test_a_hub_already_running_the_other_farm_is_refused(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    hub.complete, hub.farm = True, "legacy_farm"
    view = installer.start_apply(background=False)
    assert view["apply"]["error"]["code"] == "FARM_LOCKED"
    assert hub.initialize_calls == 0


@pytest.mark.req("V1-DB-01")
def test_the_managed_database_is_pinned_owns_its_volume_and_publishes_nothing(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    installer.start_apply(background=False)
    db = [c for c in driver.containers.values() if c.spec.label_dict()[COMPONENT_LABEL] == "database"]
    assert len(db) == 1
    spec = db[0].spec
    assert spec.image == comp.POSTGRES_IMAGE and "@sha256:" in spec.image
    assert spec.ports == ()
    assert [m.target for m in spec.mounts] == ["/var/lib/postgresql/data"]
    assert spec.mounts[0].volume in driver.volumes
    # One Postgres for the stack (round 29): started with its superuser, the hub's role made in it.
    secrets = installer.store.load_secrets()
    admin = secrets.get(comp.DATABASE_ADMIN_PASSWORD)
    assert spec.env_dict()["POSTGRES_USER"] == "postgres" and spec.env_dict()["POSTGRES_PASSWORD"] == admin
    password = secrets.get(comp.DATABASE_PASSWORD)
    assert pg.roles["hub"][0] == password and len(password) >= 32 and len(admin) >= 32
    assert pg.databases["hub"] == "hub"
    # Only the proxy publishes anything, and only web traffic.
    published = {
        c.spec.label_dict()[COMPONENT_LABEL]: c.spec.ports for c in driver.containers.values() if c.spec.ports
    }
    assert published == {"proxy": ((80, 80), (443, 443))}


@pytest.mark.req("V1-SPOOL-01")
def test_the_managed_spoolman_is_pinned_with_its_own_volume(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    installer.start_apply(background=False)
    spool = [c.spec for c in driver.containers.values() if c.spec.label_dict()[COMPONENT_LABEL] == "spoolman"]
    assert len(spool) == 1
    assert spool[0].image == comp.SPOOLMAN_IMAGE and "@sha256:" in spool[0].image
    assert [m.target for m in spool[0].mounts] == ["/home/app/.local/share/spoolman"]
    assert spool[0].mounts[0].volume.endswith("-spoolman-data")


@pytest.mark.req("V1-SPOOL-04")
def test_spoolman_is_registered_in_the_hub_and_its_test_must_pass(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    hub.reachable = set()
    view = installer.start_apply(background=False)
    assert view["apply"]["error"]["code"] == "SERVICE_NOT_READY"
    assert "HUB_CONNECTION_TEST_FAILED" in view["apply"]["error"]["detail"]
    assert hub.connections["spoolman"] == {"url": "http://spoolman:8000"}


@pytest.mark.req("V1-HUB-05")
def test_apply_waits_for_the_hub_to_report_ready(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    hub.ready_after = 2
    _ready(installer)
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done"
    assert hub.health_calls == 3


@pytest.mark.req("V1-HUB-01")
def test_the_hub_web_and_worker_run_one_image_pinned_by_digest(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    installer.start_apply(background=False)
    specs = [c.spec for c in driver.containers.values() if c.spec.label_dict()[COMPONENT_LABEL] == "hub"]
    assert sorted(s.aliases[0] for s in specs) == ["hub", "hub-slicer", "hub-worker", "openscad"]
    assert {s.image for s in specs if s.aliases[0] in ("hub", "hub-worker")} == {comp.HUB_IMAGE}
    assert comp.HUB_IMAGE.startswith("ghcr.io/") and "@sha256:" in comp.HUB_IMAGE
    worker = next(s for s in specs if s.aliases[0] == "hub-worker")
    assert worker.command == ("python", "-m", "app.worker")


@pytest.mark.req("V1-HUB-06")
def test_the_farm_reports_to_the_hub_inside_the_stack(tmp_path):
    """Its own certificate is unknown to the farm on a hub used only at home, so no alert would arrive."""
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    installer.start_apply(background=False)
    specs = {c.spec.aliases[0]: dict(c.spec.env) for c in driver.containers.values()}
    assert specs["hub"]["HUB_INTERNAL_URL"] == specs["hub-worker"]["HUB_INTERNAL_URL"] == "http://hub:8080"


@pytest.mark.req("V1-SLICE-01")
def test_every_new_hub_can_slice(tmp_path):
    """The hub's Slicing page, a model's Slice button and quotes ask this service, which only the hub may."""
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    installer.start_apply(background=False)
    specs = {c.spec.aliases[0]: c.spec for c in driver.containers.values()}
    slicer = specs["hub-slicer"]
    token = installer.store.load_secrets().get(comp.HUB_SLICER_TOKEN)
    assert slicer.image == comp.OPHQ_SLICER_IMAGE and "hub.main:app" in slicer.command
    assert dict(slicer.env) == {"PORT": "8090", "SLICER_TOKEN": token}
    assert slicer.cap_drop == ("ALL",) and not (slicer.mounts or slicer.ports)
    for name in ("hub", "hub-worker"):
        env = dict(specs[name].env)
        assert env["HUB_SLICER_URL"] == "http://hub-slicer:8090" and env["HUB_SLICER_TOKEN"] == token


@pytest.mark.req("V2-SCAD-01")
def test_openscad_runs_beside_the_hub_with_nothing_of_the_stacks(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    installer.start_apply(background=False)
    spec = next(c.spec for c in driver.containers.values() if c.spec.aliases[0] == "openscad")
    assert spec.image == comp.OPENSCAD_IMAGE and "@sha256:" in spec.image
    assert spec.cap_drop == ("ALL",) and not (spec.mounts or spec.ports or spec.env)


@pytest.mark.req("V1-HUB-01")
def test_the_worker_runs_without_the_hub_images_web_health_check(tmp_path):
    # The hub image's check asks the web server on 8080, which the worker does not run, so with it the
    # worker is reported unhealthy forever. Found in the hand install on the lab VM.
    installer, driver, hub, pg = make_installer(tmp_path)
    _ready(installer)
    installer.start_apply(background=False)
    specs = {c.spec.aliases[0]: c.spec for c in driver.containers.values()}
    assert specs["hub-worker"].no_healthcheck is True
    assert [name for name, s in specs.items() if s.no_healthcheck] == ["hub-worker"]


@pytest.mark.req("V1-MGR-02")
def test_a_replaced_manager_container_joins_the_stack_network_again(tmp_path):
    # Found in the hand install on the lab VM: after the manager container was replaced with a new image,
    # the documented upgrade, it was no longer on the stack network, so the summary's calls to Authentik
    # and the hub failed until the next apply.
    installer, driver, hub, pg = make_installer(tmp_path)
    installer.settings = replace(installer.settings, self_container="artisanhub-manager")
    manager = ContainerSpec(name="artisanhub-manager", image=comp.HUB_IMAGE)
    driver.create_container(manager)
    assert installer.rejoin_stack_network() is False  # nothing installed yet: nothing to join
    _ready(installer)
    installer.start_apply(background=False)
    network = next(iter(driver.containers["artisanhub-manager"].networks))
    # The upgrade: the container is removed and the documented command starts a new one.
    driver.remove("artisanhub-manager")
    driver.create_container(manager)
    assert driver.containers["artisanhub-manager"].networks == {}
    assert installer.rejoin_stack_network() is True
    assert network in driver.containers["artisanhub-manager"].networks
    assert installer.rejoin_stack_network() is False  # already on it: nothing to do


def test_a_container_that_keeps_its_images_health_check_keeps_its_spec_hash():
    # Existing installs must not see every container replaced by this change, only the worker.
    plain = ContainerSpec(name="x", image="y")
    assert plain.spec_hash() == replace(plain, no_healthcheck=False).spec_hash()
    assert plain.spec_hash() != replace(plain, no_healthcheck=True).spec_hash()


@pytest.mark.req("V1-UI-06")
def test_trying_again_reads_as_under_way_from_the_first_answer(tmp_path, monkeypatch):
    """The page follows only an apply under way: "failed" in this answer would leave it standing still."""
    installer, _, hub, _ = make_installer(tmp_path)
    _ready(installer)
    hub.fail_status_once = True
    assert installer.start_apply(background=False)["apply"]["state"] == "failed"
    monkeypatch.setattr(installer, "_run", lambda plan: None)
    view = installer.start_apply()
    assert view["apply"]["state"] == "running" and "error" not in view["apply"]
    assert "failed" not in {p["status"] for p in view["apply"]["phases"]}
    assert not any("error" in p for p in view["apply"]["phases"])

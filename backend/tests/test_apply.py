from pathlib import Path

import pytest

from manager.apply import apply_plan, desired_stack, engine, teardown
from manager.driver import INSTALL_LABEL, MANAGED_LABEL
from manager.driver.fake import FakeDriver
from manager.errors import InstallerError
from manager.plan import Component, Mode
from tests.support.demo import DEMO_CATALOGUE, KV_IMAGE, WEB_IMAGE, fake_world, stack_serves
from tests.support.samples import sample_plan

MANAGER = Path(__file__).resolve().parents[1] / "manager"


def _snapshot(driver: FakeDriver):
    return (
        sorted((n, c.running, c.spec.spec_hash()) for n, c in driver.containers.items()),
        sorted(driver.volumes),
        sorted(driver.networks),
    )


@pytest.mark.req("V0-PLAN-08")
def test_applying_the_same_plan_twice_changes_nothing_the_second_time(fake):
    plan = sample_plan()
    first = apply_plan(plan, fake, DEMO_CATALOGUE)
    assert first.changed
    before = list(fake.mutating_calls())
    second = apply_plan(plan, fake, DEMO_CATALOGUE)
    assert second.changes == []
    assert fake.mutating_calls() == before
    assert stack_serves(fake, plan) == "hub.example.test"


@pytest.mark.req("V0-PLAN-09")
@pytest.mark.parametrize(
    ("op", "target"),
    [
        ("create_network", "ahi-sample-1-net"),
        ("create_volume", "ahi-sample-1-demo-data"),
        ("pull", WEB_IMAGE),
        ("create_container", "ahi-sample-1-demo-web"),
        ("pull", KV_IMAGE),
        ("start", "ahi-sample-1-demo-kv"),
    ],
)
def test_an_interrupted_apply_completes_on_the_next_run(op, target):
    plan = sample_plan()
    reference = FakeDriver(behaviour=fake_world)
    apply_plan(plan, reference, DEMO_CATALOGUE)

    driver = FakeDriver(behaviour=fake_world)
    driver.fail_on(op, target)
    with pytest.raises(InstallerError):
        apply_plan(plan, driver, DEMO_CATALOGUE)
    finished = {name for name, c in driver.containers.items() if c.running}
    created = set(driver.containers)
    mark = len(driver.calls)
    apply_plan(plan, driver, DEMO_CATALOGUE)

    assert _snapshot(driver) == _snapshot(reference)
    second_run = driver.calls[mark:]
    recreated = {name for call, name in second_run if call == "create_container"} & created
    restarted = {name for call, name in second_run if call == "start"} & finished
    assert not recreated and not restarted, (recreated, restarted)
    assert apply_plan(plan, driver, DEMO_CATALOGUE).changes == []


@pytest.mark.req("V0-PLAN-08")
def test_a_changed_spec_replaces_only_that_container(fake):
    plan = sample_plan()
    apply_plan(plan, fake, DEMO_CATALOGUE)
    moved = plan.model_copy(update={"hostnames": {**plan.hostnames, "hub": "new.example.test"}})
    result = apply_plan(moved, fake, DEMO_CATALOGUE)
    assert result.changes == [
        "replace container ahi-sample-1-demo-web",
        "create container ahi-sample-1-demo-web",
        "start container ahi-sample-1-demo-web",
    ]
    assert stack_serves(fake, moved) == "new.example.test"


@pytest.mark.req("V0-PLAN-03")
def test_skipping_a_component_removes_its_containers_but_keeps_its_data(fake):
    plan = sample_plan()
    apply_plan(plan, fake, DEMO_CATALOGUE)
    skipped = plan.model_copy(update={"components": {**plan.components, "demo": Component(mode=Mode.SKIP)}})
    apply_plan(skipped, fake, DEMO_CATALOGUE)
    assert fake.containers == {}
    assert fake.networks == {}
    assert "ahi-sample-1-demo-data" in fake.volumes


@pytest.mark.req("V0-CON-03")
def test_every_container_gets_a_docker_restart_policy(fake):
    apply_plan(sample_plan(), fake, DEMO_CATALOGUE)
    assert fake.containers
    assert {c.spec.restart for c in fake.containers.values()} == {"unless-stopped"}
    assert {s.restart for s in desired_stack(sample_plan(), DEMO_CATALOGUE).containers} == {"unless-stopped"}


@pytest.mark.req("V0-CON-03")
def test_the_manager_never_writes_systemd_units():
    for path in MANAGER.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "/etc/systemd" not in text, path
        # Only the owner's own system updates and restart talk to the machine's systemd (V2-MACH-02).
        assert "systemctl" not in text or path.name == "machine.py", path


@pytest.mark.req("V0-DRV-05")
def test_everything_the_engine_creates_is_labelled_for_its_install(fake):
    apply_plan(sample_plan(), fake, DEMO_CATALOGUE)
    labelled = [c.spec.label_dict() for c in fake.containers.values()]
    labelled += list(fake.volumes.values()) + list(fake.networks.values())
    assert labelled
    for labels in labelled:
        assert labels[MANAGED_LABEL] == "true"
        assert labels[INSTALL_LABEL] == "sample-1"


@pytest.mark.req("V0-DRV-05")
def test_teardown_keeps_data_unless_asked(fake):
    apply_plan(sample_plan(), fake, DEMO_CATALOGUE)
    teardown("sample-1", fake)
    assert fake.containers == {} and fake.networks == {}
    assert "ahi-sample-1-demo-data" in fake.volumes
    teardown("sample-1", fake, remove_data=True)
    assert fake.volumes == {}


def test_an_unknown_managed_component_is_refused(fake):
    plan = sample_plan()
    plan = plan.model_copy(
        update={"components": {**plan.components, "mystery": Component(mode=Mode.MANAGED)}}
    )
    with pytest.raises(InstallerError) as excinfo:
        apply_plan(plan, fake, DEMO_CATALOGUE)
    assert excinfo.value.code == "APPLY_UNKNOWN_COMPONENT"


def test_a_container_docker_was_still_making_when_the_manager_restarted_is_made_again(monkeypatch):
    """Its name is taken at first, and it is in no list yet; then it is there, perhaps not whole."""
    plan, name = sample_plan(), "ahi-sample-1-demo-web"
    driver = FakeDriver(behaviour=fake_world)
    half, waits = [], []
    create, listed = driver.create_container, driver.list_containers

    def busy(spec):
        if spec.name == name and not half:
            create(spec)  # Docker finishes what the manager before the restart asked for
            half.append(driver.containers[name].id)
            raise InstallerError("DRIVER_NAME_IN_USE", f"container {name}")
        return create(spec)

    monkeypatch.setattr(driver, "create_container", busy)
    monkeypatch.setattr(
        driver, "list_containers", lambda s=None: [c for c in listed(s) if len(waits) > 1 or c.name != name]
    )
    monkeypatch.setattr(engine.time, "sleep", waits.append)
    apply_plan(plan, driver, DEMO_CATALOGUE)
    assert waits == [1, 1]
    assert driver.containers[name].id != half[0], "made whole"
    assert stack_serves(driver, plan) == "hub.example.test"


def test_a_name_something_else_holds_stays_an_error(monkeypatch):
    driver, waits = FakeDriver(behaviour=fake_world), []

    def taken(spec):
        raise InstallerError("DRIVER_NAME_IN_USE", f"container {spec.name}")

    monkeypatch.setattr(driver, "create_container", taken)
    monkeypatch.setattr(engine.time, "sleep", waits.append)
    with pytest.raises(InstallerError, match="DRIVER_NAME_IN_USE"):
        apply_plan(sample_plan(), driver, DEMO_CATALOGUE)
    assert sum(waits) == 30

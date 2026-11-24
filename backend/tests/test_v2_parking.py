"""Parking desktops nobody has open (V2-APPS-07, manager.parking): frozen after the owner's grace period,
woken when someone connects, never counted toward the machine's desktops while parked, woken before an apply
and when parking is turned off. Fakes only: the desktop answers its connections table as the test says."""

from types import SimpleNamespace

import pytest

from manager import desktops, parking
from manager.errors import InstallerError
from manager.preflight import PROBE_IMAGE
from tests.support.api import signed_in
from tests.test_v2_apps import BAMBU, _install

LISTEN = "  0: 00000000:0BB8 00000000:0000 0A 00000000:00000000 00:00000000 00000000  911 0 1 1\n"
VIEWER = "  1: 0200A8C0:0BB8 0300A8C0:D431 01 00000000:00000000 00:00000000 00000000  911 0 2 1\n"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _desktop(tmp_path):
    installer, driver, _ = _install(tmp_path)
    plan = installer.load().plan
    name = desktops.shared_container(plan, BAMBU)
    viewers = {"n": 0}

    def answer(command):
        if command == desktops.TCP_TABLES:
            return 0, "  sl  local_address rem_address   st\n" + LISTEN + VIEWER * viewers["n"]
        return 0, ""

    driver.exec_answers[name] = answer
    clock = Clock()
    # Moving a parked desktop to swap runs beside the parking loop; here it is kept until a test runs it.
    installer.reclaims = []
    installer.parking = parking.Parking(installer, clock=clock, spawn=installer.reclaims.append)
    return installer, driver, name, viewers, clock


def _park(installer, clock):
    park = installer.parking
    park.tick()
    clock.now += parking.DEFAULT_MINUTES * 60 + parking.AWAKE_POLL_SECONDS
    park.tick()
    return park


def _signals(driver, name):
    signals = (parking.FREEZE, parking.WAKE)
    return [cmd for (who, cmd, _, _user) in driver.execs if who == name and cmd in signals]


@pytest.mark.req("V2-APPS-07")
def test_a_desktop_nobody_has_open_is_parked_after_the_grace_period_and_woken_when_someone_opens_it(tmp_path):
    installer, driver, name, viewers, clock = _desktop(tmp_path)
    park = installer.parking
    assert park.minutes() == parking.DEFAULT_MINUTES == 5
    viewers["n"] = 1
    park.tick()
    assert not park.is_parked(name)
    # The person leaves: nothing happens until the grace period has passed with nobody on it.
    viewers["n"] = 0
    clock.now += 60
    park.tick()
    clock.now += 4 * 60 - 1
    park.tick()
    assert not park.is_parked(name) and _signals(driver, name) == []
    clock.now += parking.AWAKE_POLL_SECONDS
    park.tick()
    assert park.is_parked(name)
    assert _signals(driver, name) == [parking.FREEZE]
    assert parking.FREEZE == ("sh", "-c", "pkill -STOP -u abc; true")
    # Parked, it is looked at every poll; nobody there, it stays parked.
    clock.now += parking.PARKED_POLL_SECONDS
    park.tick()
    assert park.is_parked(name) and _signals(driver, name) == [parking.FREEZE]
    # Someone opens it: woken at the next poll, and not parked again while they are on it.
    viewers["n"] = 1
    clock.now += parking.PARKED_POLL_SECONDS
    park.tick()
    assert not park.is_parked(name)
    assert _signals(driver, name) == [parking.FREEZE, parking.WAKE]
    clock.now += 3600
    park.tick()
    assert not park.is_parked(name) and _signals(driver, name)[-1] == parking.WAKE


@pytest.mark.req("V2-APPS-07")
def test_the_owner_chooses_the_grace_period_or_never_and_never_wakes_every_parked_desktop(tmp_path):
    installer, driver, name, viewers, clock = _desktop(tmp_path)
    park = installer.parking
    with pytest.raises(InstallerError) as caught:
        park.set_minutes(7)
    assert caught.value.code == "INTERVIEW_ANSWER_INVALID"
    assert park.set_minutes(2)["minutes"] == 2
    park.tick()
    clock.now += 2 * 60 + parking.AWAKE_POLL_SECONDS
    park.tick()
    assert park.is_parked(name)
    view = park.set_minutes(0)
    assert view == {"minutes": 0, "choices": list(parking.CHOICES), "parked": []}
    assert _signals(driver, name)[-1] == parking.WAKE
    clock.now += 24 * 3600
    park.tick()
    assert not park.is_parked(name)
    # Kept in the manager's data: a new manager reads the same choice.
    assert parking.Parking(installer).minutes() == 0


@pytest.mark.req("V2-APPS-07")
def test_an_apply_wakes_every_parked_desktop_first(tmp_path):
    installer, driver, name, viewers, clock = _desktop(tmp_path)
    park = installer.parking
    park.tick()
    clock.now += 5 * 60 + parking.AWAKE_POLL_SECONDS
    park.tick()
    assert park.is_parked(name)
    installer.change_apps({"bambustudio": "shared", "orcaslicer": "shared"}, background=False)
    assert not park.is_parked(name) and _signals(driver, name)[-1] == parking.WAKE


@pytest.mark.req("V2-APPS-07")
def test_a_parked_desktop_does_not_count_toward_the_machines_desktops(tmp_path):
    installer, driver, name, viewers, clock = _desktop(tmp_path)
    plan = installer.load().plan
    desk = SimpleNamespace(name=name, running=True, labels={desktops.DESKTOP_LABEL: "riley"})
    driver.list_containers = lambda labels: [desk]
    d = installer.app_desktops["bambustudio"]
    assert d.running_count(plan, driver) == 1
    installer.parking.parked.add(name)
    assert d.running_count(plan, driver) == 0


@pytest.mark.req("V2-APPS-07")
def test_the_summary_shows_parking_and_the_owner_changes_it(tmp_path):
    from manager.main import create_app

    installer, driver, name, viewers, clock = _desktop(tmp_path)
    assert installer.view(installer.load())["parking"]["minutes"] == 5
    app = create_app(installer.settings, installer=installer)
    with signed_in(app) as client:
        put = client.put("/api/v1/install/parking", json={"minutes": 15})
        bad = client.put("/api/v1/install/parking", json={"minutes": 7})
        state = client.get("/api/v1/install/state").json()
    assert put.status_code == 200 and put.json()["parking"]["minutes"] == 15
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "INTERVIEW_ANSWER_INVALID"
    assert state["parking"]["minutes"] == 15


def _reclaim_behaviour(answer):
    """The fake engine runs the reclaim helper as the test says, and remembers its spec."""
    seen = []

    def behaviour(spec, driver):
        if "-reclaim-" in spec.name:
            seen.append(spec)
            return answer
        return None

    return seen, behaviour


@pytest.mark.req("V2-APPS-07")
def test_a_parked_desktops_memory_is_moved_to_swap_at_once_by_a_one_shot_helper(tmp_path):
    installer, driver, name, viewers, clock = _desktop(tmp_path)
    seen, driver.behaviour = _reclaim_behaviour((0, "moved to swap: 5000 bytes before, 60 after\n"))
    park = _park(installer, clock)
    assert park.is_parked(name)
    # Parking asked for one reclaim, beside the loop, not in it.
    assert len(installer.reclaims) == 1 and name in park.reclaiming
    installer.reclaims.pop()()
    assert name not in park.reclaiming
    (spec,) = seen
    desktop_id = driver.inspect(name).id
    assert desktop_id and spec.command == ("sh", "-c", parking.RECLAIM_SCRIPT, "reclaim", desktop_id)
    assert f"{parking.CGROUP_TARGET}/system.slice/docker-$1.scope" in parking.RECLAIM_SCRIPT
    assert f"{parking.CGROUP_TARGET}/docker/$1" in parking.RECLAIM_SCRIPT
    # Only the host's cgroup tree, no capabilities, never restarted, and gone afterwards.
    assert [(m.volume, m.target, m.bind, m.read_only) for m in spec.mounts] == [
        ("/sys/fs/cgroup", "/host-cgroup", True, False)
    ]
    assert spec.cap_drop == ("ALL",) and spec.restart == "no"
    assert spec.image == PROBE_IMAGE
    assert driver.inspect(spec.name) is None


@pytest.mark.req("V2-APPS-07")
def test_a_reclaim_the_host_cannot_do_leaves_the_desktop_parked_and_a_woken_one_is_not_reclaimed(tmp_path):
    installer, driver, name, viewers, clock = _desktop(tmp_path)
    seen, driver.behaviour = _reclaim_behaviour((3, "no memory.reclaim for this container\n"))
    park = _park(installer, clock)
    installer.reclaims.pop()()
    assert len(seen) == 1 and park.is_parked(name) and not park.reclaiming
    # Woken before its reclaim ran: nothing is moved.
    viewers["n"] = 1
    park._reclaim_later(driver, name)
    clock.now += parking.PARKED_POLL_SECONDS
    park.tick()
    assert not park.is_parked(name)
    installer.reclaims.pop()()
    assert len(seen) == 1


@pytest.mark.req("V2-APPS-07")
def test_one_reclaim_at_a_time_for_a_desktop(tmp_path):
    installer, driver, name, viewers, clock = _desktop(tmp_path)
    seen, driver.behaviour = _reclaim_behaviour((0, "moved\n"))
    park = _park(installer, clock)
    park._reclaim_later(driver, name)
    assert len(installer.reclaims) == 1

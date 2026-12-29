"""The machine's own updates and its restart, from the owner's page (V2-MACH-01 to V2-MACH-03). Fakes only."""

import subprocess

import pytest
from fastapi.testclient import TestClient

from manager import farm_printers, machine
from manager.driver import ContainerSpec
from manager.errors import InstallerError
from manager.main import create_app
from tests.support.api import signed_in
from tests.support.machine import FakeMachine
from tests.test_v2_manage import _installed


@pytest.fixture
def world(tmp_path, monkeypatch):
    installer, driver = _installed(tmp_path)
    printers = [{"name": "MK4S", "connected": True, "state": "IDLE"}]
    monkeypatch.setattr(farm_printers, "states", lambda http, secrets: printers)
    monkeypatch.setattr(farm_printers, "available", lambda plan: True)
    host = FakeMachine(driver)
    host.installer, host.printers = installer, printers
    return host


def _code(call):
    with pytest.raises(InstallerError) as exc:
        call()
    return exc.value.code


@pytest.mark.req("V2-MACH-01")
def test_the_page_says_what_runs_what_waits_and_whether_a_restart_is_due(world):
    view = world.installer.machine.status()
    assert view["os"] == "Ubuntu 24.04.5 LTS" and view["started_at"].startswith("2026-12-26")
    assert [(u["name"], u["security"]) for u in view["updates"]] == [
        ("libc6", True),
        ("linux-image-6.8.0-160-generic", True),
        ("curl", False),
    ]
    assert view["updates"][0]["from"] == "2.39-0ubuntu8.6" and view["updates"][0]["to"] == "2.39-0ubuntu8.7"
    assert view["updates"][1]["from"] is None
    assert view["can_update"] and view["can_restart"] and not view["restart_needed"]
    assert view["checked_at"] is None and "boot" not in view
    assert world.installer.machine.check()["checked_at"]


@pytest.mark.req("V2-MACH-01")
def test_the_helper_is_gone_afterwards_and_nothing_of_the_installation_has_its_rights(world):
    world.installer.machine.status()
    (spec,) = world.specs
    assert spec.host_root and spec.restart == "no" and not spec.ports and not spec.mounts
    assert spec.name not in world.driver.containers
    assert not any(c.spec.host_root for c in world.driver.containers.values())
    # The field alone changes no container's hash.
    assert (
        ContainerSpec(name="x", image="i").spec_hash()
        == ContainerSpec(name="x", image="i", host_root=False).spec_hash()
    )
    assert (
        ContainerSpec(name="x", image="i").spec_hash()
        != ContainerSpec(name="x", image="i", host_root=True).spec_hash()
    )


@pytest.mark.req("V2-MACH-01")
def test_a_machine_that_says_nothing_or_reaches_no_lists_is_an_error_in_plain_words(world):
    world.lists = "lists=failed\n"
    assert _code(world.installer.machine.check) == "MACHINE_LISTS_UNREACHABLE"
    world.code = 1
    assert _code(world.installer.machine.status) == "MACHINE_UNREADABLE"
    with pytest.raises(InstallerError):
        machine.parse("os=Ubuntu\nkernel=6.8")


@pytest.mark.req("V2-MACH-02")
def test_updates_install_once_and_the_page_follows_them(world):
    mine = world.installer.machine
    assert mine.update()["update"] == "running"
    assert world.scripts[-1] == machine.UPDATE_SCRIPT
    assert mine.status()["update"] == "running"
    done = mine.status()
    assert done["update"] == "done" and done["restart_needed"] and done["updates"] == []
    world.update, world.looks = "running", 5
    assert _code(mine.update) == "MACHINE_UPDATE_RUNNING"
    assert _code(mine.restart) == "MACHINE_UPDATE_RUNNING"
    world.update = "100"
    assert mine.status()["update"] == "failed"


@pytest.mark.req("V2-MACH-02", "V2-MACH-03")
def test_nothing_changes_while_a_printer_prints_or_the_installation_does(world, monkeypatch):
    mine = world.installer.machine
    world.printers[0]["state"] = "PAUSE"
    for call in (mine.update, mine.restart):
        with pytest.raises(InstallerError) as exc:
            call()
        assert exc.value.code == "MACHINE_PRINTING" and exc.value.detail == "MK4S"
    assert world.scripts == []
    world.printers[0]["state"] = "IDLE"

    def busy():
        raise InstallerError("BACKUP_RUNNING")

    monkeypatch.setattr(world.installer, "guard_idle", busy)
    assert _code(mine.update) == "BACKUP_RUNNING" and _code(mine.restart) == "BACKUP_RUNNING"
    assert world.scripts == []


@pytest.mark.req("V2-MACH-02")
def test_an_appliance_keeps_its_own_updates(world):
    world.kind, world.waiting = "systemd=yes\nappliance=yes\n", ""
    view = world.installer.machine.status()
    assert view["appliance"] and view["can_restart"] and not view["can_update"]
    assert _code(world.installer.machine.update) == "MACHINE_NO_UPDATES"
    world.kind = ""
    assert _code(world.installer.machine.restart) == "MACHINE_NO_RESTART"
    assert not {machine.UPDATE_SCRIPT, machine.RESTART_SCRIPT} & set(world.scripts)


@pytest.mark.req("V2-MACH-03")
def test_a_restart_is_asked_for_once_and_over_when_the_machine_is_back(world):
    mine = world.installer.machine
    assert mine.restart()["restarting"] is True
    assert world.scripts[-1] == machine.RESTART_SCRIPT
    assert mine.status()["restarting"] is True
    world.boot = "boot-2"
    assert mine.status()["restarting"] is False
    # One that never happened is not said to be going on for ever.
    mine.restart()
    now = mine.wall()
    mine.wall = lambda: now + machine.RESTART_SECONDS + 1
    assert mine.status()["restarting"] is False


@pytest.mark.req("V2-MACH-01")
def test_the_scripts_are_whole_shell_scripts():
    for script in (
        machine.STATUS_SCRIPT,
        machine.CHECK_SCRIPT,
        machine.UPDATE_SCRIPT,
        machine.RESTART_SCRIPT,
        machine._UPGRADE,  # noqa: SLF001
    ):
        assert subprocess.run(["/bin/sh", "-n", "-c", script], capture_output=True).stderr == b""  # noqa: S603
    assert "'" not in machine._UPGRADE  # noqa: SLF001 - it stands between single quotes


@pytest.mark.req("V2-MACH-01")
def test_the_calls_need_the_owners_sign_in(world):
    app = create_app(world.installer.settings, world.installer)
    assert TestClient(app).get("/api/v1/install/machine").status_code == 401
    client = signed_in(app)
    assert client.get("/api/v1/install/machine").json()["os"] == "Ubuntu 24.04.5 LTS"
    assert client.post("/api/v1/install/machine/update").status_code == 202

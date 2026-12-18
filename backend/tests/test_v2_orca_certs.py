"""The farm engine's Bambu slicer certificate reaches every OrcaSlicer desktop (V2-ORCA-18). The copy's shell
script runs here with sh on temporary folders; the rest on the fake driver."""

import os
import stat
import subprocess

import pytest

from manager import desktops, orca_certs
from manager.driver.base import install_labels
from manager.driver.fake import FakeDriver
from tests.test_v2_orca_people import _install as _install_people
from tests.test_v2_orcaslicer import _install as _install_shared

pytestmark = pytest.mark.req("V2-ORCA-18")

UID = str(os.getuid())


def _run(source, target):
    script = orca_certs.script(str(source), str(target), owner=UID)
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout


def _engine(tmp_path, files=orca_certs.FILES):
    source = tmp_path / "engine" / "obn-camera"
    source.mkdir(parents=True)
    for f in files:
        (source / f).write_text(f"engine {f}\n")
    return source


def test_the_engines_files_are_copied_into_a_new_desktop_readable_by_its_user_alone(tmp_path):
    source = _engine(tmp_path)
    target = tmp_path / "config" / ".config" / "OrcaSlicer"
    (tmp_path / "config").mkdir()
    out = _run(source, target)
    for f in orca_certs.FILES:
        assert (target / f).read_text() == f"engine {f}\n"
        assert stat.S_IMODE((target / f).stat().st_mode) == 0o600
        assert f"copied {f}" in out
    assert target.is_dir() and (tmp_path / "config" / ".config").is_dir()


def test_a_file_the_desktop_has_is_never_replaced(tmp_path):
    source = _engine(tmp_path)
    target = tmp_path / "config" / ".config" / "OrcaSlicer"
    target.mkdir(parents=True)
    (target / "slicer_cert.pem").write_text("their own\n")
    out = _run(source, target)
    assert (target / "slicer_cert.pem").read_text() == "their own\n"
    assert "copied slicer_cert.pem" not in out and "copied slicer_key.pem" in out


@pytest.mark.parametrize("files", [(), ("slicer_cert.pem",), ("slicer_key.pem", "slicer_crl.pem")])
def test_an_engine_without_both_certificate_and_key_copies_nothing(tmp_path, files):
    source = _engine(tmp_path, files)
    target = tmp_path / "config" / ".config" / "OrcaSlicer"
    assert _run(source, target).strip() == "none"
    assert not target.exists()


def test_an_engine_without_its_folder_copies_nothing(tmp_path):
    target = tmp_path / "config" / ".config" / "OrcaSlicer"
    assert _run(tmp_path / "missing", target).strip() == "none"


def _plan(installer):
    return installer.load().plan


def test_no_engine_volume_runs_no_helper():
    from tests.support.samples import sample_plan

    plan = sample_plan()
    driver = FakeDriver()
    assert orca_certs.copy(plan, driver, "some-config") is False
    assert not [c for c in driver.calls if c[0] == "create_container"]


def test_the_helper_reads_the_engine_read_only_and_writes_the_desktops_settings():
    from tests.support.samples import sample_plan

    plan = sample_plan()
    seen = []

    def behaviour(spec, driver):
        seen.append(spec)
        return 0, "copied slicer_cert.pem\n"

    driver = FakeDriver(behaviour=behaviour)
    driver.images.add(orca_certs_probe())
    driver.create_volume(orca_certs.engine_volume(plan), install_labels(plan.install_id))
    assert orca_certs.copy(plan, driver, "the-config") is True
    (spec,) = seen
    mounts = {m.target: m for m in spec.mounts}
    assert mounts["/engine"].volume == orca_certs.engine_volume(plan) and mounts["/engine"].read_only
    assert mounts["/config"].volume == "the-config" and not mounts["/config"].read_only
    assert spec.command == ("sh", "-c", orca_certs.script())
    assert spec.name not in driver.containers, "the helper is removed"


def test_a_failed_copy_is_logged_and_does_not_stop_the_desktop():
    from tests.support.samples import sample_plan

    plan = sample_plan()
    driver = FakeDriver(behaviour=lambda spec, d: (1, "install: no space"))
    driver.images.add(orca_certs_probe())
    driver.create_volume(orca_certs.engine_volume(plan), install_labels(plan.install_id))
    assert orca_certs.copy(plan, driver, "the-config") is False


def orca_certs_probe():
    from manager.preflight import PROBE_IMAGE

    return PROBE_IMAGE


def test_the_shared_desktops_settings_get_it_before_the_desktop_starts(tmp_path):
    installer, driver = _install_shared(tmp_path)
    plan = _plan(installer)
    helper = f"ahi-{plan.install_id}-orcaslicer-certs-seed"
    created = [c[1] for c in driver.calls if c[0] == "create_container"]
    assert helper in created
    shared = desktops.shared_container(plan)
    assert created.index(helper) < created.index(shared)


def test_a_persons_desktop_gets_it_in_their_own_settings_as_it_starts(tmp_path):
    installer, driver, _ = _install_people(tmp_path)
    plan = _plan(installer)
    installer.desktops.start("riley")
    created = [c[1] for c in driver.calls if c[0] == "create_container"]
    helper = f"ahi-{plan.install_id}-orcaslicer-certs-riley-seed"
    assert helper in created
    assert created.index(helper) < created.index(desktops.container_name(plan, "riley"))
    assert f"ahi-{plan.install_id}-orcaslicer-certs-seed" not in created, "no shared desktop to give it to"

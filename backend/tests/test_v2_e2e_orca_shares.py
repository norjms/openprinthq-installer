"""v2 end to end: shared folders as Docker mounts them (V2-ORCA-11).

On real Docker, with the manager's own code: a shared folder's volume gets its `files` folder owned by the
desktop's user, and a container running as that user, given the mounts `desktop_mounts` makes for a login, can
write to a folder it has write on, cannot write to one it has read on, and does not see a folder it has none
on. Docker's volume subpath (Engine 26 or newer, which a desktop for each person needs anyway) mounts the
`files` folder alone. Everything is labelled with this run's install ID and removed afterwards.
"""

import pytest

from manager import authelia, desktops
from manager import components as comp
from manager import desktop_mounts as dm
from manager.apply.engine import install_labels
from manager.backups import helper
from manager.driver.base import Mount

pytestmark = pytest.mark.e2e_docker


class _Plan:
    def __init__(self, install_id: str) -> None:
        self.install_id = install_id


@pytest.mark.req("V2-ORCA-11")
def test_a_login_writes_where_it_may_reads_where_it_may_and_sees_nothing_else(docker_driver, e2e_install_id):
    driver = docker_driver
    plan = _Plan(e2e_install_id)
    shares = [
        {"slug": "production", "name": "Production"},
        {"slug": "jigs", "name": "Jigs"},
        {"slug": "private", "name": "Private"},
    ]
    groups = frozenset({authelia.ORCASLICER_GROUP, "share-production-write", "share-jigs-read"})
    mounts = dm.share_mounts(groups, shares)
    assert {m.source for m in mounts} == {"share:production", "share:jigs"}
    labels = install_labels(e2e_install_id)
    made = []
    try:
        for m in mounts:
            volume = dm.volume_name(plan, m.source)
            driver.create_volume(volume, labels)
            made.append(volume)
            desktops.Desktops._own_folder(None, plan, driver, volume, dm.SHARE_FILES)  # noqa: SLF001
        # The jigs folder has a file already, put there by someone who may write to it.
        script = (
            "set -e; "
            f"echo made > '{dm.SHARED}/Production/plate.3mf'; "
            f"cat '{dm.SHARED}/Production/plate.3mf'; "
            f"if touch '{dm.SHARED}/Jigs/x' 2>/dev/null; "
            "then echo jigs-writable; else echo jigs-read-only; fi; "
            f"ls '{dm.SHARED}'; "
            f"stat -c '%u' '{dm.SHARED}/Production'"
        )
        with helper(
            driver,
            e2e_install_id,
            "share-check",
            command=("sh", "-c", script),
            mounts=tuple(
                Mount(
                    volume=dm.volume_name(plan, m.source),
                    target=m.target,
                    read_only=m.read_only,
                    subpath=m.subpath,
                )  # fmt: skip
                for m in mounts
            ),
            user=comp.ORCASLICER_UID,
        ) as name:
            driver.start(name)
            assert driver.wait(name, timeout=60) == 0, driver.logs(name)
            out = driver.logs(name).split()
        assert out[0] == "made"
        assert "jigs-read-only" in out
        assert "Jigs" in out and "Production" in out and "Private" not in out
        assert out[-1] == comp.ORCASLICER_UID, "the folder belongs to the desktop's user"
    finally:
        for volume in made:
            try:
                driver.remove_volume(volume)
            except Exception:  # noqa: BLE001
                pass

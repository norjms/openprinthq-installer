"""A standby server end to end against real Docker (V2-STBY-02, 03, 05 and 06).

A full stack is installed and backed up, and work goes on after the full backup. A second manager follows its
backup folder, is refused while the hub answers, and takes over once the first installation is gone. The same
person then signs in and finds what came before and after the full backup. Last the first manager comes back:
it reads the note, stops the hub, and starts it again on a person's word, which stops the second one's.

Both managers use one Docker here, so after the take over they see the same containers: "stopped" and
"started" are what each manager did to them. Two machines with a Docker each are tried by hand
(docs/standby-server.md).
"""

import io
import os
import time
import uuid

import httpx
import pytest

from manager import authelia
from manager import components as comp
from manager.apply.engine import teardown
from manager.apply.runner import directory_client
from manager.backups import FOLDER_TARGET, helper
from manager.driver.base import INSTALL_LABEL, Mount
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from tests.support.signin import create_person, sign_in
from tests.test_v1_e2e_backup import (
    ME,
    PARENT,
    PASS,
    PERSON,
    PERSON_PW,
    _fail_with_logs,
    _manager,
    _png,
    _step,
    _trusting,
)

pytestmark = pytest.mark.e2e_docker


def _hub(driver, install_id):
    return next(c for c in driver.list_containers({INSTALL_LABEL: install_id}) if c.name.endswith("-hub-hub"))


def _spoolman(method, path, **body):
    """Spoolman through its API; the full backup and the restore start it again a moment before this."""
    url = f"http://{comp.SPOOLMAN_HOST}:{comp.SPOOLMAN_PORT}/api/v1{path}"
    for _ in range(60):
        try:
            return httpx.request(method, url, timeout=30, **body).raise_for_status().json()
        except httpx.TransportError:
            time.sleep(1)
    pytest.fail("Spoolman did not answer within a minute")


@pytest.mark.req("V2-STBY-02", "V2-STBY-03", "V2-STBY-05", "V2-STBY-06")
def test_a_standby_takes_the_hub_over_and_the_old_server_stays_stopped(docker_driver, tmp_path):
    run = os.environ.get("AHI_E2E_RUN", "local").lower()
    install_id = f"e2e-{run}-{uuid.uuid4().hex[:6]}"
    folder = f"{PARENT}/{install_id}"
    hub = "hub.standby.example.test"
    main = _manager(tmp_path, docker_driver, "main")
    state = main.load()
    state.install_id = install_id
    main.save(state)
    try:
        main.preflight(None)
        main.answer_access(False, hub, "Test workshop")
        main.continue_preflight()
        main.answer_components(
            {name: ComponentChoice(choice="need") for name in ("database", "spoolman", "proxy")}
        )
        view = main.start_apply(background=False)
        if view["apply"]["state"] != "done":
            _fail_with_logs(view, docker_driver, install_id)
        secrets = main.store.load_secrets()
        directory = directory_client(secrets)
        try:
            create_person(directory, PERSON, PERSON_PW, (authelia.ADMIN_GROUP, authelia.USER_GROUP))
        finally:
            directory.close()
        api = httpx.Client(
            base_url=f"https://{hub}",
            headers={"Authorization": f"Bearer {secrets.get(comp.HUB_API_KEY)}"},
            verify=_trusting(main),
            timeout=30,
        )
        before = api.post("/api/models", json={"name": "Before The Full Backup"}).json()
        picture = _png()
        added = api.post(
            f"/api/models/{before['id']}/images",
            files={"files": ("benchy.png", io.BytesIO(picture), "image/png")},
        ).json()["added"]
        solid = b"solid spare\n" + os.urandom(100_000)
        stored = api.post(
            f"/api/models/{before['id']}/files",
            files={"files": ("spare.stl", io.BytesIO(solid), "model/stl")},
        ).json()["added"]
        values = {"folder": folder, "passphrase": PASS, "passphrase_again": PASS}
        assert _step(main.verify_step("backup.setup", values), "backup.setup")["status"] == "passed"
        main.start_backup("full", background=False)
        assert main.backup_view()["last"]["state"] == "done"

        # Work goes on, and the hourly copy carries it, Spoolman's too, while everything keeps running.
        api.post("/api/models", json={"name": "After The Full Backup"}).raise_for_status()
        vendor = _spoolman("POST", "/vendor", json={"name": "Later Vendor"})
        started = _hub(docker_driver, install_id).id
        assert started
        main.standby.watch(True)
        main.standby.tick()
        assert main.standby.view()["error"] is None
        assert _hub(docker_driver, install_id).id == started

        # The second machine follows, and does nothing while the hub answers.
        spare = _manager(tmp_path, docker_driver, "spare")
        spare.standby.follow(folder, PASS)
        spare.standby.tick(force=True)
        seen = spare.standby.view()
        assert seen["error"] is None and seen["ready"], seen
        assert seen["models"]["state"] == "done" and seen["models"]["files"] >= 1, seen["models"]
        assert seen["hub"] == hub and seen["main"]["answers"] is True
        with pytest.raises(InstallerError) as refused:
            spare.standby.take_over(True, background=False)
        assert refused.value.code == "STANDBY_MAIN_ANSWERS"
        main.standby.look()
        assert main.standby.view()["seen"]["ready"] is True

        # The first machine is lost, and its model files with it: the standby's own copy is its Docker's
        # volume, which both managers share here, so it is filled again as on a machine of its own.
        teardown(install_id, docker_driver, remove_data=True, detach=(ME,))
        spare.standby._save(models=None)  # noqa: SLF001
        spare.standby.tick(force=True)
        assert spare.standby.view()["models"]["state"] == "done"
        view = spare.standby.take_over(True, background=False)
        if view["apply"]["state"] != "done":
            _fail_with_logs(view, docker_driver, install_id)
        session = sign_in(f"https://{hub}", PERSON, PERSON_PW, _trusting(spare))
        assert session.get(f"https://{hub}/api/me").json()["team"]["role"] == "owner"
        models = session.get(f"https://{hub}/api/models").json()
        names = {m["name"] for m in (models["items"] if isinstance(models, dict) else models)}
        assert {"Before The Full Backup", "After The Full Backup"} <= names
        original = session.get(f"https://{hub}/media/{added[0]}/original")
        assert original.status_code == 200 and original.content == picture
        got = session.get(f"https://{hub}/api/files/{stored[0]}/download")
        assert got.status_code == 200 and got.content == solid
        assert _spoolman("GET", f"/vendor/{vendor['id']}")["name"] == "Later Vendor"

        # The first one comes back, reads the note and stops the hub; a person's word runs it there again.
        main.standby.on_start()
        assert main.standby.view()["role"] == "stopped"
        assert _hub(docker_driver, install_id).running is False
        with pytest.raises(InstallerError) as elsewhere:
            main.start_backup("databases", background=False)
        assert elsewhere.value.code == "STANDBY_ELSEWHERE"
        main.standby.run_here(True)
        assert _hub(docker_driver, install_id).running is True
        spare.standby.look()
        assert spare.standby.view()["role"] == "stopped"
    finally:
        teardown(install_id, docker_driver, remove_data=True, detach=(ME,))
        with helper(
            docker_driver,
            install_id,
            "cleanup",
            command=("sh", "-c", f"rm -rf {FOLDER_TARGET}/{install_id}"),
            mounts=(Mount(PARENT, FOLDER_TARGET, bind=True),),
        ) as cleaner:
            docker_driver.start(cleaner)
            docker_driver.wait(cleaner, timeout=60)
        assert docker_driver.list_containers({INSTALL_LABEL: install_id}) == []

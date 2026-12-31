"""The v1 flagship, end to end against real Docker (V1-BACK-05).

Install the full stack (managed PostgreSQL, Spoolman, Caddy, Authelia and LLDAP), give it data a person would
care about, back up the full tier, destroy everything, then restore onto a new hostname with a manager that
has never seen the installation, and check that the same person signs in at the new name and finds their
data. The new name is in another domain, so the install's certificate authority is remade too.

The backup folder is a folder on the Docker host, as a user's would be. It is made under one shared parent
for these runs and removed afterwards by a helper container, since Docker creates it as root.
"""

import io
import json
import os
import socket
import ssl
import struct
import uuid
import zlib
from datetime import UTC, datetime

import httpx
import pytest

from manager import components as comp
from manager import library
from manager.apply.engine import teardown
from manager.backups import FOLDER_TARGET, helper
from manager.config import Settings
from manager.driver.base import INSTALL_LABEL, Mount
from manager.installer import Installer
from manager.interview import ComponentChoice
from tests.support.signin import create_person, sign_in
from tests.support.v1 import with_login

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
PASS = "restore-me correct horse battery"
PARENT = "/tmp/openprinthq-e2e-backups"
PERSON, PERSON_PW = "maker", "Maker-password-1!"


def _png() -> bytes:
    """A small valid PNG, so the hub stores it as an image in its data volume."""
    width = height = 8
    rows = b"".join(b"\0" + bytes([200, 120, 40]) * width for _ in range(height))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def _manager(tmp_path, docker_driver, name) -> Installer:
    data = tmp_path / name
    data.mkdir()
    settings = Settings(bind="127.0.0.1", port=18367, data_dir=data, self_container=ME, resume_apply=False)
    installer = Installer(
        settings, driver_factory=lambda: docker_driver, apply_overrides={"wait_seconds": 300}
    )
    return with_login(installer)


def _fail_with_logs(view, driver, install_id):
    logs = {c.name: driver.logs(c.name, tail=40) for c in driver.list_containers({INSTALL_LABEL: install_id})}
    pytest.fail(f"apply failed: {json.dumps(view['apply'], indent=1)}\n{json.dumps(logs, indent=1)}")


def _trusting(installer) -> ssl.SSLContext:
    return ssl.create_default_context(cadata=installer.ca_certificate())


def _in_library(driver, install_id, script) -> str:
    """Runs a shell line on the hub's library volume, at /library."""
    mounts = (Mount(f"ahi-{install_id}-hub-library", "/library"),)
    with helper(driver, install_id, "test-library", command=("sh", "-c", script), mounts=mounts) as name:
        driver.start(name)
        assert driver.wait(name, timeout=60) == 0
        return driver.logs(name, tail=100)


def _step(view, step_id):
    return next(s for s in view["steps"] if s["id"] == step_id)["result"]


@pytest.mark.req(
    "V1-BACK-05",
    "V1-BACK-01",
    "V1-BACK-02",
    "V1-BACK-03",
    "V1-BACK-04",
    "V1-BACK-07",
    "V1-BACK-08",
    "V1-BACK-09",
)
def test_a_full_backup_restores_onto_a_new_hostname_and_the_person_finds_their_data(docker_driver, tmp_path):
    run = os.environ.get("AHI_E2E_RUN", "local").lower()
    install_id = f"e2e-{run}-{uuid.uuid4().hex[:6]}"
    folder = f"{PARENT}/{install_id}"
    old_hub, new_hub = "hub.oldshop.example.test", "hub.newshop.example.test"
    first = _manager(tmp_path, docker_driver, "first")
    state = first.load()
    state.install_id = install_id
    first.save(state)
    try:
        # Install the full stack.
        first.preflight(None)
        first.answer_access(False, old_hub, "Test workshop")
        first.continue_preflight()
        first.answer_components(
            {name: ComponentChoice(choice="need") for name in ("database", "spoolman", "proxy")}
        )
        view = first.start_apply(background=False)
        if view["apply"]["state"] != "done":
            _fail_with_logs(view, docker_driver, install_id)
        secrets = first.store.load_secrets()
        key = secrets.get(comp.HUB_API_KEY)

        # A person signs in, and the workshop gets data in each place a backup must cover.
        from manager import authelia
        from manager.apply.runner import directory_client

        directory = directory_client(secrets)
        try:
            create_person(directory, PERSON, PERSON_PW, (authelia.ADMIN_GROUP, authelia.USER_GROUP))
        finally:
            directory.close()
        session = sign_in(f"https://{old_hub}", PERSON, PERSON_PW, _trusting(first))
        assert session.get(f"https://{old_hub}/api/me").json()["team"]["role"] == "owner"
        api = httpx.Client(
            base_url=f"https://{old_hub}",
            headers={"Authorization": f"Bearer {key}"},
            verify=_trusting(first),
            timeout=30,
        )
        model = api.post("/api/models", json={"name": "Restore Benchy"}).json()
        picture = _png()
        added = api.post(
            f"/api/models/{model['id']}/images",
            files={"files": ("benchy.png", io.BytesIO(picture), "image/png")},
        ).json()["added"]
        assert len(added) == 1
        solid = b"solid benchy\n" + os.urandom(200_000) + b"\nendsolid benchy\n"
        stored = api.post(
            f"/api/models/{model['id']}/files",
            files={"files": ("benchy.stl", io.BytesIO(solid), "model/stl")},
        ).json()["added"]
        assert len(stored) == 1
        vendor = httpx.post(
            f"http://{comp.SPOOLMAN_HOST}:{comp.SPOOLMAN_PORT}/api/v1/vendor",
            json={"name": "Restore Vendor"},
            timeout=30,
        ).json()

        # Back up the full tier to a folder on the host.
        values = {"folder": folder, "passphrase": PASS, "passphrase_again": PASS}
        assert _step(first.verify_step("backup.setup", values), "backup.setup")["status"] == "passed"
        first.start_backup("full", background=False)
        last = first.backup_view()["last"]
        assert last["state"] == "done", last
        assert last["models"]["state"] == "done" and last["models"]["files"] >= 1, last
        name = last["name"]

        # Back to that backup on the same machine, with the model's file lost there and another one added
        # since: the first comes back from its copy, and nothing removes the second (V1-BACK-08, V1-BACK-09).
        api.post("/api/models", json={"name": "Made After The Backup"}).raise_for_status()
        _in_library(
            docker_driver, install_id, "find /library -type f -delete; echo later > /library/later.stl"
        )
        assert api.get(f"/api/files/{stored[0]}/download").status_code != 200
        check = first.restore_check(folder, name, PASS)
        assert check["model_files"] == "restored" and check["models"]["files"] == last["models"]["files"]
        assert f"volume ahi-{install_id}-hub-library" not in check["replaces"]
        view = first.restore(folder, name, PASS, confirm=True, background=False)
        if view["apply"]["state"] != "done":
            _fail_with_logs(view, docker_driver, install_id)
        again = api.get("/api/models").json()
        names = [m["name"] for m in (again["items"] if isinstance(again, dict) else again)]
        assert "Restore Benchy" in names and "Made After The Backup" not in names
        got = api.get(f"/api/files/{stored[0]}/download")
        assert got.status_code == 200 and got.content == solid
        assert _in_library(docker_driver, install_id, "cat /library/later.stl").strip() == "later"

        # Destroy everything.
        teardown(install_id, docker_driver, remove_data=True, detach=(ME,))
        assert docker_driver.list_volumes({INSTALL_LABEL: install_id}) == []

        # A manager that has never seen this installation restores it onto a new name.
        second = _manager(tmp_path, docker_driver, "second")
        listed = second.list_backups(folder)["backups"]
        assert [b["name"] for b in listed] == [name]
        check = second.restore_check(folder, name, PASS)
        assert check["install_id"] == install_id and check["replaces"] == []
        assert check["model_files"] == "restored"
        view = second.restore(folder, name, PASS, {"hub": new_hub}, background=False)
        if view["apply"]["state"] != "done":
            _fail_with_logs(view, docker_driver, install_id)
        assert view["plan"]["hostnames"] == {"hub": new_hub}
        assert view["rerun"] == ["auth.signin"]

        # The same person signs in at the new name, trusting the new authority, and finds their data.
        restored = second.store.load_secrets()
        assert restored.get(comp.HUB_API_KEY) == key
        assert second.ca_certificate() != first.ca_certificate()
        try:
            session = sign_in(f"https://{new_hub}", PERSON, PERSON_PW, _trusting(second))
        except AssertionError:
            hub_logs = docker_driver.logs(f"ahi-{install_id}-hub-hub", tail=60)
            pytest.fail(f"sign-in at the new name failed; the hub said:\n{hub_logs}")
        me = session.get(f"https://{new_hub}/api/me").json()
        assert me["user"]["username"] == PERSON and me["team"]["role"] == "owner"
        models = session.get(f"https://{new_hub}/api/models").json()
        listed_names = [m["name"] for m in (models["items"] if isinstance(models, dict) else models)]
        assert "Restore Benchy" in listed_names
        original = session.get(f"https://{new_hub}/media/{added[0]}/original")
        assert original.status_code == 200 and original.content == picture
        got = session.get(f"https://{new_hub}/api/files/{stored[0]}/download")
        assert got.status_code == 200 and got.content == solid
        got = httpx.get(
            f"http://{comp.SPOOLMAN_HOST}:{comp.SPOOLMAN_PORT}/api/v1/vendor/{vendor['id']}", timeout=30
        )
        assert got.json()["name"] == "Restore Vendor"
        # The sign-in check runs again for the new name, and passes.
        assert _step(second.verify_step("auth.signin", {}), "auth.signin")["status"] == "passed"
        assert second.load().rerun == []
        # And backups carry on, into the same folder with the same passphrase.
        second.start_backup("databases", background=False)
        assert second.backup_view()["last"]["state"] == "done"
        # The folder changes after install, moving the backups with it (V1-BACK-07).
        moved_to = f"{folder}-moved"
        view = second.change_backup_folder(moved_to, move=True)
        assert view["folder"] == moved_to and view["folder_changes"][-1]["moved"] is True
        assert second.list_backups(folder)["backups"] == []
        # Both are from today, so retention kept only the newer (decision 101).
        moved = second.list_backups(moved_to)["backups"]
        assert [b["name"] for b in moved] == [second.backup_view()["last"]["name"]]
        assert moved[0]["modified"].startswith(str(datetime.now(UTC).year))
        # The model files' copies moved too.
        assert library.copies(docker_driver, install_id, folder, restored) == []
        assert len(library.copies(docker_driver, install_id, moved_to, restored)) == 1
    finally:
        teardown(install_id, docker_driver, remove_data=True, detach=(ME,))
        with helper(
            docker_driver,
            install_id,
            "cleanup",
            command=("sh", "-c", f"rm -rf {FOLDER_TARGET}/{install_id} {FOLDER_TARGET}/{install_id}-moved"),
            mounts=(Mount(PARENT, FOLDER_TARGET, bind=True),),
        ) as cleaner:
            docker_driver.start(cleaner)
            docker_driver.wait(cleaner, timeout=60)
        assert docker_driver.list_containers({INSTALL_LABEL: install_id}) == []

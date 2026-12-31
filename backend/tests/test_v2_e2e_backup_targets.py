"""Backups to an S3-compatible bucket and to an SFTP server, for real (round 29, V1-BACK-03, V1-BACK-07).

The bucket and the server are throwaway ones: rclone itself serving S3 and SFTP from a scratch folder, in
containers on Docker's default network beside the helper containers the installer runs for each transfer.
Every transfer goes through the installer's own functions, so what is tested is what the installer does:
check a target by writing to it, write a backup, list it, fetch it back whole, prune it, and move backups
from a folder on this machine to a bucket. Everything carries this run's install label and is removed.
"""

import base64
import os
import time
from datetime import UTC, datetime

import pytest

from manager import backups, library, remote
from manager.apply.engine import teardown
from manager.driver.base import ContainerSpec, Mount, install_labels
from manager.errors import InstallerError
from manager.secrets import SecretStore

pytestmark = pytest.mark.e2e_docker

ACCESS, SECRET, SFTP_USER, SFTP_PASSWORD = "e2e-access", "e2e-secret-0123456789", "backup", "e2e-sftp-pw-1"


def _server(driver, install_id, kind, command):
    labels = install_labels(install_id)
    name = f"ahi-{install_id}-test-{kind}"
    if not driver.image_present(remote.RCLONE_IMAGE):
        driver.pull(remote.RCLONE_IMAGE)
    driver.create_container(
        ContainerSpec(
            name=name,
            image=remote.RCLONE_IMAGE,
            entrypoint=("sh",),
            command=("-c", command),
            labels=tuple(labels.items()),
            restart="no",
        )
    )
    driver.start(name)
    raw = driver._api.inspect_container(name)  # noqa: SLF001
    networks = raw["NetworkSettings"].get("Networks") or {}
    address = next((n["IPAddress"] for n in networks.values() if n.get("IPAddress")), "")
    assert address, f"{name} has no address on the default network"
    return name, address


@pytest.fixture
def servers(docker_driver, e2e_install_id):
    try:
        _, s3 = _server(
            docker_driver, e2e_install_id, "s3",
            # rclone serves S3 from folders, a bucket being one: the bucket is made as an owner makes theirs.
            "mkdir -p /data/openprinthq-e2e && "
            f"exec rclone serve s3 /data --addr :8080 --auth-key {ACCESS},{SECRET}",
        )  # fmt: skip
        _, sftp = _server(
            docker_driver, e2e_install_id, "sftp",
            f"exec rclone serve sftp /data --addr :2022 --user {SFTP_USER} --pass {SFTP_PASSWORD}",
        )  # fmt: skip
        time.sleep(3)
        yield s3, sftp
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True)


def _secrets(**given) -> SecretStore:
    store = SecretStore()
    for ref, value in given.items():
        store.put(ref, value)
    return store


def _local_backup(tmp_path, install_id) -> tuple[str, bytes, object]:
    name = backups.backup_filename(install_id, "databases", datetime.now(UTC))
    data = os.urandom(3 * 1024 * 1024)
    path = tmp_path / name
    path.write_bytes(data)
    return name, data, path


def _round_trip(driver, install_id, target, secrets, tmp_path):
    assert backups.check_folder(driver, install_id, target, secrets) == target
    name, data, path = _local_backup(tmp_path, install_id)
    assert backups.list_folder(driver, install_id, target, secrets) == []
    backups.write_to_folder(driver, install_id, target, path, name, secrets)
    listed = backups.list_folder(driver, install_id, target, secrets)
    assert [(b["name"], b["size"]) for b in listed] == [(name, len(data))]
    back = tmp_path / "fetched.ahbackup"
    backups.fetch(driver, install_id, target, name, back, secrets)
    assert back.read_bytes() == data
    with pytest.raises(InstallerError) as missing:
        backups.fetch(driver, install_id, target, name.replace("databases", "full"), tmp_path / "x", secrets)
    assert missing.value.code in ("BACKUP_NOT_FOUND", "BACKUP_FOLDER_UNREADABLE")
    backups.remove_from_folder(driver, install_id, target, [name], secrets)
    assert backups.list_folder(driver, install_id, target, secrets) == []


@pytest.mark.req("V1-BACK-03")
def test_backups_go_to_an_s3_compatible_bucket_and_come_back_whole(
    docker_driver, e2e_install_id, servers, tmp_path
):
    s3, _ = servers
    target = f"s3://openprinthq-e2e/{e2e_install_id}?endpoint=http://{s3}:8080&region=us-east-1"
    secrets = _secrets(**{remote.S3_ACCESS_KEY: ACCESS, remote.S3_SECRET_KEY: SECRET})
    _round_trip(docker_driver, e2e_install_id, target, secrets, tmp_path)
    wrong = _secrets(**{remote.S3_ACCESS_KEY: ACCESS, remote.S3_SECRET_KEY: "not-the-secret"})
    with pytest.raises(InstallerError) as refused:
        backups.check_folder(docker_driver, e2e_install_id, target, wrong)
    assert refused.value.code == "BACKUP_FOLDER_NOT_WRITABLE"
    assert "not-the-secret" not in refused.value.detail


@pytest.mark.req("V1-BACK-03")
def test_backups_go_to_an_sftp_server_and_come_back_whole(docker_driver, e2e_install_id, servers, tmp_path):
    _, sftp = servers
    target = f"sftp://{SFTP_USER}@{sftp}:2022/openprinthq/{e2e_install_id}"
    secrets = _secrets(**{remote.SFTP_PASSWORD: SFTP_PASSWORD})
    _round_trip(docker_driver, e2e_install_id, target, secrets, tmp_path)
    with pytest.raises(InstallerError) as refused:
        backups.check_folder(
            docker_driver, e2e_install_id, target, _secrets(**{remote.SFTP_PASSWORD: "wrong"})
        )
    assert refused.value.code == "BACKUP_FOLDER_NOT_WRITABLE"


@pytest.mark.req("V1-BACK-07")
def test_backups_move_from_a_folder_on_this_machine_to_an_sftp_server(
    docker_driver, e2e_install_id, servers, tmp_path
):
    _, sftp = servers
    folder = f"/tmp/ahi-{e2e_install_id}-backups"
    target = f"sftp://{SFTP_USER}@{sftp}:2022/moved/{e2e_install_id}"
    secrets = _secrets(**{remote.SFTP_PASSWORD: SFTP_PASSWORD})
    backups.check_folder(docker_driver, e2e_install_id, folder)
    name, data, path = _local_backup(tmp_path, e2e_install_id)
    backups.write_to_folder(docker_driver, e2e_install_id, folder, path, name)
    try:
        backups.move_folder(docker_driver, e2e_install_id, folder, target, secrets)
        assert [b["name"] for b in backups.list_folder(docker_driver, e2e_install_id, target, secrets)] == [
            name
        ]
        assert backups.list_folder(docker_driver, e2e_install_id, folder) == []
    finally:
        backups.remove_from_folder(docker_driver, e2e_install_id, folder, [name])


def _on_library(driver, install_id, script) -> str:
    mounts = (Mount(backups.library_volume(install_id), "/library"),)
    with backups.helper(
        driver, install_id, "test-library", command=("sh", "-c", script), mounts=mounts
    ) as name:
        driver.start(name)
        assert driver.wait(name, timeout=60) == 0
        return driver.logs(name, tail=100).strip()


@pytest.mark.req("V1-BACK-09")
@pytest.mark.parametrize("kind", ["s3", "sftp"])
def test_the_model_files_go_to_a_bucket_or_a_server_and_come_back(
    docker_driver, e2e_install_id, servers, kind
):
    """The whole life of the copies at a place that is not a folder here: the first one, one that sends only
    what is new, both listed, a restore into an empty library, and the older one removed."""
    s3, sftp = servers
    key = {backups.BACKUP_KEY: base64.b64encode(b"k" * 32).decode()}
    if kind == "s3":
        target = f"s3://openprinthq-e2e/{e2e_install_id}?endpoint=http://{s3}:8080&region=us-east-1"
        secrets = _secrets(**{remote.S3_ACCESS_KEY: ACCESS, remote.S3_SECRET_KEY: SECRET, **key})
    else:
        target = f"sftp://{SFTP_USER}@{sftp}:2022/openprinthq/{e2e_install_id}"
        secrets = _secrets(**{remote.SFTP_PASSWORD: SFTP_PASSWORD, **key})
    driver, install_id = docker_driver, e2e_install_id
    driver.create_volume(backups.library_volume(install_id), install_labels(install_id))
    _on_library(driver, install_id, "mkdir -p /library/a; head -c 3000000 /dev/urandom > /library/a/one.stl")
    sums = "cd /library && find . -type f | sort | xargs sha256sum"
    assert library.copies(driver, install_id, target, secrets) == []
    # Not allowed to be the first one: nothing is made there.
    with pytest.raises(InstallerError) as gone:
        library.copy(driver, install_id, target, secrets, first=False)
    assert gone.value.code == "BACKUP_MODELS_GONE"
    one = library.copy(driver, install_id, target, secrets)
    assert one["files"] == 1 and one["added"] > 2_900_000
    _on_library(driver, install_id, "head -c 100000 /dev/urandom > /library/two.3mf")
    two = library.copy(driver, install_id, target, secrets, first=False)
    assert two["files"] == 2 and two["changed"] == 1 and two["added"] < 1_000_000
    before = _on_library(driver, install_id, sums)
    found = library.copies(driver, install_id, target, secrets)
    assert [c.files for c in found] == [1, 2]
    _on_library(driver, install_id, "rm -rf /library/*")
    library.restore(driver, install_id, target, secrets, found[-1].id)
    assert _on_library(driver, install_id, sums) == before
    assert library.prune(driver, install_id, target, secrets, []) == 1
    assert [c.id for c in library.copies(driver, install_id, target, secrets)] == [found[-1].id]
    with pytest.raises(InstallerError) as refused:
        library.copies(driver, install_id, target, secrets, b"another key")
    assert refused.value.code == "BACKUP_MODELS_KEY"

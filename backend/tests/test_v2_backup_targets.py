"""Where backups go besides a folder: an S3-compatible bucket or an SFTP server (round 29). Unit level: how a
target is written and checked, and what rclone is told; the e2e suite moves real backups."""

import pytest

from manager import backups, remote
from manager.errors import InstallerError
from manager.secrets import SecretStore


@pytest.mark.req("V1-BACK-03")
@pytest.mark.parametrize(
    "target, expected",
    [
        ("s3://my-bucket/artisanhub", remote.Remote("s3", "my-bucket/artisanhub")),
        ("s3://my-bucket", remote.Remote("s3", "my-bucket")),
        (
            "s3://shop-backups/hub?endpoint=https://s3.eu-central-003.backblazeb2.com&region=eu-central-003",
            remote.Remote(
                "s3",
                "shop-backups/hub",
                endpoint="https://s3.eu-central-003.backblazeb2.com",
                region="eu-central-003",
            ),
        ),
        (
            "sftp://u123@u123.your-storagebox.de:23/home/artisanhub",
            remote.Remote("sftp", "/home/artisanhub", host="u123.your-storagebox.de", port=23, user="u123"),
        ),
        (
            "sftp://backup@192.0.2.10/backups",
            remote.Remote("sftp", "/backups", host="192.0.2.10", user="backup"),
        ),
    ],
)
def test_a_bucket_or_an_sftp_server_is_written_as_one_address(target, expected):
    assert remote.is_remote(target)
    assert remote.parse(target) == expected
    assert backups.check_folder_path(target) == target


@pytest.mark.req("V1-BACK-03")
@pytest.mark.parametrize(
    "target",
    [
        "s3://Not_A_Bucket/x",
        "s3://bucket/../escape",
        "s3://bucket/x?endpoint=ftp://a.example",
        "s3://bucket/x?token=abc",
        "sftp://user:password@host/backups",  # never a password in the address
        "sftp://host/backups",  # no user
        "sftp://user@host/back$(reboot)",
        "sftp://user@host:99999/x",
        "ftp://user@host/x",
    ],
)
def test_a_wrong_address_is_refused_with_what_is_wrong(target):
    with pytest.raises(InstallerError) as excinfo:
        backups.check_folder_path(target)
    assert excinfo.value.code == "BACKUP_FOLDER_INVALID"


@pytest.mark.req("V1-BACK-03")
def test_rclone_is_configured_by_its_environment_and_the_password_is_obscured_by_rclone_itself():
    secrets = SecretStore()
    secrets.put(remote.S3_ACCESS_KEY, "AKIA-test")
    secrets.put(remote.S3_SECRET_KEY, "s3-secret")
    secrets.put(remote.SFTP_PASSWORD, "sftp-pw")
    aws = remote.env(remote.parse("s3://b-1/x"), secrets)
    assert aws["RCLONE_CONFIG_TARGET_PROVIDER"] == "AWS" and "RCLONE_CONFIG_TARGET_ENDPOINT" not in aws
    assert aws["RCLONE_CONFIG_TARGET_NO_CHECK_BUCKET"] == "true"
    other = remote.env(remote.parse("s3://b-1/x?endpoint=https://minio.example:9000&region=home"), secrets)
    assert (other["RCLONE_CONFIG_TARGET_PROVIDER"], other["RCLONE_CONFIG_TARGET_ENDPOINT"]) == (
        "Other",
        "https://minio.example:9000",
    )
    assert other["RCLONE_CONFIG_TARGET_REGION"] == "home"
    sftp = remote.parse("sftp://backup@host.example:2222/srv")
    env = remote.env(sftp, secrets)
    assert "RCLONE_CONFIG_TARGET_PASS" not in env and env["AHI_TARGET_PASSWORD"] == "sftp-pw"
    assert remote.prelude(sftp) == (
        'export RCLONE_CONFIG_TARGET_PASS="$(rclone obscure "$AHI_TARGET_PASSWORD")" && '
    )
    assert remote.path(sftp, filename="a.ahbackup") == "TARGET:/srv/a.ahbackup"
    with pytest.raises(InstallerError) as excinfo:
        remote.env(sftp, SecretStore())
    assert excinfo.value.code == "BACKUP_NOT_SET_UP"


@pytest.mark.req("V1-BACK-03")
def test_the_setup_step_asks_for_the_credentials_a_target_needs(tmp_path):
    from manager.interview import ComponentChoice
    from manager.plan import Farm
    from tests.support.v1 import make_installer

    installer, *_ = make_installer(tmp_path)
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.LEGACY_FARM)
    installer.answer_access(False, "hub.workshop.lan", "Test workshop")
    need = ComponentChoice(choice="need")
    installer.answer_components({"database": need, "proxy": need, "spoolman": need})
    installer.start_apply(background=False)
    passphrase = "correct horse battery staple"
    values = {"folder": "s3://my-bucket/hub", "passphrase": passphrase, "passphrase_again": passphrase}
    view = installer.verify_step("backup.setup", values)
    result = next(s for s in view["steps"] if s["id"] == "backup.setup")["result"]
    assert result["error"]["code"] == "STEP_FIELD_MISSING" and result["detail"] == "access_key, secret_key"
    fields = {f["name"] for f in next(s for s in view["steps"] if s["id"] == "backup.setup")["collect"]}
    assert {"folder", "access_key", "secret_key", "password"} <= fields


@pytest.mark.req("V1-BACK-03")
def test_rclone_listings_keep_only_files():
    out = (
        'some log line\n[{"Path":"a.ahbackup","Name":"a.ahbackup","Size":12,"ModTime":"2026-11-11T02:00:00Z",'
        '"IsDir":false},{"Path":"d","Name":"d","Size":-1,"IsDir":true}]\n'
    )
    assert remote.parse_listing(out) == [
        {"name": "a.ahbackup", "size": 12, "modified": "2026-11-11T02:00:00Z"}
    ]
    assert remote.parse_listing("no json here") == []

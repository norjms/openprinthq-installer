import io
import json
import tarfile

import pytest

from manager.backup import RestoreChanges, create_backup, read_backup, restore
from manager.driver.fake import FakeDriver
from manager.errors import InstallerError
from manager.plan import load_plan
from manager.secrets import SecretStore
from manager.steps.base import registry
from tests.support.demo import DEMO_CATALOGUE, fake_world
from tests.support.samples import FIXED_TIME, sample_plan

PASSPHRASE = "correct horse battery staple"
SECRET = "tok_" + "Q7" * 20


def _secrets() -> SecretStore:
    return SecretStore({"secret:spoolman.token": SECRET})


def _config(tmp_path):
    config = tmp_path / "config"
    (config / "proxy").mkdir(parents=True)
    (config / "settings.toml").write_text('channel = "stable"\n', encoding="utf-8")
    (config / "proxy" / "hub.conf").write_text("server_name hub.example.test;\n", encoding="utf-8")
    return config


def _members(blob: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        return {m.name: tar.extractfile(m).read() for m in tar.getmembers()}


def _code(excinfo) -> str:
    return excinfo.value.code


@pytest.mark.req("V0-FLAG-01")
def test_a_backup_keeps_plan_secrets_and_data_as_separate_layers(tmp_path):
    plan = sample_plan()
    blob = create_backup(plan, _secrets(), PASSPHRASE, _config(tmp_path), clock=lambda: FIXED_TIME)
    members = _members(blob)
    assert set(members) == {
        "manifest.json",
        "plan.json",
        "secrets.enc",
        "data/config/settings.toml",
        "data/config/proxy/hub.conf",
    }
    manifest = json.loads(members["manifest.json"])
    assert (manifest["format"], manifest["tier"], manifest["kdf"]["name"]) == (1, "config", "scrypt")
    # The plan layer is portable and readable without the passphrase; the secrets layer is not.
    assert load_plan(members["plan.json"]) == plan
    assert SECRET.encode() not in members["plan.json"]
    assert SECRET.encode() not in members["secrets.enc"]

    restored = read_backup(blob, PASSPHRASE)
    assert restored.plan == plan
    assert restored.secrets.to_dict() == _secrets().to_dict()
    assert restored.config_files["proxy/hub.conf"] == b"server_name hub.example.test;\n"


@pytest.mark.req("V0-FLAG-01")
def test_only_the_config_tier_exists_in_v0(tmp_path):
    for tier in ("databases", "full"):
        with pytest.raises(InstallerError) as excinfo:
            create_backup(sample_plan(), _secrets(), PASSPHRASE, tier=tier)
        assert _code(excinfo) == "BACKUP_TIER_UNSUPPORTED"


@pytest.mark.req("V0-FLAG-02")
def test_a_wrong_passphrase_fails_and_changes_nothing(tmp_path):
    blob = create_backup(sample_plan(), _secrets(), PASSPHRASE, _config(tmp_path))
    driver = FakeDriver(behaviour=fake_world)
    target = tmp_path / "restored-config"
    with pytest.raises(InstallerError) as excinfo:
        restore(
            blob,
            "wrong passphrase",
            RestoreChanges(hostnames={"hub": "other.example.test"}),
            driver,
            DEMO_CATALOGUE,
            registry(),
            config_dir=target,
        )
    assert _code(excinfo) == "BACKUP_BAD_PASSPHRASE"
    assert driver.calls == []
    assert not target.exists()


@pytest.mark.req("V0-FLAG-02")
def test_damaged_or_unsafe_backups_are_refused(tmp_path):
    with pytest.raises(InstallerError) as excinfo:
        read_backup(b"not a backup", PASSPHRASE)
    assert _code(excinfo) == "BACKUP_CORRUPT"

    blob = create_backup(sample_plan(), _secrets(), PASSPHRASE)
    members = _members(blob)
    members["data/config/../../escape.txt"] = b"x"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, payload in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    with pytest.raises(InstallerError) as excinfo:
        read_backup(buffer.getvalue(), PASSPHRASE)
    assert _code(excinfo) == "BACKUP_CORRUPT"


@pytest.mark.req("V0-FLAG-02")
def test_restore_validates_the_hostname_change_before_touching_anything(tmp_path):
    blob = create_backup(sample_plan(), _secrets(), PASSPHRASE)
    driver = FakeDriver(behaviour=fake_world)
    for changes, code in (
        ({"hub": "https://not a host/"}, "RESTORE_HOSTNAME_INVALID"),
        ({"mailserver": "mail.example.test"}, "RESTORE_UNKNOWN_ROLE"),
    ):
        with pytest.raises(InstallerError) as excinfo:
            restore(blob, PASSPHRASE, RestoreChanges(hostnames=changes), driver, DEMO_CATALOGUE, registry())
        assert _code(excinfo) == code
    assert driver.calls == []

"""Backups and restores against the fake driver, a fake hub and a fake PostgreSQL (V1-BACK-01 to 06).

The fake driver keeps the files in volumes and host folders, and the helpers' pg_dump and pg_restore move a
FakePostgres database in and out of them, so these tests follow the data itself: what goes into a backup,
that the file holds no secret in the clear, and that a restore onto a new machine and a new name brings the
same data back.
"""

import io
import json
import tarfile
from datetime import timedelta

import pytest

from manager import archive, backups, tls
from manager import components as comp
from manager.driver.base import INSTALL_LABEL
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from manager.plan import Mode
from tests.support.backup import put_files
from tests.support.samples import FIXED_TIME
from tests.support.v1 import FakeHub, FakeLldap, all_images_present, make_installer, seeded

PASS = "correct horse battery staple"
FOLDER = "/srv/artisanhub-backups"


def _install(tmp_path, name="one", hub=None, auth=None, driver=None, pg=None, hostname="hub.workshop.lan"):
    installer, driver, hub, pg = make_installer(tmp_path / name, driver=driver, hub=hub, pg=pg, auth=auth)
    installer.preflight(None)
    installer.answer_access(False, hostname, "Test workshop")
    installer.continue_preflight()
    installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
        }
    )
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    return installer, driver, hub, pg


def _with_data(installer, driver, pg):
    plan = installer.load().plan
    pg.tables["hub"] = {"products": ["benchy", "planter"]}
    pg.tables["lldap"] = {"users": ["owner", "maker"]}
    prefix = f"ahi-{plan.install_id}"
    put_files(driver, f"{prefix}-spoolman-data", {"spoolman.db": b"SQLite spools"})
    put_files(driver, f"{prefix}-hub-data", {"uploads/benchy.3mf": b"model bytes"})
    put_files(driver, f"{prefix}-hub-library", {"library/huge.stl": b"x" * 64})
    return plan


def _set_up_backups(installer):
    view = installer.verify_step(
        "backup.setup", {"folder": FOLDER, "passphrase": PASS, "passphrase_again": PASS}
    )
    step = next(s for s in view["steps"] if s["id"] == "backup.setup")
    assert step["result"]["status"] == "passed", step["result"]
    return view


def _backup(installer, tier="full", models=None):
    installer.start_backup(tier, models, background=False)
    view = installer.backup_view()
    assert view["last"]["state"] == "done", view["last"]
    return view["last"]["name"]


def _members(driver, name):
    data = driver.host_files[FOLDER][name].data
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        manifest = json.loads(tar.extractfile(archive.MANIFEST).read())
        return manifest, tar.getnames(), data


# The file format


@pytest.mark.req("V1-BACK-01")
def test_an_encrypted_member_round_trips_in_chunks_and_any_change_is_caught(monkeypatch):
    monkeypatch.setattr(archive, "CHUNK", 7)
    key = archive.derive_key(PASS, b"0123456789abcdef", n=2**10)
    plain = b"spools and spools of filament" * 3
    sealed = io.BytesIO()
    archive.encrypt_stream(key, "data/x", io.BytesIO(plain), sealed)
    out = io.BytesIO()
    archive.decrypt_stream(key, "data/x", io.BytesIO(sealed.getvalue()), out)
    assert out.getvalue() == plain
    raw = sealed.getvalue()
    for broken in (
        raw[:-30],  # cut short at a chunk boundary or inside one
        raw[:40] + bytes([raw[40] ^ 1]) + raw[41:],  # one bit changed
        raw + raw[12:40],  # something after the last chunk
    ):
        with pytest.raises(InstallerError) as exc:
            archive.decrypt_stream(key, "data/x", io.BytesIO(broken), io.BytesIO())
        assert exc.value.code == "BACKUP_CORRUPT"
    # A member cannot be passed off as another one.
    with pytest.raises(InstallerError) as exc:
        archive.decrypt_stream(key, "data/y", io.BytesIO(raw), io.BytesIO())
    assert exc.value.code == "BACKUP_CORRUPT"
    # Nor an empty one, which is still a sealed last chunk.
    empty = io.BytesIO()
    archive.encrypt_stream(key, "e", io.BytesIO(b""), empty)
    assert archive.decrypt_stream(key, "e", io.BytesIO(empty.getvalue()), io.BytesIO()) == 0


@pytest.mark.req("V1-BACK-01")
def test_a_wrong_passphrase_is_told_apart_from_a_damaged_file(tmp_path):
    key = archive.derive_key(PASS, b"s" * 16)
    writer = archive.Writer(tmp_path / "b.ahbackup", key, b"s" * 16, tmp_path / "m")
    writer.add_plain(archive.PLAN, b"{}")
    writer.add_encrypted("secrets.json", io.BytesIO(b'{"secret:x": "hunter2"}'))
    writer.close({"install_id": "x"})
    assert b"hunter2" not in (tmp_path / "b.ahbackup").read_bytes()
    with pytest.raises(InstallerError) as exc:
        archive.Reader(tmp_path / "b.ahbackup", "not the passphrase")
    assert exc.value.code == "BACKUP_BAD_PASSPHRASE"
    reader = archive.Reader(tmp_path / "b.ahbackup", PASS)
    assert reader.decrypt("secrets.json") == b'{"secret:x": "hunter2"}'
    (tmp_path / "junk.ahbackup").write_bytes(b"not a tar at all")
    with pytest.raises(InstallerError) as exc:
        archive.read_manifest(tmp_path / "junk.ahbackup")
    assert exc.value.code == "BACKUP_CORRUPT"


# What a backup holds


@pytest.mark.req("V1-BACK-01", "V1-BACK-02")
def test_the_tiers_hold_the_databases_then_the_files_and_never_the_library(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    plan = installer.load().plan
    names = lambda tier: [i.name for i in backups.items(plan, tier)]  # noqa: E731
    assert names("databases") == [
        "data/hub.pgdump",
        "data/authelia.pgdump",
        "data/lldap.pgdump",
        "data/spoolman-data.tar",
    ]
    # The model library's own data is in a full backup; its models are the hub's library (round 34).
    # And the managed proxy's certificates and ACME account (B44).
    assert names("full") == names("databases") + [
        "data/hub-data.tar",
        "data/proxy-data.tar",
        "data/models-data.tar",
    ]
    connected = plan.model_copy(
        update={
            "components": {
                **plan.components,
                "auth": plan.components["auth"].model_copy(update={"mode": Mode.SKIP}),
                "directory": plan.components["directory"].model_copy(update={"mode": Mode.SKIP}),
                "spoolman": plan.components["spoolman"].model_copy(update={"mode": Mode.SKIP}),
            }
        }
    )
    # The hub's database is always in it, even one the user runs; the rest only when managed.
    assert [i.name for i in backups.items(connected, "databases")] == ["data/hub.pgdump"]
    with pytest.raises(InstallerError) as exc:
        backups.items(plan, "config")
    assert exc.value.code == "BACKUP_TIER_UNSUPPORTED"


@pytest.mark.req("V1-BACK-01")
def test_a_databases_backup_dumps_each_database_from_a_throwaway_container_and_keeps_secrets_sealed(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    plan = _with_data(installer, driver, pg)
    _set_up_backups(installer)
    name = _backup(installer, "databases")
    manifest, entries, data = _members(driver, name)
    assert (
        name.startswith(f"artisanhub-{plan.install_id}-")
        and "-databases-" in name
        and name.endswith(".ahbackup")
    )
    assert manifest["tier"] == "databases" and manifest["install_id"] == plan.install_id
    assert [m["name"] for m in manifest["members"]] == [
        "secrets.json",
        "interview.json",
        "release.json",
        "data/hub.pgdump",
        "data/authelia.pgdump",
        "data/lldap.pgdump",
        "data/spoolman-data.tar",
    ]
    # The plan is plain; nothing else is.
    assert "plan.json" in entries and all(
        e.endswith(".enc") for e in entries if e not in ("plan.json", "manifest.json")
    )
    secrets = installer.store.load_secrets()
    for ref in (comp.DATABASE_PASSWORD, comp.AUTH_CLIENT_SECRET, comp.HUB_API_KEY, tls.CA_KEY):
        assert secrets.get(ref).encode() not in data
    assert b"benchy" not in data and b"SQLite spools" not in data
    # Each dump ran in a short-lived container on the stack network, which is gone now.
    dumps = [n for op, n in driver.calls if op == "create_container" and n.endswith("-backup-dump")]
    assert len(dumps) == 3
    assert not [c for c in driver.containers if "-backup-" in c]
    # Spoolman's SQLite file was copied with Spoolman stopped, and Spoolman runs again.
    spoolman = f"ahi-{plan.install_id}-spoolman-spoolman"
    calls = [c for c in driver.calls if c[1] == spoolman or c[1].endswith("/v")]
    assert ("stop", spoolman) in calls and calls[-1] == ("start", spoolman)
    assert driver.containers[spoolman].running


@pytest.mark.req("V1-BACK-02")
def test_a_full_backup_adds_the_hubs_files_and_keeps_the_library_out_of_the_file(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    _with_data(installer, driver, pg)
    _set_up_backups(installer)
    manifest, _, _ = _members(driver, _backup(installer, "full"))
    held = [m["name"] for m in manifest["members"]]
    assert "data/hub-data.tar" in held
    assert "data/hub-library.tar" not in held
    installer._apply_overrides["clock"] = lambda: FIXED_TIME + timedelta(minutes=5)  # noqa: SLF001
    latest = _backup(installer, "full")
    # Both were made the same day, so retention keeps only the newer one (decision 88).
    listing = installer.list_backups()
    assert listing["folder"] == FOLDER and [b["name"] for b in listing["backups"]] == [latest]


@pytest.mark.req("V1-BACK-03")
def test_setting_up_backups_checks_the_passphrase_and_the_folder_and_keeps_only_a_key(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)

    def result(values):
        view = installer.verify_step("backup.setup", values)
        return next(s for s in view["steps"] if s["id"] == "backup.setup")["result"]

    assert result({"folder": FOLDER, "passphrase": PASS, "passphrase_again": PASS + "!"})["error"][
        "code"
    ] == ("BACKUP_PASSPHRASE_MISMATCH")
    assert result({"folder": FOLDER, "passphrase": "short", "passphrase_again": "short"})["error"][
        "code"
    ] == ("BACKUP_PASSPHRASE_WEAK")
    for bad in ("relative/path", "/", "/etc/backups", "/var/lib/docker/volumes", "/srv/a:b"):
        values = {"folder": bad, "passphrase": PASS, "passphrase_again": PASS}
        assert result(values)["error"]["code"] == "BACKUP_FOLDER_INVALID", bad
    driver.read_only_hosts.add("/mnt/readonly")
    values = {"folder": "/mnt/readonly", "passphrase": PASS, "passphrase_again": PASS}
    assert result(values)["error"]["code"] == "BACKUP_FOLDER_NOT_WRITABLE"
    with pytest.raises(InstallerError) as exc:
        installer.start_backup(background=False)
    assert exc.value.code == "BACKUP_NOT_SET_UP"
    view = _set_up_backups(installer)
    assert view["backup"]["folder"] == FOLDER and view["backup"]["set_up"]
    secrets = installer.store.load_secrets()
    assert secrets.has(backups.BACKUP_KEY) and secrets.has(backups.BACKUP_SALT)
    assert PASS not in json.dumps(secrets.to_dict())
    assert PASS not in (installer.settings.data_dir / "interview.json").read_text()
    # The check left nothing behind in the folder.
    assert driver.host_files[FOLDER] == {}


@pytest.mark.req("V1-BACK-03")
def test_a_failed_backup_is_reported_with_a_catalogue_code_and_leaves_no_partial_file(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    _set_up_backups(installer)
    driver.read_only_hosts.add(FOLDER)
    installer.start_backup("databases", background=False)
    view = installer.backup_view()
    assert view["last"]["state"] == "failed"
    assert view["last"]["error"]["code"] == "BACKUP_FOLDER_NOT_WRITABLE"
    assert view["last"]["error"]["message"] and view["last"]["error"]["check"]
    assert view["last_success"] is None
    assert not list((installer.settings.data_dir / "scratch").glob("*.ahbackup"))


@pytest.mark.req("V1-BACK-03")
def test_nothing_else_starts_beside_a_backup_that_runs_by_itself(tmp_path, monkeypatch):
    """Tonight's backup, the first one and an update's run on their caller's thread, and count too."""
    installer, driver, hub, pg = _install(tmp_path)
    _set_up_backups(installer)
    seen = []

    def during(*args, **kwargs):
        for start in (installer.start_backup, installer.start_apply, installer.guard_idle):
            with pytest.raises(InstallerError) as exc:
                start()
            seen.append(exc.value.code)
        raise InstallerError("BACKUP_FAILED")

    monkeypatch.setattr(backups, "create_backup", during)
    installer.start_backup("full", background=False)
    assert seen == ["BACKUP_RUNNING"] * 3
    installer.guard_idle()  # over


# Restoring


def _new_machine(tmp_path, old_driver, hub_key, name="two"):
    """A clean machine with only the backup folder copied over, and a hub that will come back set up."""
    driver = all_images_present()
    driver.host_files[FOLDER] = dict(old_driver.host_files[FOLDER])
    hub = FakeHub(complete=True, farm="openprinthq", key=hub_key)
    auth = FakeLldap()
    installer, driver, hub, pg = make_installer(tmp_path / name, driver=driver, hub=hub, auth=auth)
    return installer, driver, hub, pg, auth


@pytest.mark.req("V1-BACK-04")
def test_a_restore_onto_a_new_machine_and_name_brings_the_data_back_and_reruns_what_the_name_affects(
    tmp_path,
):
    installer, driver, hub, pg = _install(tmp_path)
    plan = _with_data(installer, driver, pg)
    _set_up_backups(installer)
    name = _backup(installer, "full")
    old_secrets = installer.store.load_secrets()

    target, d2, hub2, pg2, auth2 = _new_machine(tmp_path, driver, hub.key)
    listing = target.list_backups(FOLDER)
    assert [b["name"] for b in listing["backups"]] == [name]
    check = target.restore_check(FOLDER, name, PASS)
    assert check["install_id"] == plan.install_id and check["replaces"] == [] and check["keeps"] == []
    # A new machine has no model files; the copy made with this backup brings them (V1-BACK-09).
    assert check["model_files"] == "restored" and check["models"]["files"] == 1
    assert check["hostnames"] == {"hub": "hub.workshop.lan"}
    view = target.restore(FOLDER, name, PASS, {"hub": "hub.newshop.lan"}, background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    assert view["stage"] == "summary" and view["install_id"] == plan.install_id
    # The data is back: the databases, loaded before the hub, LLDAP and Authelia first started.
    assert pg2.tables["hub"] == {"products": ["benchy", "planter"]}
    assert pg2.tables["lldap"] == {"users": ["owner", "maker"]}
    assert {"hub", "lldap"} <= set(pg2.restored)
    starts = [n for op, n in d2.calls if op == "start"]
    hub_name = f"ahi-{plan.install_id}-hub-hub"
    restores = [i for i, n in enumerate(starts) if n.endswith("-restore-db")]
    assert len(restores) == 3 and max(restores) < starts.index(hub_name)
    assert max(restores) < starts.index(f"ahi-{plan.install_id}-directory-lldap")
    assert max(restores) < starts.index(f"ahi-{plan.install_id}-auth-authelia")
    # Files are back with their owners, the model files among them, before the hub first starts.
    prefix = f"ahi-{plan.install_id}"
    spools = d2.volume_files[f"{prefix}-spoolman-data"]["spoolman.db"]
    assert (spools.data, spools.uid, spools.mode) == (b"SQLite spools", 1000, 0o640)
    assert d2.volume_files[f"{prefix}-hub-data"]["uploads/benchy.3mf"].data == b"model bytes"
    assert _volume(d2, plan, "hub-library") == {"library/huge.stl": b"x" * 64}
    models = next(i for i, n in enumerate(starts) if n.endswith("-restore-models"))
    assert models < starts.index(hub_name)
    # The new name is everywhere it matters.
    hub_env = d2.containers[hub_name].spec.env_dict()
    assert hub_env["HUB_PUBLIC_URL"] == "https://hub.newshop.lan"
    assert hub_env["HUB_OIDC_ISSUER"] == "https://hub.newshop.lan/authelia"
    assert "https://hub.newshop.lan/auth/callback" in "".join(seeded(d2, "auth-config").values())
    caddyfile = seeded(d2, "proxy-config")["Caddyfile"]
    assert "https://hub.newshop.lan {" in caddyfile and "hub.workshop.lan" not in caddyfile
    # The secrets came back, so the hub's key still works; the authority was remade for the new domain.
    secrets = target.store.load_secrets()
    assert secrets.get(comp.HUB_API_KEY) == old_secrets.get(comp.HUB_API_KEY)
    assert hub2.initialize_calls == 0
    assert secrets.get(tls.CA_CERT) != old_secrets.get(tls.CA_CERT)
    assert tls.authority_covers(secrets.get(tls.CA_CERT), ["hub.newshop.lan"])
    assert hub_env["HUB_OIDC_CA_PEM"] == secrets.get(tls.CA_CERT)
    # Steps that checked the old name are pending again, from the summary.
    assert view["rerun"] == ["auth.signin"]
    # It says why it is pending again, not as on a first install (found in the hand restore).
    rerun_signin = next(s for s in view["steps"] if s["id"] == "auth.signin")
    assert "new name" in rerun_signin["rerun_note"] and "same login" in rerun_signin["rerun_note"]
    assert "auth.signin" in view["pending"]["later"]
    signin = next(s for s in view["steps"] if s["id"] == "auth.signin")
    assert signin["result"]["status"] == "pending"
    # Backups carry on into the folder the backup came from, with the same passphrase.
    assert view["backup"]["folder"] == FOLDER and view["backup"]["set_up"]
    assert not (target.settings.data_dir / "restore").exists()


@pytest.mark.req("V1-BACK-04")
def test_a_restore_onto_the_same_name_in_the_same_domain_keeps_the_authority(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    _with_data(installer, driver, pg)
    _set_up_backups(installer)
    name = _backup(installer, "databases")
    old = installer.store.load_secrets()
    target, d2, *_ = _new_machine(tmp_path, driver, hub.key)
    view = target.restore(FOLDER, name, PASS, {"hub": "hub2.workshop.lan"}, background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    secrets = target.store.load_secrets()
    assert secrets.get(tls.CA_CERT) == old.get(tls.CA_CERT)
    assert secrets.get(tls.HUB_CERT) != old.get(tls.HUB_CERT)
    assert view["plan"]["hostnames"] == {"hub": "hub2.workshop.lan"}


@pytest.mark.req("V1-BACK-04")
def test_a_restore_with_the_wrong_passphrase_or_a_bad_name_changes_nothing(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    _set_up_backups(installer)
    name = _backup(installer, "databases")
    target, d2, *_ = _new_machine(tmp_path, driver, hub.key)
    for args, code in (
        ((FOLDER, name, "wrong passphrase entirely"), "BACKUP_BAD_PASSPHRASE"),
        ((FOLDER, "missing.ahbackup", PASS), "BACKUP_NOT_FOUND"),
        ((FOLDER, "../etc/passwd", PASS), "BACKUP_NOT_FOUND"),
    ):
        with pytest.raises(InstallerError) as exc:
            target.restore(*args, background=False)
        assert exc.value.code == code
    with pytest.raises(InstallerError) as exc:
        target.restore(FOLDER, name, PASS, {"hub": "not a hostname"}, background=False)
    assert exc.value.code == "RESTORE_HOSTNAME_INVALID"
    # Only the helpers that read the folder ran: no volume, network or service was made.
    made = {op for op, n in d2.mutating_calls() if "-backup-read" not in n}
    assert made <= {"pull"}
    assert not d2.volumes and not d2.networks
    assert target.load().stage.value == "access"


@pytest.mark.req("V1-BACK-06")
def test_a_restore_over_a_running_stack_needs_confirming_and_says_what_it_replaces(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    plan = _with_data(installer, driver, pg)
    _set_up_backups(installer)
    name = _backup(installer, "full")
    check = installer.restore_check(FOLDER, name, PASS)
    assert f"container ahi-{plan.install_id}-hub-hub" in check["replaces"]
    assert f"volume ahi-{plan.install_id}-hub-data" in check["replaces"]
    before = list(driver.containers)
    with pytest.raises(InstallerError) as exc:
        installer.restore(FOLDER, name, PASS, background=False)
    assert exc.value.code == "RESTORE_CONFIRM_NEEDED"
    assert f"ahi-{plan.install_id}-hub-hub" in exc.value.detail
    assert list(driver.containers) == before and driver.containers[f"ahi-{plan.install_id}-hub-hub"].running
    # Confirmed: the stack and its data are replaced by the backup's.
    pg.tables["hub"]["products"].append("made after the backup")
    original = driver.remove_volume

    def remove_volume(volume):
        original(volume)
        if volume.endswith("-database-data"):
            # The one Postgres holds them all (round 29).
            for database in ("hub", "authelia", "lldap"):
                pg.tables.pop(database, None)

    driver.remove_volume = remove_volume
    hub.reach.clear()
    view = installer.restore(FOLDER, name, PASS, confirm=True, background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    assert pg.tables["hub"] == {"products": ["benchy", "planter"]}
    assert view["rerun"] == []
    assert all(s["rerun_note"] == "" for s in view["steps"])
    assert {c.labels[INSTALL_LABEL] for c in driver.list_containers({})} == {plan.install_id}


def _drop_databases_with_their_volume(driver, pg):
    """Docker's Postgres keeps every database in its volume; the fake one is told when that goes."""
    original = driver.remove_volume

    def remove_volume(volume):
        original(volume)
        if volume.endswith("-database-data"):
            for database in ("hub", "authelia", "lldap"):
                pg.tables.pop(database, None)

    driver.remove_volume = remove_volume


def _volume(driver, plan, suffix):
    return {k: f.data for k, f in driver.volume_files.get(f"ahi-{plan.install_id}-{suffix}", {}).items()}


@pytest.mark.req("V1-BACK-08")
@pytest.mark.parametrize("tier", ["full", "databases"])
def test_a_restore_on_the_same_machine_keeps_every_file_the_backup_cannot_bring_back(tmp_path, tier):
    installer, driver, hub, pg = _install(tmp_path)
    plan = _with_data(installer, driver, pg)
    prefix = f"ahi-{plan.install_id}"
    _set_up_backups(installer)
    installer.set_backup_models(False)
    name = _backup(installer, tier)
    put_files(driver, f"{prefix}-hub-data", {"uploads/later.3mf": b"made after the backup"})
    models = _volume(driver, plan, "hub-library")
    assert models
    check = installer.restore_check(FOLDER, name, PASS)
    # Said before anything is touched: what goes, and what stays because this backup does not hold it.
    assert f"volume {prefix}-database-data" in check["replaces"]
    assert f"volume {prefix}-hub-library" not in check["replaces"]
    assert f"{prefix}-hub-library" in check["keeps"]
    assert check["model_files"] == "kept"
    assert (f"{prefix}-hub-data" in check["keeps"]) is (tier == "databases")
    pg.tables["hub"]["products"].append("made after the backup")
    _drop_databases_with_their_volume(driver, pg)
    hub.reach.clear()
    view = installer.restore(FOLDER, name, PASS, confirm=True, background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    assert pg.tables["hub"] == {"products": ["benchy", "planter"]}
    assert _volume(driver, plan, "hub-library") == models
    # The hub's own files are the backup's where it holds them, and left alone where it does not.
    later = any("later" in path for path in _volume(driver, plan, "hub-data"))
    assert later is (tier == "databases")


@pytest.mark.req("V1-BACK-08")
def test_a_restore_keeps_the_model_files_of_a_different_installation_too(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    _with_data(installer, driver, pg)
    _set_up_backups(installer)
    name = _backup(installer, "full", models=False)
    here, d2, hub2, pg2 = _install(tmp_path, "two", hostname="hub.other.lan")
    other = _with_data(here, d2, pg2)
    d2.host_files[FOLDER] = driver.host_files[FOLDER]
    check = here.restore_check(FOLDER, name, PASS)
    assert check["keeps"] == [f"ahi-{other.install_id}-hub-library"]
    # The files that stay are the other hub's: this backup's own models come back without theirs.
    assert check["model_files"] == "missing"
    _drop_databases_with_their_volume(d2, pg2)
    hub2.reach.clear()
    view = here.restore(FOLDER, name, PASS, confirm=True, background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    assert _volume(d2, other, "hub-library")
    assert f"ahi-{other.install_id}-hub-data" not in d2.volumes


@pytest.mark.req("V1-BACK-04")
def test_a_restore_never_loads_into_a_database_that_already_holds_data(tmp_path):
    installer, driver, hub, pg = _install(tmp_path)
    _with_data(installer, driver, pg)
    _set_up_backups(installer)
    name = _backup(installer, "databases")
    target, d2, hub2, pg2, *_ = _new_machine(tmp_path, driver, hub.key)
    pg2.tables["hub"] = {"other": ["data"]}
    view = target.restore(FOLDER, name, PASS, background=False)
    assert view["apply"]["state"] == "failed"
    assert view["apply"]["error"]["code"] == "RESTORE_DATABASE_NOT_EMPTY"
    assert pg2.tables["hub"] == {"other": ["data"]}


@pytest.mark.req("V1-BACK-03")
def test_a_backup_puts_its_data_on_the_disk_as_it_goes(tmp_path, monkeypatch):
    """A hub's worth of data written out in one go kept the whole machine waiting for the disk."""
    synced = []
    monkeypatch.setattr(archive.os, "fdatasync", lambda number: synced.append(number))
    out = archive.Steady((tmp_path / "x").open("wb"), every=1000)
    for _ in range(25):
        out.write(b"a" * 100)
    assert len(synced) == 2 and out.tell() == 2500
    out.close()
    assert (tmp_path / "x").read_bytes() == b"a" * 2500

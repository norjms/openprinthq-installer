"""What the backup helpers do, for the fake driver: pg_dump and pg_restore against a FakePostgres, and the
few shell commands the folder helpers run against a host folder.

The fake runs no shell. It recognises the installer's own commands and does what they would do, and fails
the way they would: a database host nobody answers to, a folder that is read-only, a dump that is missing.
"""

import hashlib
import json
import posixpath
from datetime import UTC, datetime, timedelta

from manager import backups, library
from manager import components as comp
from manager.backups import FOLDER_TARGET
from manager.driver.fake import FakeDriver, FakeFile


def _arg(command: tuple[str, ...], flag: str) -> str:
    return command[command.index(flag) + 1]


def _folder(spec) -> tuple[str, bool]:
    mount = next(m for m in spec.mounts if m.target == FOLDER_TARGET)
    return mount.volume, mount.read_only


def _models(spec, driver: FakeDriver) -> tuple[int, str]:
    """restic on the model files (manager.library): its folder of copies in the backup folder, each with every
    file of that moment. A copy is made a minute after the newest backup there, as in a night's run."""
    env, mounts = spec.env_dict(), {m.target: m for m in spec.mounts}
    install_id = spec.name.removeprefix("ahi-").rsplit("-", 2)[0]
    files = driver.host_files.setdefault(mounts[FOLDER_TARGET].volume, {})
    start = library.place(install_id) + "/"
    ours = {n.removeprefix(start): f for n, f in files.items() if n.startswith(start)}
    if "config" in ours and ours["config"].data.decode() != env["RESTIC_PASSWORD"]:
        return 12, '{"message_type":"exit_error","code":12,"message":"wrong password or no key found"}'
    if spec.name.endswith("-backup-models"):
        if mounts[FOLDER_TARGET].volume in driver.read_only_hosts:
            return 1, '{"message_type":"exit_error","code":1,"message":"Fatal: read-only file system"}'
        if "config" not in ours:
            if env["AHI_FIRST"] != "yes":
                return library.NOT_THERE, ""
            files[start + "config"] = FakeFile(env["RESTIC_PASSWORD"].encode())
        held = driver.volume_files.get(mounts[library.LIBRARY].volume, {})
        dates = [at for n in files if (at := backups.made_at(n, install_id))]
        when = max(dates, default=datetime(2026, 11, 10, tzinfo=UTC)) + timedelta(minutes=1)
        body = {"time": when.isoformat(), "files": {n: f.data.hex() for n, f in held.items()}}
        copy_id = hashlib.sha256(f"{when}{len(ours)}".encode()).hexdigest()
        files[f"{start}snapshots/{copy_id}"] = FakeFile(json.dumps(body).encode())
        size = sum(len(f.data) for f in held.values())
        said = {"message_type": "summary", "files_new": len(held), "files_changed": 0, "data_added": size}
        said |= {"total_files_processed": len(held), "total_bytes_processed": size}
        return 0, '{"message_type":"status","percent_done":0.5}\n' + json.dumps(said)
    if "config" not in ours:
        return library.NOT_THERE, "Fatal: repository does not exist"
    copies = {n.split("/")[1]: json.loads(f.data) for n, f in ours.items() if n.startswith("snapshots/")}
    if spec.name.endswith("-models-list"):
        rows = []
        for copy_id, body in copies.items():
            size = sum(len(data) // 2 for data in body["files"].values())
            summary = {"total_files_processed": len(body["files"]), "total_bytes_processed": size}
            rows.append({"id": copy_id, "time": body["time"], "summary": summary})
        return 0, json.dumps(rows)
    if spec.name.endswith("-models-prune"):
        for copy_id in env["AHI_COPIES"].split():
            del files[f"{start}snapshots/{copy_id}"]
        return 0, ""
    table = driver.volume_files.setdefault(mounts["/to/library"].volume, {})
    for name, data in copies[env["AHI_COPY"]]["files"].items():
        if env["AHI_HOW"] != "never" or name not in table:
            table[name] = FakeFile(bytes.fromhex(data), 0o640, 1000, 1000)
    return 0, '{"message_type":"summary"}'


def simulate(spec, driver: FakeDriver, pg) -> tuple[int, str] | None:
    """The outcome of a helper the backups module starts, or None when ``spec`` is not one of them."""
    command = spec.command
    if spec.image == comp.POSTGRES_IMAGE and command and command[0] in ("pg_dump", "pg_restore"):
        host, database = _arg(command, "--host"), _arg(command, "--dbname")
        if host == comp.POSTGRES_HOST and driver.resolve(spec.network, host) is None:
            return 1, f'pg: could not translate host name "{host}" to address'
        if command[0] == "pg_dump":
            body = json.dumps({"database": database, "tables": pg.tables.get(database, {})}).encode()
            driver.write_file(spec.name, "/tmp/out.pgdump", body)
            return 0, ""
        files = driver.read_files(spec.name, "/tmp/in.pgdump")
        if not files:
            return 1, "pg_restore: error: could not open input file"
        dump = json.loads(files["/tmp/in.pgdump"])
        if pg.tables.get(database):
            return 1, "pg_restore: error: relation already exists"
        pg.databases.setdefault(database, _arg(command, "--username"))
        pg.tables[database] = {k: list(v) for k, v in dump["tables"].items()}
        pg.restored.append(database)
        return 0, ""
    if spec.image == comp.STORE_DB_IMAGE and command and command[0] == "sh":
        # The store's MariaDB (V2-STORE-09), kept as ``pg.store_tables``.
        script = command[-1]
        tables = getattr(pg, "store_tables", None)
        if tables is None:
            pg.store_tables = tables = {}
        if script.startswith("mariadb-dump"):
            driver.write_file(spec.name, "/tmp/out.sql", ("-- MariaDB dump\n" + json.dumps(tables)).encode())
            return 0, ""
        if "information_schema" in script:
            return (0, "") if not tables else (1, "")
        files = driver.read_files(spec.name, "/tmp/in.sql")
        if not files:
            return 1, "sh: can't open /tmp/in.sql: no such file"
        loaded = json.loads(files["/tmp/in.sql"].decode().split("\n", 1)[1])
        tables.clear()
        tables.update(loaded)
        pg.restored.append("store")
        return 0, ""
    if spec.name.endswith(("-backup-models", "-models-list", "-models-prune", "-restore-models")):
        return _models(spec, driver)
    if spec.name.endswith(("-models-size", "-backup-room")):
        sizes = [
            (sum(len(f.data) for f in driver.volume_files.get(m.volume, {}).values()) + 1023) // 1024
            for m in spec.mounts
        ]
        return 0, "\n".join(str(s) for s in sizes)
    if not ("-backup-" in spec.name or "-restore-" in spec.name) or not command:
        return None
    script = command[-1]
    if spec.name.endswith("-backup-live"):
        volume = next(m.volume for m in spec.mounts if m.target == "/v")
        for path, file in driver.volume_files.get(volume, {}).items():
            driver.write_file(spec.name, f"/tmp/copy/v/{path}", file.data)
        return 0, ""
    if spec.name.endswith("-backup-move"):
        mounts = {m.target: m.volume for m in spec.mounts}
        old, new = (
            driver.host_files.setdefault(mounts["/old"], {}),
            driver.host_files.setdefault(mounts["/new"], {}),
        )
        if mounts["/new"] in driver.read_only_hosts or mounts["/old"] in driver.read_only_hosts:
            return 1, "mv: can't remove: Read-only file system"
        for name in [n for n in old if n.endswith(".ahbackup") and "/" not in n or "-models/" in n]:
            new[name] = old.pop(name)
        return 0, ""
    if FOLDER_TARGET in [m.target for m in spec.mounts]:
        folder, read_only = _folder(spec)
        files = driver.host_files.setdefault(folder, {})
        if spec.name.endswith("-backup-list"):
            lines = [
                f"{FOLDER_TARGET}/{name}|{len(f.data)}|1794225600"
                for name, f in sorted(files.items())
                if name.endswith(".ahbackup") and "/" not in name
            ]
            return 0, "\n".join(lines)
        if spec.name.endswith("-backup-notes"):
            # A standby server's notes (V2-STBY-03), read as "<kind> <text>".
            install_id = spec.name.removeprefix("ahi-").removesuffix("-backup-notes")
            noted = [(k, files.get(f"artisanhub-{install_id}.{k}")) for k in ("active", "standby")]
            return 0, "\n".join(f"{k} {f.data.decode() if f else ''}" for k, f in noted)
        writable = not read_only and folder not in driver.read_only_hosts
        if not writable:
            return 1, f"sh: can't create {FOLDER_TARGET}/x: Read-only file system"
        if spec.name.endswith("-backup-write"):
            source, target = (posixpath.basename(p.strip('"')) for p in script.split()[1:3])
            if source not in files:
                return 1, f"mv: can't rename '{source}': No such file or directory"
            files[target] = files.pop(source)
            return 0, ""
        if spec.name.endswith("-backup-note"):
            words = script.split()
            files[posixpath.basename(words[-1])] = FakeFile(words[2].strip("'").encode(), 0o644, 0, 0)
            return 0, ""
        if spec.name.endswith("-backup-prune"):
            for path in script.split()[2:]:
                files.pop(posixpath.basename(path.strip('"')), None)
            return 0, ""
        return 0, ""  # the write check
    return 0, ""


def install_simulation(driver: FakeDriver, pg) -> None:
    """Wrap the driver's behaviour so the backup helpers do what they would."""
    previous = driver.behaviour
    if not hasattr(pg, "restored"):
        pg.restored = []

    def behaviour(spec, d):
        outcome = simulate(spec, d, pg)
        return previous(spec, d) if outcome is None else outcome

    driver.behaviour = behaviour


def put_files(driver: FakeDriver, volume: str, files: dict[str, bytes], uid: int = 1000) -> None:
    table = driver.volume_files.setdefault(volume, {})
    for path, data in files.items():
        table[path] = FakeFile(data, 0o640, uid, uid)

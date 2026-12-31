"""Fakes for the v1 unit tests: a PostgreSQL server, a hub, and an installer wired to them.

They model only what the installer relies on, and they fail the way the real things do, so a unit test
can show a wrong password or a missing privilege turning into the right catalogue code.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

from manager import components as comp
from manager import license as lic
from manager.config import Settings
from manager.driver.fake import FakeDriver
from manager.errors import InstallerError
from manager.hubclient import SetupResult, SetupStatus
from manager.installer import Installer
from manager.steps.base import StepContext
from tests.support.backup import install_simulation
from tests.support.samples import FIXED_TIME


@dataclass
class FakePostgres:
    """One server: roles with passwords and a superuser flag, databases with owners, tables per database."""

    roles: dict[str, tuple[str, bool]] = field(default_factory=lambda: {"postgres": ("admin-pw", True)})
    databases: dict[str, str] = field(default_factory=lambda: {"postgres": "postgres"})
    tables: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    up: bool = True
    # What `SHOW server_version_num` answers (B28): PostgreSQL 16.4 unless a test says otherwise.
    version_num: int = 160004
    connections: list[tuple[str, str]] = field(default_factory=list)
    statements: list[str] = field(default_factory=list)
    # Whole scripts run, as (user, database, script).
    scripts: list[tuple[str, str, str]] = field(default_factory=list)
    # Databases a restore loaded, in order.
    restored: list[str] = field(default_factory=list)
    # Schemas set aside while an update is undone (manager.updater), per database: name to its tables.
    aside: dict[str, dict[str, dict[str, list[str]]]] = field(default_factory=dict)

    def connect(self, *, host: str, port: int, user: str, password: str, database: str, timeout: float = 10):
        if not self.up:
            raise InstallerError("DB_UNREACHABLE", f"{user}@{host}:{port}/{database}: connection refused")
        if self.roles.get(user, (None,))[0] != password:
            raise InstallerError("DB_AUTH_FAILED", f"{user}@{host}:{port}/{database}")
        if database not in self.databases:
            raise InstallerError("DB_NOT_FOUND", database)
        self.connections.append((user, database))
        return _FakeConn(self, user, database)


class _FakeConn:
    def __init__(self, server: FakePostgres, user: str, database: str) -> None:
        self.server, self.user, self.database = server, user, database

    def script(self, sql: str) -> None:
        s = self.server
        s.scripts.append((self.user, self.database, sql))
        tables = s.tables.setdefault(self.database, {})
        for name in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", sql):
            tables.setdefault(name, [])

    def run(self, sql: str, **params):
        s = self.server
        s.statements.append(sql)
        superuser = s.roles[self.user][1]
        if sql == "SELECT 1":
            return [[1]]
        if sql == "SHOW server_version_num":
            return [[str(s.version_num)]]
        if sql.startswith("SELECT count(*) FROM information_schema.tables"):
            return [[len(s.tables.get(self.database, {}))]]
        if sql.startswith("SELECT 1 FROM pg_roles"):
            return [[1]] if params["name"] in s.roles else []
        if sql.startswith("SELECT 1 FROM pg_database"):
            return [[1]] if params["name"] in s.databases else []
        m = re.match(r'(CREATE|ALTER) ROLE "(\w+)" WITH LOGIN PASSWORD \'([\w-]+)\'$', sql)
        if m:
            if not superuser:
                raise InstallerError("DB_NOT_PRIVILEGED", "permission denied to create role")
            s.roles[m.group(2)] = (m.group(3), False)
            return None
        m = re.match(r'CREATE DATABASE "(\w+)" OWNER "(\w+)"$', sql)
        if m:
            if not superuser:
                raise InstallerError("DB_NOT_PRIVILEGED", "permission denied to create database")
            s.databases[m.group(1)] = m.group(2)
            return None
        tables = s.tables.setdefault(self.database, {})
        aside = s.aside.setdefault(self.database, {})
        if sql.startswith("SELECT table_schema, table_name, column_name"):
            return [["public", name, "token", "text", "YES", None] for name in tables]
        if sql.startswith("SELECT schema_name"):
            return [["public"], *([name] for name in aside)]
        m = re.match(r'SELECT \* FROM "public"."(\w+)"$', sql)
        if m:
            return [[row] for row in tables[m.group(1)]]
        m = re.match(r'ALTER SCHEMA "public" RENAME TO "(\w+)"$', sql)
        if m:
            aside[m.group(1)] = s.tables.pop(self.database)
            return None
        if sql == 'CREATE SCHEMA "public"':
            return None
        m = re.match(r'DROP SCHEMA "(\w+)" CASCADE$', sql)
        if m:
            del aside[m.group(1)]
            return None
        if sql.startswith("CREATE TABLE IF NOT EXISTS"):
            if s.databases[self.database] != self.user and not superuser:
                raise InstallerError("DB_CHECK_FAILED", "permission denied for schema public")
            tables.setdefault(sql.split()[5], [])
            return None
        if sql.startswith("INSERT INTO"):
            tables[sql.split()[2]].append(params["token"])
            return None
        if sql.startswith("SELECT token FROM"):
            return [[t] for t in tables[sql.split()[3]] if t == params["token"]]
        if sql.startswith("DROP TABLE"):
            tables.pop(sql.split()[2])
            return None
        raise AssertionError(f"the fake does not understand: {sql}")

    def close(self) -> None:
        pass


@dataclass
class FakeHub:
    """The hub's health, setup and connection APIs, as the installer sees them."""

    ready_after: int = 0
    farm: str | None = None
    complete: bool = False
    initialize_calls: int = 0
    health_calls: int = 0
    connections: dict[str, dict[str, str]] = field(default_factory=dict)
    reachable: set[str] = field(
        default_factory=lambda: {"http://spoolman:8000", "http://openprinthq-router:80/apps/farm"}
    )
    connection_secrets: dict[str, dict[str, str]] = field(default_factory=dict)
    fail_status_once: bool = False
    key: str = "ahk_fake_installer_key_0123456789"
    # Update notices the installer sent (V2-ORCA-17): (part, version, ready).
    notices: list[tuple[str, str, bool]] = field(default_factory=list)
    # What it was told about the backups (V1-BACK-11), and whether it answers that call.
    backup_notices: list[tuple[bool, str, str]] = field(default_factory=list)
    deaf: bool = False
    # The optional crafts the hub has on (V2-CRAFT-02), and each change the installer made to them.
    crafts_on: list[str] = field(default_factory=list)
    # The desktop apps the installer told it about (V2-APPS-05), and each list it sent.
    apps: list[dict] = field(default_factory=list)
    app_changes: list[list[str]] = field(default_factory=list)
    craft_changes: list[list[str]] = field(default_factory=list)
    # The choice for the desktops' files the hub keeps (V2-APPS-09), None until set, and each one it was told.
    files: str | None = None
    files_told: list[str] = field(default_factory=list)

    def health(self) -> dict:
        self.health_calls += 1
        if self.health_calls <= self.ready_after:
            raise InstallerError("HUB_NOT_READY", "migrations pending")
        return {"ok": True, "database": "ok", "migrations": "done"}

    def setup_status(self) -> SetupStatus:
        if self.fail_status_once:
            self.fail_status_once = False
            raise InstallerError("HUB_UNREACHABLE", "GET /api/setup/v1/status: ConnectError")
        return SetupStatus(complete=self.complete, farm=self.farm)

    def initialize(
        self, token: str, farm: str, team_name: str, crafts: list[str] | None = None
    ) -> SetupResult:
        self.initialize_calls += 1
        if self.complete:
            raise InstallerError("HUB_SETUP_ALREADY_DONE")
        self.complete, self.farm = True, farm
        self.crafts_on = list(crafts or [])
        return SetupResult(api_key=self.key, team_name=team_name, farm=farm)

    def crafts(self, api_key: str) -> list[str]:
        assert api_key == self.key
        return ["3d_printing", *self.crafts_on]

    def set_apps(self, api_key: str, apps: list[dict]) -> list[str]:
        self.apps = [dict(a) for a in apps]
        self.app_changes.append([a["id"] for a in apps])
        return [a["id"] for a in apps]

    def desktop_files(self, api_key: str) -> str | None:
        assert api_key == self.key
        return self.files

    def set_desktop_files(self, api_key: str, files: str) -> None:
        assert api_key == self.key
        self.files = files
        self.files_told.append(files)

    # Settings, Updates (V2-TRAIN-02): the owner's answers (None: a hub without them), and what it was told.
    release_settings: dict | None = None
    release_told: list[tuple[dict, str | None]] = field(default_factory=list)

    def release(self, api_key: str) -> dict | None:
        assert api_key == self.key
        return dict(self.release_settings) if self.release_settings is not None else None

    def report_release(self, api_key: str, status: dict, request_done: str | None = None) -> bool:
        assert api_key == self.key
        if self.release_settings is None:
            return False
        self.release_told.append((status, request_done))
        if request_done and (self.release_settings.get("request") or {}).get("id") == request_done:
            self.release_settings["request"] = None
        return True

    def set_crafts(self, api_key: str, crafts: list[str]) -> list[str]:
        assert api_key == self.key
        self.crafts_on = [c for c in crafts if c != "3d_printing"]
        self.craft_changes.append(list(self.crafts_on))
        return ["3d_printing", *self.crafts_on]

    def set_connection(
        self, api_key: str, kind: str, config: dict[str, str], secrets: dict[str, str] | None = None
    ) -> None:
        assert api_key == self.key
        if kind == "legacy_farm":
            # The hub knows no other farm: a connection to one is not a service it has.
            raise InstallerError("HUB_BAD_RESPONSE", f"connection {kind} answered 404")
        self.connections[kind] = dict(config)
        if secrets:
            self.connection_secrets[kind] = dict(secrets)

    keys_made: list[tuple[str, list[str]]] = field(default_factory=list)

    def make_key(self, api_key: str, name: str, scopes: list[str]) -> str:
        assert api_key == self.key
        self.keys_made.append((name, list(scopes)))
        return f"ahk_fake_{len(self.keys_made)}_{name.replace(' ', '_')}"

    app_keys: list[dict] = field(default_factory=list)

    def mobile_key(self, api_key: str, name: str, scopes: list[str], bind_instance: bool) -> dict:
        assert api_key == self.key
        made = {
            "id": len(self.app_keys) + 100,
            "name": name,
            "scopes": list(scopes),
            "revoked": False,
            "last_used_at": None,
            "instance": "binds on first use" if bind_instance else "any",
        }
        self.app_keys.append(made)
        return {"key": f"ahk_app_{made['id']}", "id": made["id"]}

    def keys(self, api_key: str) -> list[dict]:
        assert api_key == self.key
        return [dict(k) for k in self.app_keys]

    def revoke_key(self, api_key: str, key_id: str) -> None:
        for k in self.app_keys:
            if str(k["id"]) == str(key_id):
                k["revoked"] = True

    def use_key(self, key_id, at: str = "2026-11-10T12:00:00+00:00") -> None:
        for k in self.app_keys:
            if str(k["id"]) == str(key_id):
                k["last_used_at"] = at

    def test_connection(self, api_key: str, kind: str) -> tuple[bool, str]:
        url = self.connections[kind]["url"]
        return (url in self.reachable, "connected" if url in self.reachable else "unreachable")

    members: list[dict] = field(default_factory=list)
    password_links: list[str] = field(default_factory=list)

    # The hub's shared folders (OrcaSlicer storage, step 3), as GET /api/platform/shares lists them; an
    # InstallerError here is what the manager gets when the hub cannot be asked.
    share_list: list[dict] = field(default_factory=list)
    shares_error: str | None = None
    shares_calls: int = 0
    forgotten: list[str] = field(default_factory=list)

    def shares(self, api_key: str) -> list[dict]:
        assert api_key == self.key
        self.shares_calls += 1
        if self.shares_error:
            raise InstallerError(self.shares_error, "GET /api/platform/shares: ConnectError")
        return [dict(s) for s in self.share_list]

    def forget_share(self, api_key: str, slug: str) -> None:
        assert api_key == self.key
        if self.shares_error:
            raise InstallerError(self.shares_error, "DELETE /api/platform/shares: ConnectError")
        self.forgotten.append(slug)
        self.share_list = [s for s in self.share_list if s.get("slug") != slug]

    def backup_notice(self, api_key: str, ok: bool, title: str, message: str) -> None:
        assert api_key == self.key
        if self.deaf:
            raise InstallerError("HUB_UNREACHABLE", "POST /api/setup/v1/backups: ConnectError")
        self.backup_notices.append((ok, title, message))

    def update_notice(
        self, api_key: str, part: str, version: str, title: str, message: str, ready: bool
    ) -> None:
        assert api_key == self.key
        assert title and message
        self.notices.append((part, version, ready))

    def password_link(self, api_key: str, email: str) -> dict:
        assert api_key == self.key
        self.password_links.append(email)
        n = len(self.password_links)
        return {"link": f"https://hub.example/account/password/fake-one-time-{n}", "expires_in_minutes": 30,
                "user": "owner"}  # fmt: skip

    def team_members(self, api_key: str) -> list[dict]:
        assert api_key == self.key
        return list(self.members)

    # Reachability checks: a test marks a token as arriving with hit().
    reach: dict[str, dict] = field(default_factory=dict)
    reach_counter: int = 0

    def reach_new(self, api_key: str) -> dict[str, str]:
        assert api_key == self.key
        self.reach_counter += 1
        token = f"reach-token-{self.reach_counter:04d}-abcdefghijklmnop"
        self.reach[token] = {"seen": False, "via_proxy": None}
        return {
            "token": token,
            "path": f"/api/setup/v1/reach/{token}",
            "expires_at": "2026-11-09T12:30:00+00:00",
        }

    def hit(self, token: str, via_proxy: bool = True) -> None:
        self.reach[token] = {"seen": True, "via_proxy": via_proxy}

    def reach_status(self, api_key: str, token: str) -> dict:
        if token not in self.reach:
            return {"seen": False, "expired": True, "via_proxy": None}
        return {**self.reach[token], "expired": False}


@dataclass
class FakeLldap:
    """LLDAP's API as the manager uses it: groups, users, memberships and passwords, made only when "
    "missing."""

    up_after: int = 0
    ready_calls: int = 0
    admin: tuple[str, str] | None = None
    groups: dict[str, set[str]] = field(
        default_factory=lambda: {
            "lldap_admin": {"admin"},
            "lldap_strict_readonly": set(),
            "lldap_password_manager": set(),
        }
    )
    users: dict[str, str] = field(default_factory=lambda: {"admin": "admin@lldap.local"})
    passwords: dict[str, str] = field(default_factory=dict)
    changes: list[str] = field(default_factory=list)

    def client(self, url, ldap_url, base_dn, admin, password) -> "FakeLldap":
        assert url == comp.lldap_url()
        self.admin = (admin, password)
        return self

    def close(self) -> None:
        pass

    def ready(self) -> None:
        self.ready_calls += 1
        if self.ready_calls <= self.up_after:
            raise InstallerError("AUTH_DIRECTORY_UNREACHABLE", "ConnectError")

    def ensure_group(self, name):
        if name in self.groups:
            return 1, False
        self.groups[name] = set()
        self.changes.append(f"group {name}")
        return 1, True

    def ensure_user(self, uid, email, name):
        if self.users.get(uid) == email:
            return False
        self.users[uid] = email
        self.changes.append(f"user {uid}")
        return True

    def ensure_member(self, uid, group):
        if uid in self.groups.setdefault(group, set()):
            return False
        self.groups[group].add(uid)
        self.changes.append(f"{uid} in {group}")
        return True

    # Reading people, as the manager's OrcaSlicer desktops do (V2-ORCA-09).
    names: dict[str, str] = field(default_factory=dict)

    def user(self, uid):
        if uid not in self.users:
            return None
        groups = [{"displayName": g} for g, members in sorted(self.groups.items()) if uid in members]
        return {
            "id": uid,
            "email": self.users[uid],
            "displayName": self.names.get(uid, uid),
            "groups": groups,
        }

    def people(self):
        return {uid: self.names.get(uid, uid) for uid in self.users}

    def ensure_password(self, uid, password):
        if self.passwords.get(uid) == password:
            return False
        self.passwords[uid] = password
        self.changes.append(f"password {uid}")
        return True


def _record_seeds(driver: FakeDriver) -> None:
    """Keep each seed container's spec: the runner removes the container once it has written its files."""
    if hasattr(driver, "seed_specs"):
        return
    driver.seed_specs = []  # type: ignore[attr-defined]
    create = driver.create_container

    def recording(spec):
        if spec.name.endswith("-seed"):
            driver.seed_specs.append(spec)  # type: ignore[attr-defined]
        return create(spec)

    driver.create_container = recording  # type: ignore[method-assign]


def seeded(driver: FakeDriver, volume_suffix: str) -> dict[str, str]:
    """The files the last seed container wrote into a component's volume (``seed_volume``), by name. Only
    seeds that replace the volume's files count, not the proxy's starting page (manager.pages)."""
    import base64

    (seed, *_) = [
        s
        for s in reversed(driver.seed_specs)
        if s.name.endswith(f"-{volume_suffix}-seed") and "find /seed -mindepth 1" in s.command[-1]
    ]
    script = seed.command[-1]
    found = re.findall(r"echo (\S+) \| base64 -d > /seed/(\S+)", script)
    return {name: base64.b64decode(data).decode() for data, name in found}


def _behaviour(spec, driver):
    # One-shot helpers run to completion; everything else runs until stopped.
    return (0, "") if spec.name.endswith(("-seed", "-orcaslicer-desk-copy")) else None


def all_images_present() -> FakeDriver:
    driver = FakeDriver(
        images=[
            comp.HUB_IMAGE,
            comp.POSTGRES_IMAGE,
            comp.SPOOLMAN_IMAGE,
            comp.CADDY_IMAGE,
            comp.AUTHELIA_IMAGE,
            comp.LLDAP_IMAGE,
        ],
        behaviour=_behaviour,
    )
    return driver


def make_installer(
    tmp_path: Path,
    driver: FakeDriver | None = None,
    hub: FakeHub | None = None,
    pg: FakePostgres | None = None,
    http_status: int = 200,
    auth: "FakeLldap | None" = None,
    compose_version: str | None = "2.29.7",
    free_gb: float = 120,
    license_accepted: bool = True,
) -> tuple[Installer, FakeDriver, FakeHub, FakePostgres]:
    driver = driver or all_images_present()
    _record_seeds(driver)
    hub = hub or FakeHub()
    pg = pg or FakePostgres()
    settings = Settings(
        bind="127.0.0.1",
        port=18367,
        data_dir=tmp_path / "data",
        compose_version=compose_version,
        self_container=None,
        resume_apply=False,
    )
    settings.data_dir.mkdir(parents=True, exist_ok=True)

    def ctx(installer: Installer) -> StepContext:
        return StepContext(
            data_dir=settings.data_dir,
            secrets=installer.store.load_secrets(),
            pg=pg.connect,
            clock=lambda: FIXED_TIME,
        )

    install_simulation(driver, pg)

    def apply_pg(**kwargs):
        # The stack's Postgres answers once its container runs, its superuser with the password it was started
        # with; the manager makes the other roles and databases in it.
        if kwargs["host"] == comp.POSTGRES_HOST:
            running = [
                c for c in driver.containers.values() if c.running and kwargs["host"] in c.spec.aliases
            ]
            if not running:
                raise InstallerError("DB_UNREACHABLE", f"{kwargs['host']}: no such host")
            env = running[0].spec.env_dict()
            if env["POSTGRES_USER"] not in pg.roles or pg.roles[env["POSTGRES_USER"]][1]:
                pg.roles[env["POSTGRES_USER"]] = (env["POSTGRES_PASSWORD"], True)
            pg.databases.setdefault(env["POSTGRES_DB"], env["POSTGRES_USER"])
        return pg.connect(**kwargs)

    installer = Installer(
        settings,
        driver_factory=lambda: driver,
        name_taken=lambda name: False,  # no DNS in unit tests
        hub=hub,  # type: ignore[arg-type]
        step_context=ctx,
        apply_overrides={
            "pg": apply_pg,
            "http_get": lambda url: http_status,
            "https_get": lambda url: http_status,
            "directory_client": (auth or FakeLldap()).client,
            "logs": lambda name: "",
            "acme_root": lambda server: "-----BEGIN CERTIFICATE-----\ntest\n-----END CERTIFICATE-----\n",
            "sleep": lambda s: None,
            "wait_seconds": 6,
            "name_resolves": None,  # no DNS in unit tests; test_v1_proxy checks it on its own
            "clock": lambda: FIXED_TIME,
        },
        preflight_overrides={"free_bytes": lambda path: int(free_gb * 1000**3), "clock": lambda: FIXED_TIME},
    )
    # Acceptances go to a stand-in record service whose receipts the installer trusts (B19).
    from tests.support.records import attach

    attach(installer)
    if license_accepted:
        # Most tests are about what comes after the license agreement (B9); test_v1_license is about it.
        installer.accept_license(lic.LICENSE_VERSION, "test")
    with_login(installer)
    return installer, driver, hub, pg


# The person's own login, as they would fill it in before installing (V2-OWNER-01).
LOGIN = {
    "username": "ada",
    "name": "Ada Lovelace",
    "email": "ada@workshop.example",
    "password": "a-long-test-password",
    "password_again": "a-long-test-password",
}


def with_login(installer: Installer, login: dict[str, str] | None = None) -> Installer:
    """Tests that are not about the steps asked before the install get them done as a person would, just
    before the install starts: the login (LOGIN), and backups left for later. A test about either does it
    itself first, and is left alone."""
    if getattr(installer, "_with_login", False):
        return installer
    from manager import interview as iv

    real = installer.start_apply

    def start_apply(*args, **kwargs):
        state = installer.load()
        if state.stage is iv.Stage.STEPS:
            steps = iv.required_steps(state)
            if "owner.account" in steps and "owner.account" not in state.verifications:
                installer.verify_step("owner.account", dict(login or LOGIN))
            if "backup.setup" in steps and "backup.setup" not in state.verifications:
                installer.defer_step("backup.setup")
        return real(*args, **kwargs)

    installer.start_apply = start_apply  # type: ignore[method-assign]
    installer._with_login = True  # type: ignore[attr-defined]  # noqa: SLF001
    return installer

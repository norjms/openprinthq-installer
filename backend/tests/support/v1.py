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
    connections: list[tuple[str, str]] = field(default_factory=list)
    statements: list[str] = field(default_factory=list)
    # Databases a restore loaded, in order.
    restored: list[str] = field(default_factory=list)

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

    def run(self, sql: str, **params):
        s = self.server
        s.statements.append(sql)
        superuser = s.roles[self.user][1]
        if sql == "SELECT 1":
            return [[1]]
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

    def initialize(self, token: str, farm: str, team_name: str) -> SetupResult:
        self.initialize_calls += 1
        if self.complete:
            raise InstallerError("HUB_SETUP_ALREADY_DONE")
        self.complete, self.farm = True, farm
        return SetupResult(api_key=self.key, team_name=team_name, farm=farm)

    def set_connection(
        self, api_key: str, kind: str, config: dict[str, str], secrets: dict[str, str] | None = None
    ) -> None:
        assert api_key == self.key
        other = {"legacy_farm": "openprinthq", "openprinthq": "legacy_farm"}.get(kind)
        if other and self.farm == other:
            raise InstallerError("HUB_CONNECTION_REFUSED", f"{kind}: one installation runs exactly one farm")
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
class FakeAuthentik:
    """Authentik's API as the installer uses it: groups, the provider and application, and group members."""

    up_after: int = 0
    ready_calls: int = 0
    token: str | None = None
    base_url: str | None = None
    groups: dict[str, set[str]] = field(default_factory=dict)
    provider: dict | None = None
    configured: int = 0
    password_flow: bool = False
    links: int = 0
    forward_auth: dict = field(default_factory=dict)

    def client(self, base_url: str, token: str) -> "FakeAuthentik":
        self.base_url, self.token = base_url, token
        return self

    def close(self) -> None:
        pass

    def ready(self) -> None:
        self.ready_calls += 1
        if self.ready_calls <= self.up_after:
            raise InstallerError("AUTH_UNREACHABLE", "ConnectError")

    def configure(self, hub_hostname: str, client_id: str, client_secret: str) -> list[str]:
        self.configured += 1
        for name in ("hub-admins", "hub-users"):
            self.groups.setdefault(name, set())
        wanted = {
            "callback": f"https://{hub_hostname}/auth/callback",
            "client_id": client_id,
            "secret": client_secret,
        }
        changes = [] if self.provider == wanted else ["provider"]
        self.provider = wanted
        return changes

    def add_to_group(self, username: str, group: str) -> None:
        self.groups.setdefault(group, set()).add(username)

    def configure_forward_auth(
        self, name, slug, external_host, groups, public_url, launch_url=None
    ) -> list[str]:
        for group in groups:
            self.groups.setdefault(group, set())
        wanted = {
            "name": name,
            "slug": slug,
            "external_host": external_host,
            "authentik_host": public_url,
            "launch_url": launch_url,
        }
        changes = [] if self.forward_auth.get(slug) == wanted else [f"{name} forward-auth"]
        self.forward_auth[slug] = wanted
        return changes

    def ensure_password_flow(self) -> list[str]:
        changes = [] if self.password_flow else ["password flow"]
        self.password_flow = True
        return changes

    def password_link(self, username: str, public_url: str, minutes: int) -> str:
        assert self.password_flow, "the password flow has to exist before a link into it"
        self.links += 1
        return (
            f"{public_url}/if/flow/artisanhub-set-password/?flow_token=fake-one-time-{self.links}-{username}"
        )


@dataclass
class FakeNPMplus:
    """The managed proxy's admin API: certificates and proxy hosts, found by name and changed in place."""

    up_after: int = 0
    acme_fails: bool = False
    acme_requests: list = field(default_factory=list)
    ready_calls: int = 0
    sign_ins: int = 0
    credentials: tuple[str, str] | None = None
    certificates: dict[int, dict] = field(default_factory=dict)
    hosts: dict[int, dict] = field(default_factory=dict)
    changes: list[str] = field(default_factory=list)

    def client(self, host: str, email: str, password: str) -> "FakeNPMplus":
        assert host == comp.NPMPLUS_HOST
        self.credentials = (email, password)
        return self

    def close(self) -> None:
        pass

    def ready(self) -> None:
        self.ready_calls += 1
        if self.ready_calls <= self.up_after:
            raise InstallerError("PROXY_ADMIN_UNREACHABLE", "GET /: ConnectError")

    def sign_in(self) -> None:
        self.sign_ins += 1

    def custom_certificate(self, nice_name, names, cert_pem, key_pem) -> int:
        for cid, cert in self.certificates.items():
            if cert["nice_name"] == nice_name:
                if cert["cert"] != cert_pem:
                    cert.update(cert=cert_pem, key=key_pem)
                    self.changes.append(f"upload {cid}")
                return cid
        cid = len(self.certificates) + 1
        self.certificates[cid] = {
            "provider": "other",
            "nice_name": nice_name,
            "names": names,
            "cert": cert_pem,
            "key": key_pem,
        }
        self.changes.append(f"certificate {cid}")
        return cid

    def acme_certificate(self, names, dns=None) -> int:
        self.acme_requests.append((list(names), dns))
        if self.acme_fails:
            raise InstallerError("PROXY_ACME_FAILED", "Some challenges have failed.")
        for cid, cert in self.certificates.items():
            if cert["provider"] == "letsencrypt" and cert["names"] == names:
                return cid
        cid = len(self.certificates) + 1
        self.certificates[cid] = {"provider": "letsencrypt", "names": names}
        self.changes.append(f"acme {cid}")
        return cid

    def proxy_host(self, names, forward_host, forward_port, certificate_id, locations=None) -> int:
        body = {"forward": (forward_host, forward_port), "certificate_id": certificate_id}
        if locations:
            body["locations"] = [tuple(loc) for loc in locations]
        for hid, host in self.hosts.items():
            if host["names"] == names:
                if host["body"] != body:
                    host["body"] = body
                    self.changes.append(f"update host {hid}")
                return hid
        hid = len(self.hosts) + 1
        self.hosts[hid] = {"names": names, "body": body}
        self.changes.append(f"host {hid}")
        return hid


def _behaviour(spec, driver):
    # One-shot helpers run to completion; everything else runs until stopped.
    return (0, "") if spec.name.endswith("-seed") else None


def all_images_present() -> FakeDriver:
    driver = FakeDriver(
        images=[
            comp.HUB_IMAGE,
            comp.POSTGRES_IMAGE,
            comp.SPOOLMAN_IMAGE,
            comp.NPMPLUS_IMAGE,
            comp.AUTHENTIK_IMAGE,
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
    proxy: "FakeNPMplus | None" = None,
    auth: "FakeAuthentik | None" = None,
    compose_version: str | None = "2.29.7",
    free_gb: float = 120,
    license_accepted: bool = True,
) -> tuple[Installer, FakeDriver, FakeHub, FakePostgres]:
    driver = driver or all_images_present()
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
        # A database the installer runs answers once its container runs, with the password it was started
        # with: the hub's, and during a restore Authentik's.
        if kwargs["host"] in (comp.POSTGRES_HOST, "authentik-db"):
            running = [
                c for c in driver.containers.values() if c.running and kwargs["host"] in c.spec.aliases
            ]
            if not running:
                raise InstallerError("DB_UNREACHABLE", f"{kwargs['host']}: no such host")
            env = running[0].spec.env_dict()
            pg.roles[env["POSTGRES_USER"]] = (env["POSTGRES_PASSWORD"], False)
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
            "proxy_client": (proxy or FakeNPMplus()).client,
            "auth_client": (auth or FakeAuthentik()).client,
            "sleep": lambda s: None,
            "wait_seconds": 6,
            "name_resolves": None,  # no DNS in unit tests; test_v1_proxy checks it on its own
            "clock": lambda: FIXED_TIME,
        },
        preflight_overrides={"free_bytes": lambda path: int(free_gb * 1000**3), "clock": lambda: FIXED_TIME},
    )
    if license_accepted:
        # Most tests are about what comes after the license agreement (B9); test_v1_license is about it.
        installer.accept_license(lic.LICENSE_VERSION, "test")
    return installer, driver, hub, pg

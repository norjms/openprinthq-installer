"""Apply, step by step, with a journal (V1-MGR-05).

The engine makes Docker match a plan. The runner puts that in order for a real install: secrets, images,
the database, Spoolman, the hub, the hub's first setup, then the connections. Each phase is recorded in the
apply journal as it starts and finishes. If the manager restarts partway, the next run skips every phase
already done and carries on from the first that is not, so finished work is never repeated, and the one
thing that cannot be repeated, the hub's one-time setup, is never attempted twice.

A changed plan starts a fresh journal. Each phase is also safe to run again on its own, so a phase that
was cut off in the middle simply runs again.
"""

import hashlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from manager import components as comp
from manager.apply.engine import apply_plan, desired_stack, network_name, own_network_name, prefix
from manager.driver.base import COMPONENT_LABEL, INSTALL_LABEL, Driver
from manager.errors import InstallerError
from manager.hubclient import HubClient
from manager.plan import Mode, Plan, dump_plan
from manager.secrets import SecretStore

log = logging.getLogger("manager.apply")

PHASES: tuple[tuple[str, str], ...] = (
    ("secrets", "Generate passwords and keys"),
    ("images", "Download the components"),
    ("network", "Create the private network"),
    ("database", "Start the database"),
    ("spoolman", "Start Spoolman"),
    ("auth", "Start the directory of logins (LLDAP) and set up the owner's"),
    ("auth_config", "Start Authelia, the hub's sign-in"),
    ("openprinthq", "Start OpenPrintHQ Farm and set up its owner"),
    ("link", "Start OpenPrintHQ Link for printers on other networks"),
    ("orcaslicer", "Start the desktop apps in the browser"),
    ("hub", "Start the hub and wait for it to be ready"),
    ("hub_setup", "Set up the hub: workspace, print farm and installer key"),
    ("models", "Start the model library and wait for it to be ready"),
    ("laser", "Start Laser Crafting's tools (OpenPrintHQ Laser)"),
    ("connections", "Connect the hub to the other components"),
    ("dns", "Create the DNS records at Cloudflare"),
    ("proxy", "Start the reverse proxy (Caddy) with the installation's names"),
    ("proxy_host", "Check each name through the proxy, with its certificate"),
    ("store", "Set up the store and connect it to the hub"),
    ("tunnel", "Connect the store through Cloudflare Tunnel"),
)


def plan_digest(plan: Plan) -> str:
    return hashlib.sha256(dump_plan(plan).encode()).hexdigest()[:16]


def new_journal(plan: Plan) -> dict[str, Any]:
    return {
        "plan_digest": plan_digest(plan),
        "state": "pending",
        "phases": [{"id": pid, "title": title, "status": "pending"} for pid, title in PHASES],
    }


@dataclass
class ApplyEnv:
    driver: Driver
    secrets: SecretStore
    save_secrets: Callable[[SecretStore], None]
    save_journal: Callable[[dict[str, Any]], None]
    hub: HubClient = field(default_factory=lambda: HubClient(comp.hub_url()))
    # The manager's own container, joined to the stack network so it can reach the hub and the database.
    self_container: str | None = None
    # During a restore, loads the database dumps (manager.backups.Restorer); None otherwise.
    restore: Any = None
    pg: Callable[..., Any] | None = None
    http_get: Callable[[str], int] | None = None
    # Reads a component's log, to say why a certificate was refused: container name to text.
    logs: Callable[[str], str] | None = None
    # Runs WP-CLI for the store: (plan, driver) to a runner of scripts (manager.store.wp_cli).
    wp_cli: Callable[[Plan, Any], Any] | None = None
    # Makes the WooCommerce REST client for an existing store: (url, key, secret) to a client.
    woo_client: Callable[[str, str, str], Any] | None = None
    # Opens LLDAP's API as its administrator: (url, ldap url, base dn, admin, password) to a client.
    directory_client: Callable[..., Any] | None = None
    # Fetches the certificate an ACME server presents, when the manager is told not to verify it.
    acme_root: Callable[[str], str] | None = None
    # Opens OpenPrintHQ's control-plane: (base url, gateway secret, email) to a client.
    ophq_client: Callable[[str, str, str], Any] | None = None
    # Requests the hub's public address through the proxy, from inside the stack: url to status code.
    https_get: Callable[[str], int] | None = None
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    # Seconds from a fixed point, for how long a wait has really taken (B20).
    monotonic: Callable[[], float] = time.monotonic
    wait_seconds: float = 180
    poll_seconds: float = 2
    # How far the running phase is, as a fraction and a line saying what it is doing (B10). run_apply sets
    # it for each phase; it keeps the journal's phase up to date.
    # A wait also passes ``wait``, what it waits for and the seconds so far and allowed, so the screen can
    # count the seconds itself between reports (B20).
    report: Callable[..., None] = lambda fraction, detail, wait=None: None
    # Whether a name resolves, asked before a public certificate is requested from Let's Encrypt, which
    # cannot check a name without a DNS record and counts every failed try against its limits (B11). None
    # skips the check, as for a test's own ACME server.
    name_resolves: Callable[[str], bool] | None = None
    # Cloudflare's API, (token) to a client, and this network's public address (manager.cloudflare).
    cloudflare: Callable[[str], Any] | None = None
    public_ip: Callable[[], str] | None = None
    # This machine's address on its network, which the range of people's desktop networks must not overlap.
    host_address: str = ""


def _now(env: ApplyEnv) -> str:
    return env.clock().isoformat()


def _wait(env: ApplyEnv, what: str, check: Callable[[], None]) -> None:
    """Retry ``check`` until it stops raising, or fail with SERVICE_NOT_READY carrying the last reason."""
    deadline = env.wait_seconds
    started = env.monotonic()
    slept = 0.0
    while True:
        try:
            check()
            return
        except InstallerError as exc:
            # The time a wait has taken is read from a clock, so the checks' own time counts too (B20). The
            # sleeps are the least it can be, which keeps a test's sleep that returns at once finite.
            waited = max(env.monotonic() - started, slept)
            if waited >= deadline:
                raise InstallerError("SERVICE_NOT_READY", f"{what}: {exc.code} {exc.detail}") from None
        # The bar moves through the time allowed, which is the most it can take (B10).
        env.report(
            min(waited / deadline, 1.0) if deadline else 0.0,
            _waiting(what, waited, deadline),
            wait={"what": what, "waited": round(waited, 1), "limit": deadline},
        )
        env.sleep(env.poll_seconds)
        slept += env.poll_seconds


def _waiting(what: str, waited: float, deadline: float) -> str:
    return f"Waiting for {what} to be ready: {int(waited)} s so far, up to {int(deadline)} s"


def _short(image: str) -> str:
    """An image's name without its registry, owner or digest: what a person recognises."""
    return image.split("@", 1)[0].rsplit("/", 1)[-1]


def _mb(n: int) -> str:
    return f"{n / 1_000_000:.0f} MB"


def _http_status(url: str) -> int:
    import httpx

    try:
        with httpx.Client(timeout=5) as client:
            return client.get(url).status_code
    except httpx.HTTPError:
        return 0


def _mode(plan: Plan, name: str) -> Mode | None:
    component = plan.components.get(name)
    return component.mode if component else None


# Phases. Each takes the plan and the environment and is safe to run more than once.


def _secrets(plan: Plan, env: ApplyEnv) -> None:
    changed = bool(comp.ensure_generated_secrets(plan, env.secrets))
    if comp.proxy_mode(plan) is Mode.MANAGED and comp.proxy_option(plan, "tls") == "lan":
        # Made here, before the hub starts, because the hub is told to trust the authority (V1-PROXY-05).
        from manager import tls

        changed = tls.ensure_lan_certificates(plan, env.secrets) or changed
    if changed:
        env.save_secrets(env.secrets)


def _images(plan: Plan, env: ApplyEnv) -> None:
    wanted = {c.image for c in desired_stack(plan, comp.CATALOGUE, env.secrets).containers}
    if comp.per_person(plan):
        # People's desktops are started later, by the manager, on their first visit: their image is here by
        # then, so nobody waits for a download (V2-ORCA-09).
        wanted.add(comp.orcaslicer_desktop_image(plan))
    for app in comp.installed_apps(plan):
        # Likewise every other desktop app with a desktop per person (manager.desktop_apps).
        if app.id != "orcaslicer" and comp.app_per_person(plan, app.id):
            wanted.add(comp.app_image(plan, app.id))
    wanted = sorted(wanted)
    missing = [image for image in wanted if not env.driver.image_present(image)]
    count = len(missing)
    for n, image in enumerate(missing):
        name = f"{_short(image)}, {n + 1} of {count}"
        env.report(n / count, f"Downloading {name}")

        def progress(done: int, total: int, n: int = n, name: str = name) -> None:
            part = min(done / total, 1.0) if total else 0.0
            env.report((n + part) / count, f"Downloading {name}: {_mb(done)} of {_mb(total)}")

        env.driver.pull(image, progress)


def _network(plan: Plan, env: ApplyEnv) -> None:
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset())
    # A component that was managed and is now connected or skipped loses its containers here. Its
    # volumes are data and stay until an explicit teardown removes them.
    managed = set(plan.managed())
    for container in env.driver.list_containers({INSTALL_LABEL: plan.install_id}):
        component = container.labels.get(COMPONENT_LABEL)
        if component and component not in managed:
            env.driver.remove(container.name)
    join_network(plan, env)
    record_app_subnets(plan, env)
    record_desktop_subnet(plan, env)


def record_desktop_pool(plan: Plan, env: ApplyEnv) -> None:
    """The range people's desktop networks come out of, for the proxy to refuse (V2-ORCA-09)."""
    from manager import desktops

    if desktops.record_pool(plan, env.driver, env.secrets, env.host_address):
        env.save_secrets(env.secrets)
    for app in comp.APP_CATALOG.values():
        if app.id == "orcaslicer":
            continue
        if desktops.record_pool(plan, env.driver, env.secrets, env.host_address, app):
            env.save_secrets(env.secrets)


def record_app_subnets(plan: Plan, env: ApplyEnv) -> None:
    """Every other desktop app's network's subnet, as OrcaSlicer's below: the proxy refuses it everything."""
    for app in comp.APP_CATALOG.values():
        if app.id == "orcaslicer":
            continue
        if comp.app_mode(plan, app.id) is not Mode.MANAGED:
            if env.secrets.has(app.subnet_ref):
                env.secrets.discard(app.subnet_ref)
                env.save_secrets(env.secrets)
            continue
        name = own_network_name(plan, app.network)
        found = next(
            (n for n in env.driver.list_networks({INSTALL_LABEL: plan.install_id}) if n.name == name), None
        )
        if found is None or not found.subnet:
            raise InstallerError("ORCASLICER_NETWORK_UNREADABLE", name)
        if comp.app_subnet(env.secrets, app) != found.subnet:
            env.secrets.put(app.subnet_ref, found.subnet)
            env.save_secrets(env.secrets)


def record_desktop_subnet(plan: Plan, env: ApplyEnv) -> None:
    """The OrcaSlicer desktop's network's subnet, for the proxy's configuration, which refuses that network
    everything but the farm's print host (V2-ORCA-06). Recorded again at every apply: a restore, or a network
    made again, can give it another."""
    if comp.orcaslicer_mode(plan) is not Mode.MANAGED:
        if env.secrets.has(comp.ORCASLICER_SUBNET):
            env.secrets.discard(comp.ORCASLICER_SUBNET)
            env.save_secrets(env.secrets)
        record_desktop_pool(plan, env)
        return
    name = own_network_name(plan, comp.ORCASLICER_NETWORK)
    found = next(
        (n for n in env.driver.list_networks({INSTALL_LABEL: plan.install_id}) if n.name == name), None
    )
    if found is None or not found.subnet:
        raise InstallerError("ORCASLICER_NETWORK_UNREADABLE", name)
    if comp.orcaslicer_subnet(env.secrets) != found.subnet:
        env.secrets.put(comp.ORCASLICER_SUBNET, found.subnet)
        env.save_secrets(env.secrets)
    record_desktop_pool(plan, env)


def join_network(plan: Plan, env: ApplyEnv) -> None:
    if not env.self_container:
        return
    me = env.driver.inspect(env.self_container)
    network = network_name(plan)
    if me is not None and network not in me.networks:
        # Under a name of its own, which the proxy sends /manage to (B45).
        env.driver.connect(network, env.self_container, (comp.MANAGER_ALIAS,))


def _connector(env: ApplyEnv) -> Callable[..., Any]:
    if env.pg is not None:
        return env.pg
    from manager.pg import connect

    return connect


def _ident(name: str) -> str:
    return '"' + name.replace('"', "") + '"'


def ensure_databases(plan: Plan, env: ApplyEnv) -> None:
    """Each component's database and role in the stack's Postgres, as its superuser. A role's password is set
    every time, so it always matches the secret store; a database is only made when missing."""
    connect = _connector(env)
    admin = connect(
        host=comp.POSTGRES_HOST, port=5432, user=comp.POSTGRES_ADMIN,
        password=env.secrets.get(comp.DATABASE_ADMIN_PASSWORD), database="postgres", timeout=5,
    )  # fmt: skip
    try:
        for database, role, ref in comp.stack_databases(plan):
            password = env.secrets.get(ref).replace("'", "''")
            exists = admin.run("SELECT 1 FROM pg_roles WHERE rolname = :name", name=role)
            verb = "ALTER" if exists else "CREATE"
            admin.run(f"{verb} ROLE {_ident(role)} WITH LOGIN PASSWORD '{password}'")
            if not admin.run("SELECT 1 FROM pg_database WHERE datname = :name", name=database):
                admin.run(f"CREATE DATABASE {_ident(database)} OWNER {_ident(role)}")
    finally:
        admin.close()


def _database(plan: Plan, env: ApplyEnv) -> None:
    """The stack's one Postgres (round 29), with a database for each component that needs one; then the hub's
    database, the managed one or the user's own, answering."""
    apply_plan(
        plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({comp.postgres_component(plan)})
    )
    connect = _connector(env)

    def admin_ready() -> None:
        conn = connect(
            host=comp.POSTGRES_HOST, port=5432, user=comp.POSTGRES_ADMIN,
            password=env.secrets.get(comp.DATABASE_ADMIN_PASSWORD), database="postgres", timeout=5,
        )  # fmt: skip
        try:
            conn.run("SELECT 1")
        finally:
            conn.close()

    _wait(env, "database", admin_ready)
    ensure_databases(plan, env)
    if _mode(plan, "database") is Mode.MANAGED:
        host, port, user, database = comp.POSTGRES_HOST, 5432, comp.MANAGED_DB_USER, comp.MANAGED_DB_NAME
    else:
        from urllib.parse import urlsplit

        parts = urlsplit(plan.components["database"].url or "")
        host, port = parts.hostname or "", parts.port or 5432
        user, database = parts.username or "", parts.path.lstrip("/")
    password = env.secrets.get(comp.DATABASE_PASSWORD)

    def ready() -> None:
        conn = connect(host=host, port=port, user=user, password=password, database=database, timeout=5)
        try:
            conn.run("SELECT 1")
        finally:
            conn.close()

    _wait(env, "the hub's database", ready)
    if env.restore is not None:
        # The dumps go in before anything that uses them first starts, so each finds its data rather than
        # creating it.
        env.restore.databases(plan, env)


def _spoolman(plan: Plan, env: ApplyEnv) -> None:
    if _mode(plan, "spoolman") is not Mode.MANAGED:
        return
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"spoolman"}))
    get = env.http_get or _http_status
    url = f"{comp.spoolman_url(plan)}/api/v1/info"

    def ready() -> None:
        status = get(url)
        if status != 200:
            raise InstallerError("SPOOL_UNREACHABLE", f"{url} answered {status}")

    _wait(env, "Spoolman", ready)


def _hub(plan: Plan, env: ApplyEnv) -> None:
    if env.restore is not None:
        env.restore.models(plan, env)
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"hub"}))
    _wait(env, "hub", lambda: env.hub.health())


def _hub_setup(plan: Plan, env: ApplyEnv) -> None:
    status = env.hub.setup_status()
    if status.complete:
        if status.farm and status.farm != plan.farm.value:
            raise InstallerError(
                "FARM_LOCKED", f"the hub runs {status.farm}; the plan says {plan.farm.value}"
            )
        if not env.secrets.has(comp.HUB_API_KEY):
            raise InstallerError("HUB_SETUP_KEY_LOST")
        _hub_crafts(plan, env)
        _hub_apps(plan, env)
        return
    result = env.hub.initialize(
        env.secrets.get(comp.HUB_SETUP_TOKEN),
        plan.farm.value,
        plan.workspace_name or "My workshop",
        comp.crafts(plan),
    )
    # Saved before anything else happens: the hub shows this key once.
    env.secrets.put(comp.HUB_API_KEY, result.api_key)
    env.save_secrets(env.secrets)
    _hub_apps(plan, env)


def _hub_apps(plan: Plan, env: ApplyEnv) -> None:
    """The desktop apps the plan installs, told to the hub at every apply, the list replacing the one before
    (V2-APPS-05): the hub lists each in its craft's sidebar group and gives it per person on People."""
    apps = [
        {
            "id": a.id,
            "title": a.title,
            "craft": a.craft,
            "path": a.path,
            "experimental": a.experimental,
            # Whether everyone uses one desktop: the hub says so on the app's page, and which apps open the
            # shared folders.
            "shared": not comp.app_per_person(plan, a.id),
        }
        for a in comp.installed_apps(plan)
    ]
    env.hub.set_apps(env.secrets.get(comp.HUB_API_KEY), apps)


def _hub_crafts(plan: Plan, env: ApplyEnv) -> None:
    """On a hub set up before, turn on the crafts the plan has that the hub has not (V2-CRAFT-02). Only ever
    on: a craft the owner turned off in the hub's Settings stays off until the plan adds it again, and one
    turned on there stays on."""
    wanted = comp.crafts(plan)
    if not wanted:
        return
    key = env.secrets.get(comp.HUB_API_KEY)
    on = env.hub.crafts(key)
    if set(wanted) <= set(on):
        return
    env.hub.set_crafts(key, [c for c in comp.CRAFTS if c in on or c in wanted])


def _tested(env: ApplyEnv, key: str, kind: str) -> None:
    def passes() -> None:
        ok, message = env.hub.test_connection(key, kind)
        if not ok:
            raise InstallerError("HUB_CONNECTION_TEST_FAILED", f"{kind}: {message}")

    _wait(env, f"{kind} connection test", passes)


def _connections(plan: Plan, env: ApplyEnv) -> None:
    key = env.secrets.get(comp.HUB_API_KEY)

    def tested(kind: str) -> None:
        _tested(env, key, kind)

    url = comp.spoolman_url(plan)
    if url is not None:
        env.hub.set_connection(key, "spoolman", {"url": url})
        tested("spoolman")
    if comp.ophq_mode(plan) is Mode.MANAGED:
        # The hub reaches the farm's router on the stack network with its key, and sends people to the
        # farm's path of its own name (decision 129). It is this installation's farm (decision 121).
        env.hub.set_connection(
            key,
            "openprinthq",
            {
                "url": comp.ophq_internal_url(),
                "public_url": comp.ophq_public_url(plan),
                "use_as_farm": True,
            },
            secrets={"api_key": env.secrets.get(comp.OPHQ_API_KEY)},
        )
        tested("openprinthq")


def seed_volume(plan: Plan, env: ApplyEnv, volume_suffix: str, target: str, command: tuple[str, ...]) -> None:
    """Run ``command`` in a short-lived container with a component's volume at ``target``, before the
    component first starts: files a service reads at start, such as a configuration."""
    from manager.driver.base import ContainerSpec, Mount, install_labels
    from manager.preflight import PROBE_IMAGE

    labels = install_labels(plan.install_id)
    volume = f"ahi-{plan.install_id}-{volume_suffix}"
    name = f"ahi-{plan.install_id}-{volume_suffix}-seed"
    env.driver.create_volume(volume, labels)
    if not env.driver.image_present(PROBE_IMAGE):
        env.driver.pull(PROBE_IMAGE)
    if env.driver.inspect(name) is not None:
        env.driver.remove(name)
    env.driver.create_container(
        ContainerSpec(
            name=name,
            image=PROBE_IMAGE,
            command=command,
            mounts=(Mount(volume=volume, target=target),),
            labels=tuple(labels.items()),
            restart="no",
        )
    )
    env.driver.start(name)
    code = env.driver.wait(name, timeout=60)
    env.driver.remove(name)
    if code != 0:
        raise InstallerError("DRIVER_OPERATION_FAILED", f"preparing {volume_suffix} exited {code}")


def _proxy(plan: Plan, env: ApplyEnv) -> None:
    """Caddy, with its configuration written from the plan (round 29). A name proven over HTTP is checked in
    DNS first, since Let's Encrypt cannot check a name without a record and counts every failed try (B11)."""
    if comp.proxy_mode(plan) is not Mode.MANAGED:
        return
    from manager import caddy, ophq, tls

    for name in comp.acme_names(plan):
        if comp.dns_cloudflare(plan):
            break
        if env.name_resolves is not None and not env.name_resolves(name):
            raise InstallerError("PROXY_NAME_NOT_FOUND", f"{name}: no DNS record (A or AAAA)")
    changed = False
    local = tls.home_names(plan)
    if local:
        # Only the names with no public certificate, such as a tunnelled store beside a public hub: Caddy
        # would otherwise take the hub's name as covered and never ask Let's Encrypt for it.
        changed = tls.ensure_lan_certificates(plan, env.secrets, local) or changed
    server = comp.proxy_option(plan, "acme_server")
    if comp.needs_acme(plan) and server and comp.proxy_option(plan, "acme_server_tls_verify") == "false":
        if not env.secrets.has(caddy.ACME_CA_ROOT):
            env.secrets.put(caddy.ACME_CA_ROOT, (env.acme_root or caddy.presented_root)(server))
            changed = True
    if changed:
        env.save_secrets(env.secrets)
    record_desktop_subnet(plan, env)
    seed_volume(plan, env, "proxy-config", "/seed", ophq.seed_files(caddy.files(plan, env.secrets)))
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"proxy"}))
    if comp.per_person(plan):
        # A proxy made again is on none of the running desktops' networks yet (V2-ORCA-09).
        from manager import desktops

        desktops.join_proxy(plan, env.driver)


def renew_certificate(plan: Plan, env: ApplyEnv) -> None:
    """The proxy's part of an apply alone: it issues the home certificate again in its last 30 days and gives
    it to the proxy (V1-PROXY-09)."""
    _proxy(plan, env)


def _https_status(url: str) -> int:
    import httpx

    try:
        # Not verified here: this only checks the route. The certificate is checked by the steps and tests.
        with httpx.Client(timeout=10, verify=False) as client:  # noqa: S501
            return client.get(url).status_code
    except httpx.HTTPError:
        return 0


def _proxy_host(plan: Plan, env: ApplyEnv) -> None:
    """Every name answers through the proxy with its certificate: the hub's health, Authelia's, and the farm's
    router on to Authelia. Inside the stack the names are aliases of the proxy, so this needs no DNS. Caddy
    gets certificates from an authority on its own; when one refuses, its log says why."""
    if comp.proxy_mode(plan) is not Mode.MANAGED:
        return
    from manager import caddy

    hub_name = plan.hostnames["hub"]
    get = env.https_get or _https_status
    checks = [f"https://{hub_name}/healthz", f"{comp.auth_public_url(plan)}/api/health"]
    if comp.ophq_mode(plan) is Mode.MANAGED:
        # Through the proxy, the farm's router and on to Authelia: the way a person signing in to the farm
        # goes.
        checks.append(f"https://{hub_name}{comp.OPHQ_PATH}/__auth_ping")
    name = f"{prefix(plan)}-proxy-{comp.CADDY_HOST}"

    def routed() -> None:
        for url in checks:
            status = get(url)
            if not 200 <= status < 300:
                failure = caddy.acme_failure((env.logs or (lambda n: env.driver.logs(n, tail=300)))(name))
                if failure and comp.needs_acme(plan):
                    if "rateLimited" in failure:
                        # The authority's own limit: nothing at DNS or port 80 helps until it passes (B44).
                        raise InstallerError("PROXY_ACME_RATE_LIMITED", _retry_after(failure))
                    raise InstallerError("PROXY_ACME_FAILED", failure)
                raise InstallerError("PROXY_NOT_REACHED", f"{url} answered {status}")

    try:
        _wait(env, "proxy route", routed)
    except InstallerError as exc:
        for code in ("PROXY_ACME_RATE_LIMITED", "PROXY_ACME_FAILED"):
            if code in exc.detail:
                raise InstallerError(code, exc.detail.split(code, 1)[1].strip()) from None
        raise


def _retry_after(failure: str) -> str:
    """When the certificate authority says it may be asked again, from its refusal."""
    import re

    found = re.search(r"retry after ([0-9-]+ [0-9:]+ UTC)", failure)
    return f"it may be asked again after {found.group(1)}" if found else failure


def directory_client(secrets: SecretStore, factory: Any = None) -> Any:
    """LLDAP's API, as its administrator, on the stack network."""
    from manager import authelia

    if factory is None:
        from manager.lldap import Lldap as factory  # noqa: N813
    return factory(
        comp.lldap_url(), f"ldap://{comp.LLDAP_HOST}:{comp.LLDAP_LDAP_PORT}", authelia.BASE_DN,
        authelia.LLDAP_ADMIN, secrets.get(comp.LLDAP_ADMIN_PASSWORD),
    )  # fmt: skip


def _auth(plan: Plan, env: ApplyEnv) -> None:
    """LLDAP, then the groups and the accounts in it: the hub's and Authelia's, with their passwords, and the
    person's own login, with the password they chose before the install (V2-OWNER-01). Once the install has
    finished that password is deleted, so a later apply leaves the login's password as it is."""
    from manager import authelia

    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"directory"}))
    client = directory_client(env.secrets, env.directory_client)
    try:
        _wait(env, "LLDAP", client.ready)
        hub = plan.hostnames["hub"]
        groups = [
            authelia.ADMIN_GROUP,
            authelia.USER_GROUP,
            # Made on every apply too; the hub decides who is in it (V2-MANAGE-05).
            authelia.OWNERS_GROUP,
            authelia.OPHQ_OWNER_GROUP,
            authelia.OPHQ_USER_GROUP,
            # Made on every apply, so an installation from before it gets it too (V2-ORCA-05).
            authelia.ORCASLICER_GROUP,
            # Each other installed desktop app's people (manager.desktop_apps).
            *(a.group for a in comp.installed_apps(plan) if a.id != "orcaslicer"),
        ]
        for group in groups:
            client.ensure_group(group)
        client.ensure_user(authelia.HUB_ACCOUNT, f"hub-service@{hub}", "OpenPrintHQ hub")
        client.ensure_member(authelia.HUB_ACCOUNT, "lldap_admin")
        client.ensure_password(authelia.HUB_ACCOUNT, env.secrets.get(comp.HUB_LLDAP_PASSWORD))
        client.ensure_user(authelia.AUTHELIA_ACCOUNT, f"authelia-service@{hub}", "Authelia")
        client.ensure_member(authelia.AUTHELIA_ACCOUNT, "lldap_strict_readonly")
        client.ensure_password(authelia.AUTHELIA_ACCOUNT, env.secrets.get(comp.AUTH_LDAP_PASSWORD))
        owner = comp.owner(plan)
        client.ensure_user(owner, comp.owner_email(plan), comp.owner_name(plan))
        if env.secrets.has(comp.OWNER_PASSWORD):
            client.ensure_password(owner, env.secrets.get(comp.OWNER_PASSWORD))
        owner_groups = [authelia.ADMIN_GROUP, authelia.USER_GROUP]
        if comp.ophq_mode(plan) is Mode.MANAGED:
            owner_groups.append(authelia.OPHQ_OWNER_GROUP)
        for group in owner_groups:
            client.ensure_member(owner, group)
    finally:
        client.close()


def _auth_config(plan: Plan, env: ApplyEnv) -> None:
    """Authelia, with its configuration written from the plan, answering its health check."""
    from manager import authelia, ophq

    seed_volume(
        plan, env, "auth-config", "/seed",
        ophq.seed_files(authelia.files(plan, env.secrets)),
    )  # fmt: skip
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"auth"}))
    get = env.http_get or _http_status
    url = f"{comp.auth_internal_url()}/api/health"

    def ready() -> None:
        status = get(url)
        if status != 200:
            raise InstallerError("AUTH_UNREACHABLE", f"{url} answered {status}")

    _wait(env, "Authelia", ready)


def _openprinthq(plan: Plan, env: ApplyEnv) -> None:
    if comp.ophq_mode(plan) is not Mode.MANAGED:
        return
    from manager import ophq

    seed_volume(
        plan,
        env,
        "openprinthq-router",
        "/seed",
        ophq.seed_files({ophq.ROUTER_TEMPLATE: ophq.router_template(plan)}),
    )
    # The printer catalog the farm's Add a printer lists (B23), loaded or refreshed on every apply.
    from manager import farm_catalog

    farm_catalog.load(_connector(env), env.secrets)
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"openprinthq"}))
    factory = env.ophq_client or ophq.ControlPlane
    control = factory(
        comp.ophq_control_url(), env.secrets.get(comp.OPHQ_GATEWAY_SECRET), comp.ophq_owner_email(plan)
    )
    _wait(env, "OpenPrintHQ Farm", control.ready)
    # The owner's account first, so that is the account OpenPrintHQ makes its owner.
    control.claim_owner()
    _wait(env, "OpenPrintHQ Farm's engine", lambda: _engine_running(control))
    if not env.secrets.has(comp.OPHQ_API_KEY):
        env.secrets.put(comp.OPHQ_API_KEY, control.mint_key())
        env.save_secrets(env.secrets)


def _orcaslicer(plan: Plan, env: ApplyEnv) -> None:
    """The desktop apps: OrcaSlicer (round 30) and the others (manager.desktop_apps). They have nothing to set
    up: the proxy, started later, guards them."""
    scope = frozenset(a.id for a in comp.installed_apps(plan))
    if not scope:
        return
    if comp.orcaslicer_mode(plan) is Mode.MANAGED and not comp.per_person(plan):
        # The farm engine's Bambu slicer certificate, for OrcaSlicer's Bambu Cloud (V2-ORCA-18). A person's
        # own desktop gets it as it starts (manager.desktops).
        from manager import desktops, orca_certs
        from manager.driver.base import install_labels

        volume = desktops.shared_config_volume(plan)
        env.driver.create_volume(volume, install_labels(plan.install_id))
        orca_certs.copy(plan, env.driver, volume)
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=scope)


def _models(plan: Plan, env: ApplyEnv) -> None:
    """The model library (round 34), over the hub's library, which the hub has made by now. It signs people
    in through Authelia itself, so there is nothing to set up but waiting for it to answer."""
    if comp.models_mode(plan) is not Mode.MANAGED:
        return
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"models"}))
    get = env.http_get or _http_status
    url = f"http://{comp.MODELS_HOST}:{comp.MODELS_PORT}{comp.MODELS_PATH}/healthz"

    def ready() -> None:
        status = get(url)
        if status != 200:
            raise InstallerError("MODELS_UNREACHABLE", f"{url} answered {status}")

    _wait(env, "the model library", ready)


def _laser(plan: Plan, env: ApplyEnv) -> None:
    """OpenPrintHQ Laser (crafts, V2-CRAFT-03), when Laser Crafting is chosen: one page with nothing to set
    up. The proxy, started later, asks Authelia before it."""
    if comp.laser_mode(plan) is not Mode.MANAGED:
        return
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"laser"}))
    get = env.http_get or _http_status
    url = f"http://{comp.LASER_HOST}:{comp.LASER_PORT}{comp.LASER_PATH}/healthz"

    def ready() -> None:
        status = get(url)
        if status != 200:
            raise InstallerError("LASER_UNREACHABLE", f"{url} answered {status}")

    _wait(env, "Laser Crafting's tools", ready)


def _link(plan: Plan, env: ApplyEnv) -> None:
    """Link (B33): the Link server, then the farm's routes to it, which the manager keeps from then
    on (manager.link). Sites pair after the install, from the step that makes their code."""
    if comp.link_mode(plan) is not Mode.MANAGED:
        return
    from manager import link

    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"link"}))
    get = env.http_get or _http_status
    url = f"{comp.link_api_url()}/healthz"

    def ready() -> None:
        status = get(url)
        if status != 200:
            raise InstallerError("LINK_UNREACHABLE", f"{url} answered {status}")

    _wait(env, "OpenPrintHQ Link", ready)

    def routed() -> None:
        link.keep_routes(plan, env.driver)
        if not env.driver.address(link.server_container(plan), network_name(plan)):
            raise InstallerError(
                "LINK_UNREACHABLE", "the Link server has no address on the stack network yet"
            )

    _wait(env, "the routes to OpenPrintHQ Link", routed)


def _store(plan: Plan, env: ApplyEnv) -> None:
    """The store the installer runs, set up with WP-CLI and connected to the hub; or an existing WooCommerce,
    given the hub's webhook and connected (V2-STORE-04, V2-STORE-05, V2-STORE-08)."""
    from manager import store

    shop = comp.store_mode(plan)
    if shop not in (Mode.MANAGED, Mode.CONNECT):
        return
    key = env.secrets.get(comp.HUB_API_KEY)
    webhook_secret = env.secrets.get(comp.STORE_WEBHOOK_SECRET)
    if shop is Mode.CONNECT:
        url = store.public_url(plan)
        rest_key, rest_secret = (
            env.secrets.get(comp.STORE_CONNECT_KEY),
            env.secrets.get(comp.STORE_CONNECT_SECRET),
        )
        factory = env.woo_client or (lambda u, k, s: store.Woo(u, k, s, store_http))
        factory(url, rest_key, rest_secret).ensure_webhooks(store.hub_hook_url_public(plan), webhook_secret)
        env.hub.set_connection(
            key,
            "woo",
            {"url": url, "verify_tls": True},
            secrets={"key": rest_key, "secret": rest_secret, "webhook_secret": webhook_secret},
        )
        _tested(env, key, "woo")
        return
    if env.restore is not None:
        env.restore.store_db(plan, env)
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"store"}))
    cli = (env.wp_cli or store.wp_cli)(plan, env.driver)
    _wait(env, "the store's WordPress", lambda: store.ready(plan, cli, env.secrets))
    if not env.secrets.has(comp.STORE_HUB_KEY):
        # The connector asks the hub for supply at checkout with a read-only key of its own.
        env.secrets.put(comp.STORE_HUB_KEY, env.hub.make_key(key, "WooCommerce store", ["read"]))
        env.save_secrets(env.secrets)
    store.setup(plan, cli, env.secrets, env.secrets.get(comp.STORE_HUB_KEY))
    # The hub reaches the store at its own name, which on the stack network is the proxy (decision 23). That
    # hop never leaves the stack network, and the proxy answers there with the installation's own certificate,
    # so the hub does not check it, whether the store is public or not (B22).
    env.hub.set_connection(
        key,
        "woo",
        {"url": store.public_url(plan), "verify_tls": False},
        secrets={
            "key": env.secrets.get(comp.STORE_WOO_KEY),
            "secret": env.secrets.get(comp.STORE_WOO_SECRET),
            "webhook_secret": webhook_secret,
        },
    )
    _tested(env, key, "woo")


def _dns(plan: Plan, env: ApplyEnv) -> None:
    """The public names' records at Cloudflare: the hub's, not proxied, since uploads never go through
    Cloudflare; the store's, proxied, since the storefront does (decision 16, V2-CF-02)."""
    if not comp.dns_cloudflare(plan):
        return
    from manager import cloudflare as cf

    api = (env.cloudflare or cf.Cloudflare)(env.secrets.get(comp.CLOUDFLARE_TOKEN))
    address = (env.public_ip or cf.public_ip)()
    zones = dict(
        pair.split("=", 1)
        for pair in plan.components["dns"].options.get("zones", "").split(";")
        if "=" in pair
    )
    hub = plan.hostnames["hub"]
    if comp.public(plan) and hub in zones:
        api.upsert(zones[hub], "A", hub, address, proxied=False)
    if comp.store_public(plan) and plan.hostnames.get("store") in zones:
        api.upsert(zones[plan.hostnames["store"]], "A", plan.hostnames["store"], address, proxied=True)


def _tunnel(plan: Plan, env: ApplyEnv) -> None:
    """The store's Cloudflare Tunnel (V2-CF-04, V2-CF-07): made in the account of the store's domain, or found
    by its name when it was made before; its route sends the store's name to the store; the name's DNS record
    points at it; then cloudflared runs with the tunnel's own token, until Cloudflare registers it."""
    if "tunnel" not in plan.managed():
        return
    from manager import cloudflare as cf

    options = plan.components["tunnel"].options
    account, store_name = options.get("account", ""), plan.hostnames["store"]
    api = (env.cloudflare or cf.Cloudflare)(env.secrets.get(comp.CLOUDFLARE_TOKEN))
    env.report(0.0, f"Making the Cloudflare Tunnel for {store_name}")
    tunnel_id = api.ensure_tunnel(account, options.get("name") or f"artisanhub-{plan.install_id}")
    api.route(account, tunnel_id, store_name, cf.STORE_SERVICE)
    zones = dict(
        pair.split("=", 1)
        for pair in plan.components["dns"].options.get("zones", "").split(";")
        if "=" in pair
    )
    zone_id = zones.get(store_name) or api.zone_for(store_name)[0]
    api.point_at_tunnel(zone_id, store_name, tunnel_id)
    token = api.tunnel_token(account, tunnel_id)
    if not env.secrets.has(comp.TUNNEL_TOKEN) or env.secrets.get(comp.TUNNEL_TOKEN) != token:
        env.secrets.put(comp.TUNNEL_TOKEN, token)
        env.save_secrets(env.secrets)
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"tunnel"}))
    name = f"{prefix(plan)}-tunnel-cloudflared"

    def connected() -> None:
        # Cloudflare's own word first: a cloudflared running for hours has its "Registered" lines far back in
        # its log, behind the requests it served (found applying an update on the OCI beta, B50).
        try:
            if api.tunnel_healthy(account, tunnel_id):
                return
        except InstallerError:
            pass
        if "Registered tunnel connection" not in env.driver.logs(name, tail=200):
            raise InstallerError("TUNNEL_NOT_CONNECTED", "cloudflared has not registered a connection yet")

    _wait(env, "Cloudflare Tunnel", connected)


def store_http() -> Any:
    import httpx

    return httpx.Client(timeout=30)


def _engine_running(control: Any) -> None:
    status = control.instance().get("status")
    if status != "running":
        raise InstallerError("OPHQ_NOT_READY", f"the instance is {status}")


RUNNERS: dict[str, Callable[[Plan, ApplyEnv], None]] = {
    "secrets": _secrets,
    "images": _images,
    "network": _network,
    "database": _database,
    "spoolman": _spoolman,
    "auth": _auth,
    "auth_config": _auth_config,
    "openprinthq": _openprinthq,
    "orcaslicer": _orcaslicer,
    "link": _link,
    "models": _models,
    "laser": _laser,
    "hub": _hub,
    "hub_setup": _hub_setup,
    "connections": _connections,
    "proxy": _proxy,
    "proxy_host": _proxy_host,
    "store": _store,
    "dns": _dns,
    "tunnel": _tunnel,
}


def check_applicable(plan: Plan) -> None:
    if _mode(plan, "hub") is not Mode.MANAGED:
        raise InstallerError("PLAN_INVALID", "the hub is always installed by the installer")
    if _mode(plan, "database") not in (Mode.MANAGED, Mode.CONNECT):
        raise InstallerError("COMPONENT_NOT_SKIPPABLE", "database")
    for name in plan.managed():
        if name not in comp.CATALOGUE:
            raise InstallerError("APPLY_UNKNOWN_COMPONENT", name)


REPORT_EVERY = 0.5  # seconds between journal writes for a phase's progress


def _reporter(journal: dict[str, Any], phase: dict[str, Any], env: ApplyEnv) -> Callable[[float, str], None]:
    """Keeps the running phase's progress in the journal, which the screens read (B10). The bar never moves
    back, and the journal is written at most every half second, however often Docker reports."""
    last = {"at": float("-inf"), "fraction": 0.0}

    def report(fraction: float, detail: str, wait: dict[str, Any] | None = None) -> None:
        fraction = max(last["fraction"], min(max(fraction, 0.0), 1.0))
        last["fraction"] = fraction
        phase["progress"] = {"fraction": round(fraction, 3), "detail": detail}
        if wait:
            phase["progress"]["wait"] = wait
        now = time.monotonic()
        if now - last["at"] >= REPORT_EVERY:
            last["at"] = now
            env.save_journal(journal)

    return report


def run_apply(plan: Plan, env: ApplyEnv, journal: dict[str, Any] | None) -> dict[str, Any]:
    """Run, or resume, an apply. Returns the final journal; raises nothing a user could see uncatalogued."""
    check_applicable(plan)
    if journal is None or journal.get("plan_digest") != plan_digest(plan):
        journal = new_journal(plan)
    journal["state"] = "running"
    journal.pop("error", None)
    env.save_journal(journal)
    if any(p["status"] == "done" for p in journal["phases"]):
        # Resuming. The manager may be a new container, so it rejoins the stack network first.
        join_network(plan, env)
    for phase in journal["phases"]:
        if phase["status"] == "done":
            continue
        phase.update(status="running", started=_now(env))
        phase.pop("error", None)
        phase.pop("progress", None)
        env.report = _reporter(journal, phase, env)
        env.save_journal(journal)
        log.info("apply %s: %s", plan.install_id, phase["id"])
        try:
            RUNNERS[phase["id"]](plan, env)
        except Exception as raw:  # noqa: BLE001 - anything uncatalogued is wrapped, never shown raw
            exc = (
                raw
                if isinstance(raw, InstallerError)
                else InstallerError("APPLY_INTERNAL_ERROR", type(raw).__name__)
            )
            if not isinstance(raw, InstallerError):
                # Only the type: an exception's message could quote a value, and logs never hold secrets.
                log.error("apply %s: %s raised %s", plan.install_id, phase["id"], type(raw).__name__)
            phase.pop("progress", None)
            phase.update(status="failed", finished=_now(env), error=exc.to_dict())
            journal.update(state="failed", error=exc.to_dict())
            env.save_journal(journal)
            log.warning("apply %s: %s failed with %s", plan.install_id, phase["id"], exc.code)
            return journal
        phase.pop("progress", None)
        phase.update(status="done", finished=_now(env))
        env.save_journal(journal)
    journal["state"] = "done"
    env.save_journal(journal)
    return journal

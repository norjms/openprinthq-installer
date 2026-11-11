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
from manager.apply.engine import apply_plan, desired_stack, network_name, prefix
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
    ("auth", "Start Authentik"),
    ("auth_config", "Set up sign-in for the hub in Authentik"),
    ("openprinthq", "Start ArtisanHub Farm and set up its owner"),
    ("hub", "Start the hub and wait for it to be ready"),
    ("hub_setup", "Set up the hub: workspace, print farm and installer key"),
    ("connections", "Connect the hub to the other components"),
    ("dns", "Create the DNS records at Cloudflare"),
    ("proxy", "Start the reverse proxy"),
    ("proxy_host", "Route the hub's address through the proxy, with its certificate"),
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
    # Opens the managed proxy's admin API: (host, email, password) to a client.
    proxy_client: Callable[[str, str, str], Any] | None = None
    # Runs WP-CLI for the store: (plan, driver) to a runner of scripts (manager.store.wp_cli).
    wp_cli: Callable[[Plan, Any], Any] | None = None
    # Makes the WooCommerce REST client for an existing store: (url, key, secret) to a client.
    woo_client: Callable[[str, str, str], Any] | None = None
    # Opens the managed Authentik's API: (base url, token) to a client.
    auth_client: Callable[[str, str], Any] | None = None
    # Opens OpenPrintHQ's control-plane: (base url, gateway secret, email) to a client.
    ophq_client: Callable[[str, str, str], Any] | None = None
    # Requests the hub's public address through the proxy, from inside the stack: url to status code.
    https_get: Callable[[str], int] | None = None
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    wait_seconds: float = 180
    poll_seconds: float = 2
    # How far the running phase is, as a fraction and a line saying what it is doing (B10). run_apply sets
    # it for each phase; it keeps the journal's phase up to date.
    report: Callable[[float, str], None] = lambda fraction, detail: None
    # Whether a name resolves, asked before a public certificate is requested from Let's Encrypt, which
    # cannot check a name without a DNS record and counts every failed try against its limits (B11). None
    # skips the check, as for a test's own ACME server.
    name_resolves: Callable[[str], bool] | None = None
    # Cloudflare's API, (token) to a client, and this network's public address (manager.cloudflare).
    cloudflare: Callable[[str], Any] | None = None
    public_ip: Callable[[], str] | None = None


def _now(env: ApplyEnv) -> str:
    return env.clock().isoformat()


def _wait(env: ApplyEnv, what: str, check: Callable[[], None]) -> None:
    """Retry ``check`` until it stops raising, or fail with SERVICE_NOT_READY carrying the last reason."""
    deadline = env.wait_seconds
    waited = 0.0
    while True:
        try:
            check()
            return
        except InstallerError as exc:
            if waited >= deadline:
                raise InstallerError("SERVICE_NOT_READY", f"{what}: {exc.code} {exc.detail}") from None
        # The bar moves through the time allowed, which is the most it can take (B10).
        env.report(min(waited / deadline, 1.0) if deadline else 0.0, _waiting(what, waited, deadline))
        env.sleep(env.poll_seconds)
        waited += env.poll_seconds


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
    wanted = sorted({c.image for c in desired_stack(plan, comp.CATALOGUE, env.secrets).containers})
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


def join_network(plan: Plan, env: ApplyEnv) -> None:
    if not env.self_container:
        return
    me = env.driver.inspect(env.self_container)
    network = network_name(plan)
    if me is not None and network not in me.networks:
        env.driver.connect(network, env.self_container)


def _database(plan: Plan, env: ApplyEnv) -> None:
    mode = _mode(plan, "database")
    if mode is Mode.MANAGED:
        apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"database"}))
        host, port, user, database = comp.POSTGRES_HOST, 5432, comp.MANAGED_DB_USER, comp.MANAGED_DB_NAME
    else:
        from urllib.parse import urlsplit

        parts = urlsplit(plan.components["database"].url or "")
        host, port = parts.hostname or "", parts.port or 5432
        user, database = parts.username or "", parts.path.lstrip("/")
    password = env.secrets.get(comp.DATABASE_PASSWORD)
    connect = env.pg
    if connect is None:
        from manager.pg import connect

    def ready() -> None:
        conn = connect(host=host, port=port, user=user, password=password, database=database, timeout=5)
        try:
            conn.run("SELECT 1")
        finally:
            conn.close()

    _wait(env, "database", ready)
    if env.restore is not None:
        # The dump goes in before the hub first starts, so the hub finds its data rather than creating it.
        env.restore.database(plan, env)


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
        return
    result = env.hub.initialize(
        env.secrets.get(comp.HUB_SETUP_TOKEN), plan.farm.value, plan.workspace_name or "My workshop"
    )
    # Saved before anything else happens: the hub shows this key once.
    env.secrets.put(comp.HUB_API_KEY, result.api_key)
    env.save_secrets(env.secrets)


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


def _proxy_client(env: ApplyEnv, plan: Plan) -> Any:
    factory = env.proxy_client
    if factory is None:
        from manager.npmplus import NPMplus as factory  # noqa: N813
    return factory(
        comp.NPMPLUS_HOST, comp.proxy_admin_email(plan), env.secrets.get(comp.PROXY_ADMIN_PASSWORD)
    )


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


def seed_lan_proxy(plan: Plan, env: ApplyEnv) -> None:
    """Put an ACME account placeholder in the proxy's data volume before it first starts, for a hub used
    only at home, so NPMplus does not try to register with a public authority (see LAN_ACME_SERVER)."""
    seed_volume(
        plan,
        env,
        "proxy-data",
        "/data",
        ("sh", "-c", f"mkdir -p {comp.LAN_ACME_ACCOUNT_DIR} && touch {comp.LAN_ACME_ACCOUNT_DIR}/lan-only"),
    )


def _proxy(plan: Plan, env: ApplyEnv) -> None:
    if comp.proxy_mode(plan) is not Mode.MANAGED:
        return
    if not comp.needs_acme(plan):
        seed_lan_proxy(plan, env)
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"proxy"}))
    client = _proxy_client(env, plan)
    try:
        _wait(env, "proxy admin", client.ready)
    finally:
        client.close()


def _https_status(url: str) -> int:
    import httpx

    try:
        # Not verified here: this only checks the route. The certificate is checked by the steps and tests.
        with httpx.Client(timeout=10, verify=False) as client:  # noqa: S501
            return client.get(url).status_code
    except httpx.HTTPError:
        return 0


def _proxy_host(plan: Plan, env: ApplyEnv) -> None:
    if comp.proxy_mode(plan) is not Mode.MANAGED:
        return
    from manager import tls

    hub_name = plan.hostnames["hub"]
    client = _proxy_client(env, plan)
    acme = set(comp.acme_names(plan))
    try:
        client.sign_in()
        # One name: the hub at its root and the other apps at their paths (decision 133). The store is
        # the business's public site, on a name of its own (round 28).
        routes = [(hub_name, comp.HUB_HOST, comp.HUB_PORT, comp.app_paths(plan))]
        if comp.store_mode(plan) is Mode.MANAGED:
            routes.append((plan.hostnames["store"], comp.STORE_WP_HOST, comp.STORE_WP_PORT, []))
        lan_cert = None
        for name, target, port, locations in routes:
            if name in acme and comp.dns_cloudflare(plan):
                # Proven by a DNS record at Cloudflare: no port has to be open, and no A record is needed
                # yet (V2-CF-03).
                from manager import cloudflare as cf

                dns = (
                    "cloudflare",
                    cf.credentials(env.secrets.get(comp.CLOUDFLARE_TOKEN)),
                    cf.PROPAGATION_SECONDS,
                )
                cert_id = client.acme_certificate([name], dns=dns)
            elif name in acme:
                if env.name_resolves is not None and not env.name_resolves(name):
                    raise InstallerError("PROXY_NAME_NOT_FOUND", f"{name}: no DNS record (A or AAAA)")
                cert_id = client.acme_certificate([name])
            else:
                if lan_cert is None:
                    if tls.ensure_lan_certificates(plan, env.secrets):
                        env.save_secrets(env.secrets)
                    # One certificate for all the install's names, from its own authority.
                    lan_cert = client.custom_certificate(
                        f"ArtisanHub {plan.install_id}",
                        tls.lan_hostnames(plan),
                        env.secrets.get(tls.HUB_CERT) + env.secrets.get(tls.CA_CERT),
                        env.secrets.get(tls.HUB_KEY),
                    )
                cert_id = lan_cert
            client.proxy_host([name], target, port, cert_id, locations)
    finally:
        client.close()
    # The route works when the hub's own health answers at its public name, through the proxy. Inside the
    # stack that name is an alias of the proxy, so this needs no DNS.
    get = env.https_get or _https_status
    checks = [f"https://{hub_name}/healthz"]
    if comp.auth_mode(plan) is Mode.MANAGED:
        # The hub signs people in through Authentik's public name, so that route has to work too.
        checks.append(f"{comp.auth_public_url(plan)}/-/health/live/")
    if comp.ophq_mode(plan) is Mode.MANAGED:
        # Through the proxy, the farm's router and on to Authentik's outpost, which answers without a
        # sign-in: the whole way a person signing in to the farm goes.
        checks.append(f"https://{hub_name}{comp.OPHQ_PATH}/__outpost_ping")

    def routed() -> None:
        for url in checks:
            status = get(url)
            if not 200 <= status < 300:
                raise InstallerError("PROXY_NOT_REACHED", f"{url} answered {status}")

    _wait(env, "proxy route", routed)


def authentik_client(secrets: SecretStore, factory: Any = None) -> Any:
    """The API of the Authentik the installer runs, as its first administrator, on the stack network."""
    if factory is None:
        from manager.authentik import Authentik as factory  # noqa: N813
    return factory(comp.auth_internal_url(), secrets.get(comp.AUTH_BOOTSTRAP_TOKEN))


def _authentik_client(env: ApplyEnv) -> Any:
    return authentik_client(env.secrets, env.auth_client)


def _auth(plan: Plan, env: ApplyEnv) -> None:
    if comp.auth_mode(plan) is not Mode.MANAGED:
        return
    if env.restore is not None:
        # Authentik's database is started alone and loaded before Authentik itself first starts.
        env.restore.authentik_db(plan, env)
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"auth"}))
    client = _authentik_client(env)
    try:
        # Authentik's first start runs its own migrations, which can take a few minutes.
        _wait(env, "Authentik", client.ready)
    finally:
        client.close()


def _auth_config(plan: Plan, env: ApplyEnv) -> None:
    if comp.auth_mode(plan) is not Mode.MANAGED:
        return
    from manager.authentik import ADMIN_GROUP

    client = _authentik_client(env)
    try:
        client.configure(plan.hostnames["hub"], comp.OIDC_CLIENT_ID, env.secrets.get(comp.AUTH_CLIENT_SECRET))
        # Authentik's first administrator becomes the hub's first owner: the hub makes the first person in
        # its admin group the owner.
        client.add_to_group("akadmin", ADMIN_GROUP)
        # Authentik keeps its initial setup closed once it starts with a bootstrap token, so the owner
        # chooses akadmin's password through this flow, from a one-time link (V1-AUTH-06).
        client.ensure_password_flow()
        if comp.ophq_mode(plan) is Mode.MANAGED:
            from manager import ophq

            # The farm's router signs people in by forward-auth through the embedded outpost, for the hub's
            # name, where the farm is served (decision 129), and the farm reads its roles from these groups.
            # akadmin, the owner, is in the owners' group.
            client.configure_forward_auth(
                ophq.PROVIDER_NAME,
                ophq.APP_SLUG,
                f"https://{plan.hostnames['hub']}",
                (ophq.OWNER_GROUP, ophq.USER_GROUP),
                comp.auth_public_url(plan),
                launch_url=comp.ophq_public_url(plan) + "/",
            )
            client.add_to_group("akadmin", ophq.OWNER_GROUP)
    finally:
        client.close()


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
    seed_volume(plan, env, "openprinthq-db-init", "/seed", ophq.seed_files({ophq.DB_INIT: ophq.db_init()}))
    if env.restore is not None:
        # Both databases go in before the control-plane and the engine first start.
        env.restore.openprinthq_db(plan, env)
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"openprinthq"}))
    factory = env.ophq_client or ophq.ControlPlane
    control = factory(
        comp.ophq_control_url(), env.secrets.get(comp.OPHQ_GATEWAY_SECRET), comp.ophq_owner_email(plan)
    )
    _wait(env, "OpenPrintHQ", control.ready)
    # The owner's account first, so that is the account OpenPrintHQ makes its owner.
    control.claim_owner()
    _wait(env, "OpenPrintHQ's engine", lambda: _engine_running(control))
    if not env.secrets.has(comp.OPHQ_API_KEY):
        env.secrets.put(comp.OPHQ_API_KEY, control.mint_key())
        env.save_secrets(env.secrets)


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
    # The hub reaches the store at its own name, which on the stack network is the proxy (decision 23).
    env.hub.set_connection(
        key,
        "woo",
        {"url": store.public_url(plan), "verify_tls": comp.store_public(plan)},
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
    """cloudflared, with the tunnel's token, connected to Cloudflare (V2-CF-04)."""
    if "tunnel" not in plan.managed():
        return
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"tunnel"}))
    name = f"{prefix(plan)}-tunnel-cloudflared"

    def connected() -> None:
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

    def report(fraction: float, detail: str) -> None:
        fraction = max(last["fraction"], min(max(fraction, 0.0), 1.0))
        last["fraction"] = fraction
        phase["progress"] = {"fraction": round(fraction, 3), "detail": detail}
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

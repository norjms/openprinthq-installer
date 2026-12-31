"""The store: WordPress and WooCommerce (decisions 21 to 27, V2-STORE).

Installed, the store is a MariaDB and a WordPress on the stack network, served under its own public name by
the proxy the installer runs (round 28). The installer sets it up with WP-CLI in a short-lived container that
shares WordPress's files, so nothing is left for the user to do: core, the pinned WooCommerce, the store's
settings from the interview, permalinks, the hub's connector in ``mu-plugins``, REST keys for the hub and a
signed order webhook to it (decision 22). The hub reaches the store at its own name on the stack network,
where that name is an alias of the proxy, and WordPress reaches the hub's webhook on the stack network, so
neither needs the internet (decision 23).

An existing WooCommerce is connected instead: REST keys made in it by its owner, a webhook made by the
installer through its REST API, and the connector offered as a download (decision 25).
"""

import base64
import secrets as random_secrets
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from typing import Any

import httpx

from manager import components as comp
from manager.errors import InstallerError
from manager.plan import Mode, Plan


def _data(name: str) -> str:
    """A file the store's setup uses, kept as package data next to this module."""
    return resources.files("manager").joinpath("store_files", name).read_text(encoding="utf-8")


ADMIN_USER = "store-admin"
KEY_DESCRIPTION = "OpenPrintHQ hub"
WEBHOOK_PREFIX = "OpenPrintHQ"
WEBHOOK_TOPICS = ("order.created", "order.updated")
LINK_MINUTES = 60 * 24  # WordPress's own lifetime for a password reset key
CONNECTOR_FILE = "artisanhub-connector.php"
MAIL_FILE = "artisanhub-mail.php"
SSO_FILE = "artisanhub-sign-in.php"
# The instant quotes form. Its page stays a draft in WordPress until the owner publishes it.
QUOTES_FILE = "openprinthq-quotes.php"
CA_BUNDLE_FILE = "artisanhub-ca-bundle.crt"
COUNTRY_RE = r"^[A-Z]{2}(:[A-Z0-9]{1,3})?$"
CURRENCY_RE = r"^[A-Z]{3}$"
WEIGHT_UNITS = ("kg", "g", "lbs", "oz")
DIMENSION_UNITS = ("m", "cm", "mm", "in", "yd")


def mode(plan: Plan) -> Mode | None:
    component = plan.components.get("store")
    return component.mode if component else None


def option(plan: Plan, key: str, default: str = "") -> str:
    component = plan.components.get("store")
    return component.options.get(key, default) if component else default


def is_public(plan: Plan) -> bool:
    """Whether customers reach the store from the internet: its certificate is then a public one."""
    return option(plan, "public", "true") == "true"


def public_url(plan: Plan) -> str:
    if mode(plan) is Mode.CONNECT:
        return (plan.components["store"].url or "").rstrip("/")
    return f"https://{plan.hostnames['store']}"


def hub_hook_url_internal() -> str:
    """Where WordPress on the stack network delivers order webhooks: the hub itself, not through the proxy."""
    return f"{comp.hub_url()}/hooks/woo"


def hub_hook_url_public(plan: Plan) -> str:
    """Where an existing store delivers them: the hub's own name, from wherever that store runs."""
    return f"https://{plan.hostnames['hub']}/hooks/woo"


# The hub's connector, made for this installation (from the connector deployed with the hub; V2-STORE-04).


CONNECTOR = _data("connector.php")


def connector(hub_public_host: str, hub_api: str) -> str:
    """The connector for this installation. ``hub_api`` is where WordPress calls the hub: on the stack network
    for the store the installer runs, at the hub's own name for an existing store."""
    return (
        CONNECTOR.replace("__HUB_PUBLIC__", f"https://{hub_public_host}")
        .replace("__HUB_HOST__", hub_public_host)
        .replace("__HUB_API__", hub_api.rstrip("/"))
        .replace("__CA_BUNDLE__", CA_BUNDLE_FILE)
    )


def new_rest_key() -> tuple[str, str]:
    """A WooCommerce REST key pair in WooCommerce's own format."""
    return f"ck_{random_secrets.token_hex(20)}", f"cs_{random_secrets.token_hex(20)}"


# WP-CLI, in a short-lived container sharing WordPress's files (V2-STORE-04)

# Makes the hub's REST key and the order webhooks, replacing any the installer made before. The values
# come from
# the container's environment, never from the command line.
KEYS_PHP = _data("keys.php").removeprefix("<?php\n")

RESET_PHP = _data("reset.php").removeprefix("<?php\n")

HTACCESS = _data("htaccess")

# Put before the rest of .htaccess, once; the owner may change the numbers there afterwards.
UPLOADS = _data("uploads.htaccess")

# Each line is idempotent: running the whole script again changes nothing that is already right.
SETUP_SCRIPT = (
    _data("setup.sh")
    .replace("__CONNECTOR__", CONNECTOR_FILE)
    .replace("__CA_BUNDLE__", CA_BUNDLE_FILE)
    .replace("__MAIL__", MAIL_FILE)
    .replace("__SSO__", SSO_FILE)
    .replace("__QUOTES__", QUOTES_FILE)
)

# Sends the store's email through the installation's mail service, from the container's environment.
MAIL_PLUGIN = _data("mail.php")

# The administrator signs in with their OpenPrintHQ login (B36), from the container's environment.
SSO_PLUGIN = _data("sso.php")

QUOTES_PLUGIN = _data("quotes.php")

READY_SCRIPT = _data("ready.sh")

# The store's check from outside (V2-STORE-12): the script that keeps the one-time code, and the mu-plugin
# that answers it.
REACH_SCRIPT = _data("reach.sh")
REACH_PLUGIN = _data("reach.php")
REACH_PARAM = "artisanhub-reach"


@dataclass(frozen=True)
class CliResult:
    code: int
    output: str


# Runs a shell script with WP-CLI against the store's files: (script, environment) to the result.
WpCli = Callable[[str, dict[str, str]], CliResult]


def wp_cli(plan: Plan, driver: Any, snapshots: bool = False) -> WpCli:
    """WP-CLI in a short-lived container on the stack network, with WordPress's files and database
    settings."""
    from manager.apply.engine import network_name
    from manager.driver.base import ContainerSpec, Mount, install_labels

    labels = install_labels(plan.install_id)
    name = f"ahi-{plan.install_id}-store-cli"
    prepared: list[bool] = []

    def _run_once(command: tuple[str, ...], env: dict[str, str], mounts: tuple, user: str) -> CliResult:
        if driver.inspect(name) is not None:
            driver.remove(name)
        base = {"HOME": "/tmp", "WP_CLI_CACHE_DIR": "/tmp/wp-cli-cache", **comp.store_wordpress_db_env()}
        driver.create_container(
            ContainerSpec(
                name=name,
                image=comp.WP_CLI_IMAGE,
                command=command,
                env=tuple({**base, **env}.items()),
                network=network_name(plan),
                mounts=mounts,
                labels=tuple(labels.items()),
                restart="no",
                user=user,
            )
        )
        try:
            driver.start(name)
            code = driver.wait(name, timeout=600)
            output = driver.logs(name, tail=400)
        finally:
            driver.remove(name)
        return CliResult(code, output)

    def run(script: str, env: dict[str, str]) -> CliResult:
        if not driver.image_present(comp.WP_CLI_IMAGE):
            driver.pull(comp.WP_CLI_IMAGE)
        mounts = (Mount(volume=f"ahi-{plan.install_id}-store-html", target="/var/www/html"),)
        if snapshots:
            # The store's update snapshots (V2-UPD-02), in a volume of their own, labelled with the install.
            volume = f"ahi-{plan.install_id}-store-snapshots"
            driver.create_volume(volume, labels)
            mounts += (Mount(volume=volume, target="/snapshots"),)
            if not prepared:
                # A new volume belongs to root; WP-CLI runs as WordPress's user, 33.
                _run_once(("chown", "33:33", "/snapshots"), {}, mounts, "0:0")
                prepared.append(True)
        # WordPress's own image runs as www-data, 33; WP-CLI's would write files as its 82.
        return _run_once(("sh", "-c", script), env, mounts, "33:33")

    return run


def _cli_env(plan: Plan, store: Any) -> dict[str, str]:
    return {"WORDPRESS_DB_PASSWORD": store.get(comp.STORE_DB_PASSWORD)}


def ready(plan: Plan, cli: WpCli, store: Any) -> None:
    result = cli(READY_SCRIPT, _cli_env(plan, store))
    if result.code != 0:
        raise InstallerError("STORE_NOT_READY", "WordPress or its database is not answering yet")


def setup(plan: Plan, cli: WpCli, store: Any, hub_key: str) -> list[str]:
    """Sets the store up, or puts it right. Returns the plugins WordPress has, so the ones the installer did
    not install can be reported as the owner's (V2-STORE-10)."""
    from manager import tls

    env = {
        **_cli_env(plan, store),
        "AHI_URL": public_url(plan),
        "AHI_TITLE": option(plan, "title", "Store"),
        "AHI_EMAIL": option(plan, "email"),
        "AHI_ADMIN_USER": admin_user(plan),
        "AHI_ADMIN_EMAIL": comp.owner_email(plan),
        "AHI_ADMIN_PASSWORD": store.get(comp.STORE_ADMIN_PASSWORD),
        # The person's own password, until the install finishes (V2-OWNER-01): their login is the store's
        # administrator too.
        "AHI_OWNER_PASSWORD": store.get(comp.OWNER_PASSWORD) if store.has(comp.OWNER_PASSWORD) else "",
        "AHI_WOO_VERSION": comp.WOOCOMMERCE_VERSION,
        "AHI_COUNTRY": option(plan, "country", "US"),
        "AHI_CURRENCY": option(plan, "currency", "USD"),
        "AHI_WEIGHT_UNIT": option(plan, "weight_unit", "kg"),
        "AHI_DIMENSION_UNIT": option(plan, "dimension_unit", "cm"),
        "AHI_TAXES": "yes" if option(plan, "taxes") == "true" else "no",
        "AHI_HTACCESS": HTACCESS,
        "AHI_UPLOADS": UPLOADS,
        "AHI_CONNECTOR": connector(plan.hostnames["hub"], comp.hub_url()),
        "AHI_MAIL_PLUGIN": MAIL_PLUGIN,
        "AHI_SSO_PLUGIN": SSO_PLUGIN,
        "AHI_QUOTES_PLUGIN": QUOTES_PLUGIN,
        # A hub used only at home: WordPress trusts the installation's authority for it.
        "AHI_CA": store.get(tls.CA_CERT)
        if comp.proxy_option(plan, "tls") == "lan" and store.has(tls.CA_CERT)
        else "",
        "AHI_HUB_KEY": hub_key,
        "AHI_KEYS_PHP": KEYS_PHP,
        "AHI_KEY_DESCRIPTION": KEY_DESCRIPTION,
        "AHI_CK": store.get(comp.STORE_WOO_KEY),
        "AHI_CS": store.get(comp.STORE_WOO_SECRET),
        "AHI_WEBHOOK_PREFIX": WEBHOOK_PREFIX,
        "AHI_WEBHOOK_TOPICS": ",".join(WEBHOOK_TOPICS),
        "AHI_HOOK_URL": hub_hook_url_internal(),
        "AHI_WEBHOOK_SECRET": store.get(comp.STORE_WEBHOOK_SECRET),
    }
    result = cli(SETUP_SCRIPT, env)
    if result.code != 0 or "AHI-SETUP-DONE" not in result.output:
        raise InstallerError("STORE_SETUP_FAILED", _last_lines(result.output))
    for line in result.output.splitlines():
        if line.startswith("AHI-PLUGINS "):
            return [p for p in line.removeprefix("AHI-PLUGINS ").split(",") if p and p != "name"]
    return []


def admin_user(plan: Plan) -> str:
    """The store's administrator: the person's own login (V2-OWNER-01), or store-admin on an installation from
    before it."""
    return (
        comp.owner(plan)
        if plan.components.get("auth") and "owner" in plan.components["auth"].options
        else ADMIN_USER
    )


def password_link(plan: Plan, cli: WpCli, store: Any) -> str:
    """A one-time link to WordPress's own page where the owner chooses the administrator's password."""
    result = cli(
        'cd /var/www/html && wp eval "$AHI_PHP"',
        {**_cli_env(plan, store), "AHI_PHP": RESET_PHP, "AHI_ADMIN_USER": admin_user(plan)},
    )
    for line in result.output.splitlines():
        if line.startswith("AHI-LINK "):
            return line.removeprefix("AHI-LINK ").strip()
    raise InstallerError("STORE_LINK_FAILED", _last_lines(result.output))


def _last_lines(output: str, n: int = 6) -> str:
    """What WP-CLI said last, for the error's detail: never an environment value, which it does not print."""
    lines = [line for line in output.strip().splitlines() if line.strip()]
    return " / ".join(lines[-n:])[-600:] or "no output"


# An existing WooCommerce, through its REST API (V2-STORE-08)


class Woo:
    """The few calls the installer makes to a WooCommerce REST API."""

    def __init__(self, url: str, key: str, secret: str, http: Callable[[], httpx.Client]) -> None:
        self.base = url.rstrip("/") + "/wp-json/wc/v3"
        auth = base64.b64encode(f"{key}:{secret}".encode()).decode()
        self.headers = {"Authorization": f"Basic {auth}"}
        self.http = http

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            with self.http() as client:
                response = client.request(method, self.base + path, headers=self.headers, **kwargs)
        except httpx.HTTPError as exc:
            raise InstallerError("STORE_UNREACHABLE", f"{self.base}: {type(exc).__name__}") from None
        if response.status_code in (401, 403):
            raise InstallerError("STORE_KEY_REFUSED", f"{path} answered {response.status_code}")
        if response.status_code == 404:
            raise InstallerError("STORE_NOT_WOOCOMMERCE", f"{self.base}{path} answered 404")
        if response.status_code >= 400:
            raise InstallerError("STORE_API_REFUSED", f"{path} answered {response.status_code}")
        try:
            return response.json()
        except ValueError:
            raise InstallerError("STORE_NOT_WOOCOMMERCE", f"{path} did not answer JSON") from None

    def version(self) -> str:
        status = self._call("GET", "/system_status")
        env = status.get("environment") or {}
        return str(env.get("version") or status.get("version") or "")

    def ensure_webhooks(self, delivery_url: str, secret: str) -> None:
        for hook in self._call("GET", "/webhooks", params={"per_page": 100}):
            if str(hook.get("name", "")).startswith(WEBHOOK_PREFIX + " "):
                self._call("DELETE", f"/webhooks/{hook['id']}", params={"force": "true"})
        for topic in WEBHOOK_TOPICS:
            self._call(
                "POST",
                "/webhooks",
                json={
                    "name": f"{WEBHOOK_PREFIX} {topic}",
                    "topic": topic,
                    "delivery_url": delivery_url,
                    "secret": secret,
                    "status": "active",
                },
            )


def _db_env(secrets: Any) -> dict[str, str]:
    return {"WORDPRESS_DB_PASSWORD": secrets.get(comp.STORE_DB_PASSWORD)}


def reach_new(cli: WpCli, secrets: Any, token: str, expires: int) -> None:
    """Keeps a one-time code in the store, answered until ``expires`` (Unix seconds), and puts in place the
    mu-plugin that answers it."""
    env = {**_db_env(secrets), "AHI_DO": "new", "AHI_TOKEN": token, "AHI_EXPIRES": str(expires)}
    result = cli(REACH_SCRIPT, {**env, "AHI_REACH_PLUGIN": REACH_PLUGIN})
    if result.code != 0 or "AHI-REACH-NEW" not in result.output:
        raise InstallerError("STORE_SETUP_FAILED", _last_lines(result.output))


def reach_seen(cli: WpCli, secrets: Any) -> tuple[str, str] | None:
    """The code the store last received from outside and how it came ("cloudflare" or "direct"), or None."""
    result = cli(REACH_SCRIPT, {**_db_env(secrets), "AHI_DO": "seen"})
    if result.code != 0:
        raise InstallerError("STORE_SETUP_FAILED", _last_lines(result.output))
    line = next((x for x in result.output.splitlines() if x.startswith("AHI-REACH-SEEN")), "")
    parts = line.split()[1:]
    return (parts[0], parts[1] if len(parts) > 1 else "direct") if parts else None

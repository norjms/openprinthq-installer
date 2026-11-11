"""The components v1 installs, connects or skips, and the containers a managed one becomes.

Images are pinned by digest (V1-HUB-01 for the hub; V1-DB-01 and V1-SPOOL-01 for the others) and pulled at
install time, never bundled (invariant 8). The tag in each reference is there for people reading it; Docker
uses the digest.

Secrets the installer generates go to the secret store under fixed references and reach containers only
through ``secret_env``. None of them is ever published outside the stack network.
"""

import secrets as random_secrets
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from manager.apply.engine import ComponentTemplate, ServiceTemplate
from manager.errors import InstallerError
from manager.plan.models import Mode, Plan
from manager.secrets import SecretStore

HUB_IMAGE = "ghcr.io/norjms/artisan-hub:7006c0b@sha256:e70aa73ae715e8c0ce5bc1e507fbee30104d6c490e72363627ba3c5ecfe68a6d"  # noqa: E501
POSTGRES_IMAGE = (
    "postgres:16.15-alpine@sha256:aa6cb33cf4c19c765cefcf48d96176258800870a9a1e930ad126200f9d825139"
)
AUTHENTIK_IMAGE = "ghcr.io/goauthentik/server:2026.8.5@sha256:602227a86455d6772e3d16b7d852713c4f864f40df5df894abd1285bb53979a5"  # noqa: E501
NPMPLUS_IMAGE = (
    "zoeyvid/npmplus:2026-10-22-r1@sha256:244fbf14f0c8bfb969434bfacba14ba71f8eee9911a2466035e640d64e594178"
)
SPOOLMAN_IMAGE = (
    "ghcr.io/donkie/spoolman:0.27.1@sha256:1ebb4f6a62c2e72a07f18b07ebfdbd96322f5bc2eb72570af3088f68d7c393b1"
)
# ArtisanHub Farm, the installed print farm (decisions 121, 122 and 128): OpenPrintHQ's single-tenant
# mode, from the public artisan-hub-farm fork, whose web image is built to be served at /farm. The engine
# is OpenPrintHQ's own, plus the slicing service and go2rtc it runs with.
OPHQ_CONTROL_PLANE_IMAGE = "ghcr.io/norjms/artisan-hub-farm-control-plane:sha-662890c@sha256:bd17d0e4a1578bbd35860bf4d606d878a878720740d706bd146f2a6dc4f58dde"  # noqa: E501
OPHQ_WEB_IMAGE = "ghcr.io/norjms/artisan-hub-farm-web:sha-662890c@sha256:b0e2f25b41a0ae7789e4fbf17add22c86035a9e10a0ff509f822f158f5bd0c85"  # noqa: E501
OPHQ_ROUTER_IMAGE = "ghcr.io/norjms/artisan-hub-farm-router:sha-662890c@sha256:ace9242649a5537fecc72d96622a13566db546d5c743eab00b76562affe38f31"  # noqa: E501
OPHQ_ENGINE_IMAGE = "ghcr.io/norjms/openprinthq-engine:sha-73c3b8d@sha256:1570f3019ad683c3d73ea433f5209aa0728d7a013dede03d332eba003ca53610"  # noqa: E501
OPHQ_SLICER_IMAGE = "ghcr.io/maziggy/orca-slicer-api:latest@sha256:cbe114741495e873d3723888edc48df6e3961e766ccd38986c4384cdd8423990"  # noqa: E501
# The store (V2-STORE-03): WordPress's own image, WP-CLI's matching image, and a MariaDB LTS.
STORE_DB_IMAGE = "mariadb:11.8.9@sha256:c4124d1afa875e47f2892edf26b482fa54f796e2f342d3717a04ca091a22a9bd"
WORDPRESS_IMAGE = (
    "wordpress:7.1.4-php8.4-apache@sha256:543d2b75f287c76f387cd17dcf2ca5e69745a1c30b754e32414a5e1ef5b8da87"  # noqa: E501
)
WP_CLI_IMAGE = (
    "wordpress:cli-2.12.0-php8.4@sha256:37b7e3ed9b537788756f9b5c6dd8ec7c3f3053ee707abc67c776e453ba8f9e55"  # noqa: E501
)
# Cloudflare Tunnel's connector, for a store behind a router that cannot forward ports (V2-CF-04).
CLOUDFLARED_IMAGE = (
    "cloudflare/cloudflared:2026.10.7@sha256:4955524aeaa379e154023d5a027c250f7b35041a2e7e950cf13f144bc9b9c5ba"  # noqa: E501
)
# The WooCommerce WP-CLI installs from wordpress.org, pinned like the images.
WOOCOMMERCE_VERSION = "11.2.2"
GO2RTC_IMAGE = "alexxit/go2rtc:1.9.15@sha256:e098de5c2f8040dc3d4784ed2d5cfdac3b0979f9349afe587ef6a670a14b9f4d"

# Aliases on the stack network. The hub reaches the others by these names.
POSTGRES_HOST = "postgres"
SPOOLMAN_HOST = "spoolman"
HUB_HOST = "hub"
NPMPLUS_HOST = "npmplus"
AUTHENTIK_HOST = "authentik-server"
AUTHENTIK_PORT = 9000
OIDC_CLIENT_ID = "artisanhub"
# The hub's port on the host when an existing proxy forwards to it (V1-PROXY-02).
DEFAULT_HUB_HOST_PORT = 8080
# Authentik's port on the host when an existing proxy forwards to the Authentik the installer runs.
DEFAULT_AUTH_HOST_PORT = 9000
HUB_PORT = 8080
SPOOLMAN_PORT = 8000
# OpenPrintHQ's services on the stack network. Only the router is ever reached from outside the stack.
OPHQ_DB_HOST = "openprinthq-db"
OPHQ_ENGINE_HOST = "openprinthq-engine"
OPHQ_CONTROL_HOST = "openprinthq-control-plane"
OPHQ_WEB_HOST = "openprinthq-web"
OPHQ_ROUTER_HOST = "openprinthq-router"
OPHQ_SLICER_HOST = "openprinthq-slicer"
OPHQ_GO2RTC_HOST = "openprinthq-go2rtc"
OPHQ_ROUTER_PORT = 80
OPHQ_CONTROL_PORT = 8080
OPHQ_DB_USER = "ophq"
OPHQ_CONTROL_DB = "ophq_control"
OPHQ_ENGINE_DB = "ophq_engine"
# The router's port on the host when an existing proxy forwards to it.
DEFAULT_OPHQ_HOST_PORT = 8088
# The store's services on the stack network. The proxy reaches WordPress; nothing else does from outside.
STORE_DB_HOST = "store-db"
STORE_WP_HOST = "store-wordpress"
STORE_WP_PORT = 80
STORE_DB_NAME = "wordpress"
STORE_DB_USER = "wordpress"
MANAGED_DB_NAME = "hub"
MANAGED_DB_USER = "hub"

DATABASE_PASSWORD = "secret:database.password"
HUB_SESSION_SECRET = "secret:hub.session_secret"
HUB_SETUP_TOKEN = "secret:hub.setup_token"
HUB_API_KEY = "secret:hub.api_key"
PROXY_ADMIN_PASSWORD = "secret:proxy.admin_password"
AUTH_CLIENT_SECRET = "secret:auth.client_secret"
AUTH_DB_PASSWORD = "secret:auth.db_password"
AUTH_SECRET_KEY = "secret:auth.secret_key"
AUTH_BOOTSTRAP_TOKEN = "secret:auth.bootstrap_token"
OPHQ_DB_PASSWORD = "secret:openprinthq.db_password"
OPHQ_SESSION_SECRET = "secret:openprinthq.session_secret"
OPHQ_GATEWAY_SECRET = "secret:openprinthq.gateway_secret"
# The control-scope key the hub uses for OpenPrintHQ, minted by the manager (decision 121).
OPHQ_API_KEY = "secret:openprinthq.api_key"
# The store (V2-STORE): its database, the administrator's first password (the owner chooses their own from a
# one-time link), WooCommerce's REST key pair and webhook secret for the hub, and the hub key the connector
# uses.
STORE_DB_PASSWORD = "secret:store.db_password"
STORE_ADMIN_PASSWORD = "secret:store.admin_password"
STORE_WOO_KEY = "secret:store.woo_key"
STORE_WOO_SECRET = "secret:store.woo_secret"
STORE_WEBHOOK_SECRET = "secret:store.webhook_secret"
STORE_HUB_KEY = "secret:store.hub_key"
# Cloudflare (V2-CF): the API token that may edit DNS, and a tunnel's token, as their steps keep them.
CLOUDFLARE_TOKEN = "secret:dns.cloudflare.token"
MAIL_RESEND_KEY = "secret:mail.resend.api_key"
MAIL_SMTP_PASSWORD = "secret:mail.smtp.password"
TUNNEL_TOKEN = "secret:cloudflare.tunnel.token"
# An existing store's REST keys, as its step keeps them.
STORE_CONNECT_KEY = "secret:store.connect.key"
STORE_CONNECT_SECRET = "secret:store.connect.secret"


@dataclass(frozen=True)
class ComponentInfo:
    name: str
    title: str
    choices: tuple[str, ...]  # of "have", "need", "skip" (decision 4)
    skip_consequence: str = ""
    # Labels for the choices where the usual ones do not fit, such as email's (V2-MAIL-01).
    labels: tuple[tuple[str, str], ...] = ()


COMPONENTS: dict[str, ComponentInfo] = {
    "database": ComponentInfo(
        name="database",
        title="Database for the hub",
        choices=("have", "need"),
    ),
    "auth": ComponentInfo(
        name="auth",
        title="Authentik, for signing in to the hub",
        # Not skippable while the hub signs people in only through Authentik (decision 80, V1-AUTH-05).
        choices=("have", "need"),
    ),
    "proxy": ComponentInfo(
        name="proxy",
        title="Reverse proxy, the hub's front door with its certificate",
        choices=("have", "need"),
    ),
    "openprinthq": ComponentInfo(
        name="openprinthq",
        title="OpenPrintHQ, the print farm: install ArtisanHub Farm, or connect the one you run",
        # Asked only when OpenPrintHQ is the farm (components_for). Legacy farm is never installed
        # (decision 126), and the farm itself is never skipped (invariant 1).
        choices=("have", "need"),
    ),
    "spoolman": ComponentInfo(
        name="spoolman",
        title="Spoolman, the filament inventory",
        choices=("have", "need", "skip"),
        skip_consequence=(
            "Without Spoolman the hub keeps no filament inventory: no spool tracking, no deduction of "
            "filament used by prints, and no low-stock warnings. You can add it later."
        ),
    ),
    "store": ComponentInfo(
        name="store",
        title="Store, a WordPress and WooCommerce shop for your products",
        choices=("have", "need", "skip"),
        skip_consequence=(
            "Without a store the hub keeps no shop: products are not published anywhere and orders do not "
            "reach the print queue. Shopify and Etsy stay the way to sell without a site of your own. You "
            "can add a store later."
        ),
    ),
    "mail": ComponentInfo(
        name="mail",
        title="Email, for the hub's alerts and invitations and the store's orders",
        choices=("need", "have", "skip"),
        skip_consequence=(
            "Without email the hub cannot send alerts or invitations by email, and the store's order emails "
            "may not arrive. You can set it up later."
        ),
        labels=(("need", "Send with Resend"), ("have", "My own mail server"), ("skip", "Not yet")),
    ),
}

# The hub is the product, so it is always installed and never a question.
ALWAYS_MANAGED = ("hub",)


def components_for(farm: str | None) -> list[str]:
    """The questions for this installation: OpenPrintHQ only when it is the farm (decision 121)."""
    return [name for name in COMPONENTS if name != "openprinthq" or farm == "openprinthq"]


def check_choice(name: str, choice: str) -> None:
    info = COMPONENTS.get(name)
    if info is None:
        raise InstallerError("COMPONENT_UNKNOWN", name)
    if choice not in info.choices:
        code = "COMPONENT_NOT_SKIPPABLE" if choice == "skip" else "COMPONENT_CHOICE_INVALID"
        raise InstallerError(code, f"{name}: {choice}")


def ensure_generated_secrets(plan: Plan, store: SecretStore) -> list[str]:
    """Create the secrets a managed install needs, once. Existing values are kept, so applying again never
    changes a password a running database already uses."""
    wanted = [HUB_SESSION_SECRET, HUB_SETUP_TOKEN]
    if plan.components.get("database") and plan.components["database"].mode is Mode.MANAGED:
        wanted.append(DATABASE_PASSWORD)
    if plan.components.get("proxy") and plan.components["proxy"].mode is Mode.MANAGED:
        wanted.append(PROXY_ADMIN_PASSWORD)
    if plan.components.get("openprinthq") and plan.components["openprinthq"].mode is Mode.MANAGED:
        wanted += [OPHQ_DB_PASSWORD, OPHQ_SESSION_SECRET, OPHQ_GATEWAY_SECRET]
    shop = plan.components.get("store")
    if shop and shop.mode in (Mode.MANAGED, Mode.CONNECT):
        wanted.append(STORE_WEBHOOK_SECRET)
    if shop and shop.mode is Mode.MANAGED:
        wanted += [STORE_DB_PASSWORD, STORE_ADMIN_PASSWORD]
    if plan.components.get("auth"):
        wanted.append(AUTH_CLIENT_SECRET)
        if plan.components["auth"].mode is Mode.MANAGED:
            wanted += [AUTH_DB_PASSWORD, AUTH_SECRET_KEY, AUTH_BOOTSTRAP_TOKEN]
    created = []
    for ref in wanted:
        if not store.has(ref):
            store.put(ref, random_secrets.token_urlsafe(32))
            created.append(ref)
    shop = plan.components.get("store")
    if shop and shop.mode is Mode.MANAGED and not store.has(STORE_WOO_KEY):
        store.put(STORE_WOO_KEY, f"ck_{random_secrets.token_hex(20)}")
        store.put(STORE_WOO_SECRET, f"cs_{random_secrets.token_hex(20)}")
        created += [STORE_WOO_KEY, STORE_WOO_SECRET]
    return created


def database_url(plan: Plan, store: SecretStore) -> str:
    """The hub's database address, in the form the hub's own settings take."""
    component = plan.components.get("database")
    if component is None:
        raise InstallerError("COMPONENT_MISSING", "database")
    if component.mode is Mode.MANAGED:
        password = quote(store.get(DATABASE_PASSWORD), safe="")
        return f"postgresql+psycopg://{MANAGED_DB_USER}:{password}@{POSTGRES_HOST}:5432/{MANAGED_DB_NAME}"
    if component.mode is Mode.CONNECT and component.url:
        parts = urlsplit(component.url)
        ref = component.secret_refs.get("password")
        if ref is None or parts.username is None or parts.hostname is None:
            raise InstallerError("PLAN_INVALID", "the connected database needs a user, host and password")
        password = quote(store.get(ref), safe="")
        port = parts.port or 5432
        return (
            f"postgresql+psycopg://{quote(parts.username, safe='')}:{password}@{parts.hostname}:{port}"
            f"{parts.path or '/' + MANAGED_DB_NAME}"
        )
    raise InstallerError("COMPONENT_NOT_SKIPPABLE", "database")


def spoolman_url(plan: Plan) -> str | None:
    component = plan.components.get("spoolman")
    if component is None or component.mode is Mode.SKIP:
        return None
    if component.mode is Mode.MANAGED:
        return f"http://{SPOOLMAN_HOST}:{SPOOLMAN_PORT}"
    return (component.url or "").rstrip("/")


def hub_url() -> str:
    """The hub as the manager reaches it, on the stack network."""
    return f"http://{HUB_HOST}:{HUB_PORT}"


def proxy_mode(plan: Plan) -> Mode | None:
    component = plan.components.get("proxy")
    return component.mode if component else None


def proxy_option(plan: Plan, key: str, default: str = "") -> str:
    component = plan.components.get("proxy")
    return component.options.get(key, default) if component else default


def public(plan: Plan) -> bool:
    """Used away from home: a public name with a certificate from a public authority (V1-PROXY-01)."""
    return bool(plan.features.get("away_from_home"))


def proxy_admin_email(plan: Plan) -> str:
    return f"admin@{plan.hostnames['hub']}"


def _hub_ports(plan: Plan) -> tuple[tuple[int, int], ...]:
    # Only an existing proxy needs the hub on a host port. The managed proxy reaches it on the stack network.
    if proxy_mode(plan) is Mode.CONNECT:
        return ((int(proxy_option(plan, "hub_port", str(DEFAULT_HUB_HOST_PORT))), HUB_PORT),)
    return ()


# NPMplus registers an ACME account every time it starts without one, and stops for good if that fails.
# A hub used only at home never asks a public authority for anything, so its proxy is pointed at a name
# that cannot exist, with an account placeholder already in place (see seed_lan_proxy), and so never
# contacts Let's Encrypt or any other authority.
LAN_ACME_SERVER = "https://acme.invalid/directory"
LAN_ACME_ACCOUNT_DIR = "/data/tls/certbot/accounts/acme.invalid"


def store_mode(plan: Plan) -> Mode | None:
    component = plan.components.get("store")
    return component.mode if component else None


def store_public(plan: Plan) -> bool:
    """The store the installer runs, reached by customers from the internet through the proxy: its certificate
    is public. A tunnelled store is reached through Cloudflare, and the proxy keeps only the stack's route."""
    if store_mode(plan) is not Mode.MANAGED:
        return False
    options = plan.components["store"].options
    return options.get("public", "true") == "true" and options.get("tunnel", "false") != "true"


def dns_cloudflare(plan: Plan) -> bool:
    """Whether the installer manages this installation's DNS at Cloudflare (V2-CF)."""
    component = plan.components.get("dns")
    return component is not None and component.options.get("provider") == "cloudflare"


def needs_acme(plan: Plan) -> bool:
    """Whether the proxy asks a public authority for any certificate: the hub's when it is used away from
    home, or a public store's even when the hub is used only at home (V2-STORE-06)."""
    return proxy_option(plan, "tls", "lan") == "acme" or store_public(plan)


def acme_names(plan: Plan) -> list[str]:
    names = [plan.hostnames["hub"]] if proxy_option(plan, "tls", "lan") == "acme" else []
    if store_public(plan):
        names.append(plan.hostnames["store"])
    return names


def store_wordpress_db_env() -> dict[str, str]:
    return {
        "WORDPRESS_DB_HOST": STORE_DB_HOST,
        "WORDPRESS_DB_USER": STORE_DB_USER,
        "WORDPRESS_DB_NAME": STORE_DB_NAME,
    }


def _npmplus_env(plan: Plan) -> dict[str, str]:
    env = {
        "TZ": "Etc/UTC",
        "INITIAL_ADMIN_EMAIL": proxy_admin_email(plan),
        # Nothing shows on a name the proxy does not know.
        "INITIAL_DEFAULT_PAGE": "444",
    }
    if not needs_acme(plan):
        env["ACME_SERVER"] = LAN_ACME_SERVER
        return env
    if proxy_option(plan, "acme_server"):
        env["ACME_SERVER"] = proxy_option(plan, "acme_server")
    if proxy_option(plan, "acme_server_tls_verify") == "false":
        env["ACME_SERVER_TLS_VERIFY"] = "false"
    if proxy_option(plan, "acme_email"):
        env["ACME_EMAIL"] = proxy_option(plan, "acme_email")
    return env


def _npmplus_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    return {"INITIAL_ADMIN_PASSWORD": store.get(PROXY_ADMIN_PASSWORD)}


def _postgres_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    return {"POSTGRES_PASSWORD": store.get(DATABASE_PASSWORD)}


def auth_mode(plan: Plan) -> Mode | None:
    component = plan.components.get("auth")
    return component.mode if component else None


def oidc_issuer(plan: Plan) -> str | None:
    """Where the hub's sign-in comes from: the managed Authentik under the hub's name, or the issuer the
    connected Authentik reported."""
    from manager.authentik import issuer

    mode = auth_mode(plan)
    if mode is Mode.MANAGED:
        return issuer(auth_public_url(plan))
    if mode is Mode.CONNECT:
        return plan.components["auth"].options.get("issuer")
    return None


def mail_settings(plan: Plan) -> dict[str, str] | None:
    """How the hub and the store send email (V2-MAIL-04): host, port, user and from, or None."""
    component = plan.components.get("mail")
    if component is None or component.mode is Mode.SKIP:
        return None
    o = component.options
    return {
        "host": o.get("host", ""),
        "port": o.get("port", "587"),
        "user": o.get("user", ""),
        "from": o.get("from", ""),
    }


def mail_password(plan: Plan, store: SecretStore) -> str:
    ref = plan.components["mail"].secret_refs.get("password")
    return store.get(ref) if ref and store.has(ref) else ""


def _store_mail_env(plan: Plan) -> dict[str, str]:
    settings = mail_settings(plan)
    if settings is None:
        return {}
    from email.utils import parseaddr

    name, address = parseaddr(settings["from"])
    env = {
        "AHI_SMTP_HOST": settings["host"],
        "AHI_SMTP_PORT": settings["port"],
        "AHI_SMTP_USER": settings["user"],
        "AHI_SMTP_FROM": address,
    }
    if name:
        env["AHI_SMTP_FROM_NAME"] = name
    return env


def _store_wp_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    env = {"WORDPRESS_DB_PASSWORD": store.get(STORE_DB_PASSWORD)}
    if mail_settings(plan) is not None and mail_password(plan, store):
        env["AHI_SMTP_PASSWORD"] = mail_password(plan, store)
    return env


def _hub_env(plan: Plan) -> dict[str, str]:
    env = {"HUB_PUBLIC_URL": f"https://{plan.hostnames['hub']}"}
    settings = mail_settings(plan)
    if settings is not None:
        env.update(
            HUB_SMTP_HOST=settings["host"],
            HUB_SMTP_PORT=settings["port"],
            HUB_SMTP_USER=settings["user"],
            HUB_SMTP_FROM=settings["from"],
        )
    issuer_url = oidc_issuer(plan)
    if issuer_url:
        env.update(
            HUB_OIDC_ISSUER=issuer_url,
            HUB_OIDC_CLIENT_ID=OIDC_CLIENT_ID,
            HUB_ADMIN_GROUP="hub-admins",
            HUB_USER_GROUPS="hub-users",
        )
    return env


def _hub_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    env = {
        "HUB_DATABASE_URL": database_url(plan, store),
        "HUB_SESSION_SECRET": store.get(HUB_SESSION_SECRET),
        "HUB_SETUP_TOKEN": store.get(HUB_SETUP_TOKEN),
    }
    if oidc_issuer(plan):
        env["HUB_OIDC_CLIENT_SECRET"] = store.get(AUTH_CLIENT_SECRET)
    if mail_settings(plan) is not None and mail_password(plan, store):
        env["HUB_SMTP_PASSWORD"] = mail_password(plan, store)
    # A managed Authentik behind the managed proxy at home carries a certificate from the install's own
    # authority, which the hub must trust to talk to it (V1-PROXY-05).
    from manager.tls import CA_CERT

    if auth_mode(plan) is Mode.MANAGED and proxy_option(plan, "tls") == "lan" and store.has(CA_CERT):
        env["HUB_OIDC_CA_PEM"] = store.get(CA_CERT)
    return env


def _authentik_ports(plan: Plan) -> tuple[tuple[int, int], ...]:
    if proxy_mode(plan) is Mode.CONNECT:
        return ((int(proxy_option(plan, "auth_port", str(DEFAULT_AUTH_HOST_PORT))), AUTHENTIK_PORT),)
    return ()


def _authentik_env(plan: Plan) -> dict[str, str]:
    return {
        "AUTHENTIK_POSTGRESQL__HOST": "authentik-db",
        "AUTHENTIK_POSTGRESQL__NAME": "authentik",
        "AUTHENTIK_POSTGRESQL__USER": "authentik",
        # The first administrator, akadmin, gets this address and an API token for the installer. Its
        # password is chosen by the owner on Authentik's own page, from a one-time link the installer asks
        # Authentik for (V1-AUTH-06), so the installer never holds it.
        "AUTHENTIK_BOOTSTRAP_EMAIL": f"admin@{plan.hostnames['hub']}",
        # Served under the hub's name at /apps/auth/ (decision 133). Every link Authentik makes carries it.
        "AUTHENTIK_WEB__PATH": f"{AUTH_PATH}/",
    }


def _authentik_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    return {
        "AUTHENTIK_POSTGRESQL__PASSWORD": store.get(AUTH_DB_PASSWORD),
        "AUTHENTIK_SECRET_KEY": store.get(AUTH_SECRET_KEY),
        "AUTHENTIK_BOOTSTRAP_TOKEN": store.get(AUTH_BOOTSTRAP_TOKEN),
    }


def _authentik_db_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    return {"POSTGRES_PASSWORD": store.get(AUTH_DB_PASSWORD)}


def ophq_mode(plan: Plan) -> Mode | None:
    component = plan.components.get("openprinthq")
    return component.mode if component else None


# Everything an installation serves is under the hub's one name (decision 133): the hub at its root, and
# the stack's other apps under /apps/, a path the hub keeps free for them. The proxy in front sends each
# app's path to it, whole.
APPS_PATH = "/apps"
OPHQ_PATH = f"{APPS_PATH}/farm"
AUTH_PATH = f"{APPS_PATH}/auth"
# Authentik's embedded outpost, which forward-auth signs people in through. Authentik serves it at the root
# of the name whatever its own path (found on 2026.8), so it is the one path of the hub's name outside /apps/,
# sent to Authentik only when an app behind forward-auth (the farm) is installed.
OUTPOST_PATH = "/outpost.goauthentik.io"


def auth_public_url(plan: Plan) -> str:
    """The Authentik the installer runs, as people and the hub reach it: under the hub's name."""
    return f"https://{plan.hostnames['hub']}{AUTH_PATH}"


def auth_internal_url() -> str:
    """The same Authentik on the stack network, where the manager reaches its API."""
    return f"http://{AUTHENTIK_HOST}:{AUTHENTIK_PORT}{AUTH_PATH}"


def app_paths(plan: Plan) -> list[tuple[str, str, int]]:
    """(path, service, port) for each app this installation serves under the hub's name."""
    paths = []
    if auth_mode(plan) is Mode.MANAGED:
        paths.append((AUTH_PATH, AUTHENTIK_HOST, AUTHENTIK_PORT))
    if ophq_mode(plan) is Mode.MANAGED:
        paths.append((OPHQ_PATH, OPHQ_ROUTER_HOST, OPHQ_ROUTER_PORT))
        paths.append((OUTPOST_PATH, AUTHENTIK_HOST, AUTHENTIK_PORT))
    return paths


def ophq_internal_url() -> str:
    """The farm as the hub and the manager reach it: its router, on the stack network, at its path."""
    return f"http://{OPHQ_ROUTER_HOST}:{OPHQ_ROUTER_PORT}{OPHQ_PATH}"


def ophq_public_url(plan: Plan) -> str:
    """The farm as people open it: under the hub's name."""
    return f"https://{plan.hostnames['hub']}{OPHQ_PATH}"


def ophq_control_url() -> str:
    """The control-plane itself, past the router: only the manager uses this, to set OpenPrintHQ up."""
    return f"http://{OPHQ_CONTROL_HOST}:{OPHQ_CONTROL_PORT}"


def ophq_owner_email(plan: Plan) -> str:
    """The first OpenPrintHQ account, made its owner. With the Authentik the installer runs, that is akadmin's
    address, so the owner signing in as akadmin is that account."""
    return plan.components["openprinthq"].options.get("owner_email") or f"admin@{plan.hostnames['hub']}"


def _ophq_db_url(store: SecretStore, database: str, driver: str = "postgresql") -> str:
    password = quote(store.get(OPHQ_DB_PASSWORD), safe="")
    return f"{driver}://{OPHQ_DB_USER}:{password}@{OPHQ_DB_HOST}:5432/{database}"


def _ophq_control_env(plan: Plan) -> dict[str, str]:
    env = {
        "PORT": str(OPHQ_CONTROL_PORT),
        "OPHQ_PUBLIC_URL": ophq_public_url(plan),
        # Single-tenant mode (decision 122): one engine and one Spoolman, by address, and no Docker socket.
        "OPHQ_ENGINE_URL": f"http://{OPHQ_ENGINE_HOST}:8000",
        "OPHQ_SLICER_URL": f"http://{OPHQ_SLICER_HOST}:3000",
        "OPHQ_GO2RTC_URL": f"http://{OPHQ_GO2RTC_HOST}:1984",
        "OPHQ_OWNER_GROUP": "openprinthq-owners",
        "OPHQ_USER_GROUP": "openprinthq-users",
        "OPHQ_TZ": "Etc/UTC",
    }
    # The hub's Spoolman, so filament on hand has one record (decision 123).
    spoolman = spoolman_url(plan)
    if spoolman:
        env["OPHQ_SPOOLMAN_URL"] = spoolman
    return env


def _ophq_control_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    return {
        "DATABASE_URL": _ophq_db_url(store, OPHQ_CONTROL_DB),
        "SESSION_SECRET": store.get(OPHQ_SESSION_SECRET),
        "OPHQ_GATEWAY_SECRET": store.get(OPHQ_GATEWAY_SECRET),
    }


def _ophq_engine_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    return {"DATABASE_URL": _ophq_db_url(store, OPHQ_ENGINE_DB, "postgresql+asyncpg")}


def _router_conf_digest(plan: Plan) -> str:
    import hashlib

    from manager.ophq import router_template

    return hashlib.sha256(router_template(plan).encode()).hexdigest()[:16]


def _ophq_router_ports(plan: Plan) -> tuple[tuple[int, int], ...]:
    # As with the hub: only an existing proxy needs the router on a host port.
    if proxy_mode(plan) is Mode.CONNECT:
        return ((int(proxy_option(plan, "ophq_port", str(DEFAULT_OPHQ_HOST_PORT))), OPHQ_ROUTER_PORT),)
    return ()


CATALOGUE: dict[str, ComponentTemplate] = {
    "tunnel": ComponentTemplate(
        services=(
            ServiceTemplate(
                name="cloudflared",
                image=CLOUDFLARED_IMAGE,
                command=("tunnel", "--no-autoupdate", "run"),
                secret_env=lambda plan, store: {"TUNNEL_TOKEN": store.get(TUNNEL_TOKEN)},
            ),
        )
    ),
    "store": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=STORE_DB_HOST,
                image=STORE_DB_IMAGE,
                env=lambda plan: {
                    "MARIADB_DATABASE": STORE_DB_NAME,
                    "MARIADB_USER": STORE_DB_USER,
                    # Nothing uses the root account: the store's own user does everything it needs.
                    "MARIADB_RANDOM_ROOT_PASSWORD": "1",
                },
                secret_env=lambda plan, store: {"MARIADB_PASSWORD": store.get(STORE_DB_PASSWORD)},
                volumes=(("db", "/var/lib/mysql"),),
            ),
            ServiceTemplate(
                name=STORE_WP_HOST,
                image=WORDPRESS_IMAGE,
                env=lambda plan: {**store_wordpress_db_env(), **_store_mail_env(plan)},
                secret_env=_store_wp_secret_env,
                volumes=(("html", "/var/www/html"),),
            ),
        )
    ),
    # OpenPrintHQ in single-tenant mode. Its router signs people in through Authentik's forward-auth
    # itself (manager.ophq), so whatever proxy is in front only forwards to it, as for the hub. No service
    # here gets the Docker socket (invariant 5, decision 122).
    "openprinthq": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=OPHQ_DB_HOST,
                image=POSTGRES_IMAGE,
                env=lambda plan: {"POSTGRES_DB": OPHQ_CONTROL_DB, "POSTGRES_USER": OPHQ_DB_USER},
                secret_env=lambda plan, store: {"POSTGRES_PASSWORD": store.get(OPHQ_DB_PASSWORD)},
                # The engine's database is made by the script in "db-init" on the first start.
                volumes=(("db", "/var/lib/postgresql/data"), ("db-init", "/docker-entrypoint-initdb.d")),
            ),
            ServiceTemplate(
                name=OPHQ_SLICER_HOST,
                image=OPHQ_SLICER_IMAGE,
                env=lambda plan: {"PORT": "3000"},
                volumes=(("slicer", "/app/data"),),
            ),
            ServiceTemplate(
                name=OPHQ_ENGINE_HOST,
                image=OPHQ_ENGINE_IMAGE,
                env=lambda plan: {
                    "PORT": "8000",
                    "TZ": "Etc/UTC",
                    "SLICER_API_URL": f"http://{OPHQ_SLICER_HOST}:3000",
                },
                secret_env=_ophq_engine_secret_env,
                volumes=(("engine-data", "/app/data"), ("engine-logs", "/app/logs")),
            ),
            ServiceTemplate(
                name=OPHQ_GO2RTC_HOST,
                image=GO2RTC_IMAGE,
                # Every printer camera is a stream here, registered by the control-plane (decision 124).
                volumes=(("go2rtc", "/config"),),
            ),
            ServiceTemplate(
                name=OPHQ_CONTROL_HOST,
                image=OPHQ_CONTROL_PLANE_IMAGE,
                env=_ophq_control_env,
                secret_env=_ophq_control_secret_env,
            ),
            ServiceTemplate(
                name=OPHQ_WEB_HOST,
                image=OPHQ_WEB_IMAGE,
                env=lambda plan: {"NODE_ENV": "production"},
            ),
            ServiceTemplate(
                name=OPHQ_ROUTER_HOST,
                image=OPHQ_ROUTER_IMAGE,
                # nginx renders /etc/nginx/templates into its configuration at start, filling in the gateway
                # secret from the environment, so the secret never sits in a file.
                # Changes with the configuration, so a new one replaces the container and nginx reads it.
                env=lambda plan: {"OPHQ_ROUTER_CONF": _router_conf_digest(plan)},
                secret_env=lambda plan, store: {"OPHQ_GATEWAY_SECRET": store.get(OPHQ_GATEWAY_SECRET)},
                volumes=(("router", "/etc/nginx/templates"),),
                ports=_ophq_router_ports,
            ),
        )
    ),
    "auth": ComponentTemplate(
        services=(
            ServiceTemplate(
                name="authentik-db",
                image=POSTGRES_IMAGE,
                env=lambda plan: {"POSTGRES_DB": "authentik", "POSTGRES_USER": "authentik"},
                secret_env=_authentik_db_secret_env,
                volumes=(("db", "/var/lib/postgresql/data"),),
            ),
            ServiceTemplate(
                name=AUTHENTIK_HOST,
                image=AUTHENTIK_IMAGE,
                command=("server",),
                env=_authentik_env,
                secret_env=_authentik_secret_env,
                volumes=(("data", "/data"),),
                ports=_authentik_ports,
            ),
            # The worker gets no Docker socket: only the manager ever has it (invariant 5).
            ServiceTemplate(
                name="authentik-worker",
                image=AUTHENTIK_IMAGE,
                command=("worker",),
                env=_authentik_env,
                secret_env=_authentik_secret_env,
                volumes=(("data", "/data"),),
            ),
        )
    ),
    "proxy": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=NPMPLUS_HOST,
                image=NPMPLUS_IMAGE,
                env=_npmplus_env,
                secret_env=_npmplus_secret_env,
                volumes=(("data", "/data"),),
                # Web traffic only. The admin interface on 81 is never published (V1-PROXY-03).
                ports=((80, 80), (443, 443)),
                extra_aliases=lambda plan: tuple(sorted(set(plan.hostnames.values()))),
            ),
        )
    ),
    "database": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=POSTGRES_HOST,
                image=POSTGRES_IMAGE,
                env=lambda plan: {"POSTGRES_DB": MANAGED_DB_NAME, "POSTGRES_USER": MANAGED_DB_USER},
                secret_env=_postgres_env,
                volumes=(("data", "/var/lib/postgresql/data"),),
            ),
        )
    ),
    "spoolman": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=SPOOLMAN_HOST,
                image=SPOOLMAN_IMAGE,
                volumes=(("data", "/home/app/.local/share/spoolman"),),
            ),
        )
    ),
    "hub": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=HUB_HOST,
                image=HUB_IMAGE,
                env=_hub_env,
                secret_env=_hub_secret_env,
                volumes=(("data", "/data"), ("library", "/srv/library")),
                ports=_hub_ports,
            ),
            ServiceTemplate(
                name="hub-worker",
                image=HUB_IMAGE,
                command=("python", "-m", "app.worker"),
                env=_hub_env,
                secret_env=_hub_secret_env,
                volumes=(("data", "/data"), ("library", "/srv/library")),
                # The hub image's check asks the web server on 8080, which the worker does not run. The
                # hub's own compose file turns it off for the worker too.
                image_healthcheck=False,
            ),
        )
    ),
}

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


@dataclass(frozen=True)
class ComponentInfo:
    name: str
    title: str
    choices: tuple[str, ...]  # of "have", "need", "skip" (decision 4)
    skip_consequence: str = ""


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
    "spoolman": ComponentInfo(
        name="spoolman",
        title="Spoolman, the filament inventory",
        choices=("have", "need", "skip"),
        skip_consequence=(
            "Without Spoolman the hub keeps no filament inventory: no spool tracking, no deduction of "
            "filament used by prints, and no low-stock warnings. You can add it later."
        ),
    ),
}

# The hub is the product, so it is always installed and never a question.
ALWAYS_MANAGED = ("hub",)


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
    if plan.components.get("auth"):
        wanted.append(AUTH_CLIENT_SECRET)
        if plan.components["auth"].mode is Mode.MANAGED:
            wanted += [AUTH_DB_PASSWORD, AUTH_SECRET_KEY, AUTH_BOOTSTRAP_TOKEN]
    created = []
    for ref in wanted:
        if not store.has(ref):
            store.put(ref, random_secrets.token_urlsafe(32))
            created.append(ref)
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


def _npmplus_env(plan: Plan) -> dict[str, str]:
    env = {
        "TZ": "Etc/UTC",
        "INITIAL_ADMIN_EMAIL": proxy_admin_email(plan),
        # Nothing shows on a name the proxy does not know.
        "INITIAL_DEFAULT_PAGE": "444",
    }
    if proxy_option(plan, "tls", "lan") == "lan":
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
    """Where the hub's sign-in comes from: the managed Authentik at its own public name, or the issuer the
    connected Authentik reported."""
    from manager.authentik import issuer

    mode = auth_mode(plan)
    if mode is Mode.MANAGED:
        return issuer(f"https://{plan.hostnames['auth']}")
    if mode is Mode.CONNECT:
        return plan.components["auth"].options.get("issuer")
    return None


def _hub_env(plan: Plan) -> dict[str, str]:
    env = {"HUB_PUBLIC_URL": f"https://{plan.hostnames['hub']}"}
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
    }


def _authentik_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    return {
        "AUTHENTIK_POSTGRESQL__PASSWORD": store.get(AUTH_DB_PASSWORD),
        "AUTHENTIK_SECRET_KEY": store.get(AUTH_SECRET_KEY),
        "AUTHENTIK_BOOTSTRAP_TOKEN": store.get(AUTH_BOOTSTRAP_TOKEN),
    }


def _authentik_db_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    return {"POSTGRES_PASSWORD": store.get(AUTH_DB_PASSWORD)}


CATALOGUE: dict[str, ComponentTemplate] = {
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

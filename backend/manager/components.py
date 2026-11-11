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

HUB_IMAGE = (
    "ghcr.io/norjms/artisan-hub:pr-8@sha256:33e1576dac7f2e9b7614485c3f8c68017527e57426e81d9f65bc4b4b1f629dd5"
)
POSTGRES_IMAGE = (
    "postgres:16.15-alpine@sha256:aa6cb33cf4c19c765cefcf48d96176258800870a9a1e930ad126200f9d825139"
)
SPOOLMAN_IMAGE = (
    "ghcr.io/donkie/spoolman:0.27.1@sha256:1ebb4f6a62c2e72a07f18b07ebfdbd96322f5bc2eb72570af3088f68d7c393b1"
)

# Aliases on the stack network. The hub reaches the others by these names.
POSTGRES_HOST = "postgres"
SPOOLMAN_HOST = "spoolman"
HUB_HOST = "hub"
HUB_PORT = 8080
SPOOLMAN_PORT = 8000
MANAGED_DB_NAME = "hub"
MANAGED_DB_USER = "hub"

DATABASE_PASSWORD = "secret:database.password"
HUB_SESSION_SECRET = "secret:hub.session_secret"
HUB_SETUP_TOKEN = "secret:hub.setup_token"
HUB_API_KEY = "secret:hub.api_key"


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


def _postgres_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    return {"POSTGRES_PASSWORD": store.get(DATABASE_PASSWORD)}


def _hub_env(plan: Plan) -> dict[str, str]:
    return {"HUB_PUBLIC_URL": f"https://{plan.hostnames['hub']}"}


def _hub_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    return {
        "HUB_DATABASE_URL": database_url(plan, store),
        "HUB_SESSION_SECRET": store.get(HUB_SESSION_SECRET),
        "HUB_SETUP_TOKEN": store.get(HUB_SETUP_TOKEN),
    }


CATALOGUE: dict[str, ComponentTemplate] = {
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
            ),
            ServiceTemplate(
                name="hub-worker",
                image=HUB_IMAGE,
                command=("python", "-m", "app.worker"),
                env=_hub_env,
                secret_env=_hub_secret_env,
                volumes=(("data", "/data"), ("library", "/srv/library")),
            ),
        )
    ),
}

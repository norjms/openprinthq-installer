"""The manual install guide for v1, generated from the installer's own definitions (decision 73, V1-DOC-01).

The installer is paid and the hub is open, so everything the installer does has to be possible by hand.
This guide is made from the same definitions the installer runs: the components and their pinned images,
settings and volumes, the order apply brings them up in, and every guide-and-verify step. A change to any
of them changes the guide, and the golden file shows it.

No secret appears: settings that hold one are shown as a description of the value to generate.
"""

from collections.abc import Iterable

from manager import components as comp
from manager.apply.engine import ServiceTemplate
from manager.apply.runner import PHASES
from manager.config import PRODUCT_NAME
from manager.plan import Component, Farm, Mode, Plan
from manager.secrets import SecretStore
from manager.steps.base import Step
from manager.steps.manual import render_step

EXAMPLE_HUB = "hub.example.org"
EXAMPLE_AUTH = f"{EXAMPLE_HUB}{comp.AUTH_PATH}"
EXAMPLE_FARM = f"{EXAMPLE_HUB}{comp.OPHQ_PATH}"

# How to do each apply phase by hand. Every phase must have one (the test checks), so a new phase cannot
# ship without its manual counterpart.
PHASE_MANUAL: dict[str, str] = {
    "secrets": (
        "Generate a long random value for every setting below shown as a secret, for example with "
        "`openssl rand -base64 36`, and keep them somewhere safe. For a hub used only at home, also make "
        "a certificate authority limited to your own domain and a certificate for the hub's and "
        "Authentik's names from it, for the last step."
    ),
    "images": (
        "Pull each image by the exact digest in the table, so you run what the installer was tested with."
    ),
    "network": (
        "Create one private bridge network for the stack, for example "
        "`docker network create artisanhub`. Every container joins it under the alias in the table; "
        "nothing but the proxy publishes a port."
    ),
    "database": (
        "Start PostgreSQL with its volume and wait until it accepts connections. If you bring your own "
        "PostgreSQL instead, create a role and database for the hub owned by that role."
    ),
    "spoolman": "Start Spoolman with its volume and wait until /api/v1/info answers.",
    "auth": (
        "Start Authentik's database, then its server and worker, with the settings below. Never give the "
        "worker the Docker socket. The first start runs Authentik's migrations and takes a few minutes."
    ),
    "auth_config": (
        "Authentik's first start gives akadmin the API token you generated and no password, and with a "
        "bootstrap token it keeps its initial setup page closed. To choose that password, run "
        "`docker exec artisanhub-auth-authentik-server ak create_recovery_key 30 akadmin`. Within 30 "
        f"minutes, open the path it prints on Authentik's address, such as `https://{EXAMPLE_AUTH}"
        "/recovery/use-token/...`, and set the password under Directory, Users. Then create the "
        "groups hub-admins and hub-users, an OAuth2/OpenID provider for the hub (confidential, client ID "
        f"`{comp.OIDC_CLIENT_ID}`, the client secret you generated, redirect URI "
        f"`https://{EXAMPLE_HUB}/auth/callback`, the default implicit-consent authorization flow) and an "
        "application using it. Put akadmin in hub-admins: the first person in that group to sign in becomes "
        "the hub's owner. The blueprint the installer offers for an existing Authentik does the same."
    ),
    "openprinthq": (
        "Only when OpenPrintHQ is the farm and you want it installed too, as ArtisanHub Farm at "
        f"`https://{EXAMPLE_FARM}`. In Authentik, create the groups openprinthq-owners and "
        "openprinthq-users and put akadmin in openprinthq-owners, then a proxy provider in forward-auth "
        f"(single application) mode for `https://{EXAMPLE_HUB}`, an application using it with the launch URL "
        f"`https://{EXAMPLE_FARM}/`, and add that provider to the embedded outpost, whose Authentik "
        "address is "
        f"`https://{EXAMPLE_AUTH}/`. Put the router configuration below in the router's template volume and "
        "the engine's database script in the database's init volume, then start the farm's containers. "
        "Make its owner by sending `POST /api/instance/claim` to the control-plane on the stack network "
        "with the headers `X-ophq-gateway` (the gateway secret) and `X-authentik-email` (akadmin's "
        "address), and an API key for the hub with `POST /api/api-keys` and the scope control."
    ),
    "hub": "Start the hub and its worker with the settings below and wait until /healthz reports ready.",
    "hub_setup": (
        "Open the hub. With no one set up yet it asks for the setup token you generated, the print farm "
        "(Legacy farm or OpenPrintHQ, fixed from then on) and the workspace name. The hub's setup API, "
        "POST /api/setup/v1/initialize, does the same."
    ),
    "connections": (
        "In the hub's settings, connect Spoolman at its address on the stack network and test it. With "
        f"ArtisanHub Farm installed, connect it too as OpenPrintHQ: address `{comp.ophq_internal_url()}`, "
        f"public address `https://{EXAMPLE_FARM}`, use as farm on, and the API key; then test it."
    ),
    "proxy": "Start the reverse proxy, publishing ports 80 and 443 only.",
    "proxy_host": (
        "Route the hub's name to the hub on port 8080, with its certificate: from Let's Encrypt for a hub "
        "used away from home, or from your own authority for one used at home. Send the path "
        f"{comp.AUTH_PATH} of that name to Authentik on port 9000, and with ArtisanHub Farm the path "
        f"{comp.OPHQ_PATH} to the farm's router on port 80, each whole. Allow uploads of any size."
    ),
    "dns": (
        "For names reached from the internet, add an A record for each pointing at your home's public "
        "address: the hub's not proxied by Cloudflare, since uploads never go through it, and a store's "
        "proxied. With Cloudflare, an API token that may edit DNS lets the proxy prove each name by a "
        "DNS record instead of on port 80."
    ),
    "tunnel": (
        "For a store behind a router that cannot forward ports: make a Cloudflare Tunnel, give it a public "
        "hostname for the store's name with the service http://store-wordpress:80, and run cloudflared with "
        "the tunnel's token on the same network."
    ),
    "store": (
        "For a store of your own: run MariaDB and WordPress on the same network, route the store's own "
        "name to WordPress on port 80 with its certificate, then with WP-CLI install WordPress at that name, "
        f"install WooCommerce {comp.WOOCOMMERCE_VERSION}, set the store's country, currency, units and "
        "taxes, turn on pretty permalinks, and put the hub's connector in wp-content/mu-plugins. In "
        "WooCommerce make "
        "a Read/Write REST key and order.created and order.updated webhooks to the hub's /hooks/woo with a "
        "secret, then give the hub the store's address, the key, the secret and the webhook secret in its "
        "settings. For a store you already run, do only the last two."
    ),
}


class _Placeholders(SecretStore):
    """Stands in for the secrets, so the guide shows what each value is rather than a value."""

    def get(self, ref: str) -> str:
        return f"<secret: {ref.removeprefix('secret:')}>"

    def has(self, ref: str) -> bool:
        return True


def example_plan() -> Plan:
    """A full install: everything the installer can run, at home, with Authentik beside the hub."""
    return Plan(
        install_id="example",
        farm=Farm.OPENPRINTHQ,
        workspace_name="My workshop",
        hostnames={"hub": EXAMPLE_HUB},
        components={
            "hub": Component(mode=Mode.MANAGED),
            "database": Component(mode=Mode.MANAGED),
            "spoolman": Component(mode=Mode.MANAGED),
            "auth": Component(mode=Mode.MANAGED),
            "openprinthq": Component(mode=Mode.MANAGED, options={"owner_email": f"admin@{EXAMPLE_HUB}"}),
            "proxy": Component(mode=Mode.MANAGED, options={"tls": "lan"}),
        },
        features={"away_from_home": False},
    )


def _services(plan: Plan) -> list[tuple[str, ServiceTemplate]]:
    order = ("database", "spoolman", "auth", "openprinthq", "hub", "proxy")
    return [(name, service) for name in order for service in comp.CATALOGUE[name].services]


def _cell(value: str) -> str:
    return value.replace("|", "\\|")


def render_install_guide(steps: Iterable[Step], plan: Plan | None = None) -> str:
    plan = plan or example_plan()
    secrets = _Placeholders()
    lines = [
        "# Installing ArtisanHub by hand",
        "",
        f"Generated from the {PRODUCT_NAME}'s own definitions: the same components, settings, order and "
        "checks it uses. Follow it to install the open hub without the installer. The example uses "
        f"`{EXAMPLE_HUB}` for the hub, with Authentik at `{EXAMPLE_AUTH}`, a hub used at home, and every "
        "component run alongside the hub; leave out any component you already run.",
        "",
        "## What you are building",
        "",
        "| Container | Alias on the network | Image | Volumes | Published ports |",
        "|---|---|---|---|---|",
    ]
    for name, service in _services(plan):
        volumes = ", ".join(
            f"`artisanhub-{name}-{suffix}` at `{target}`" for suffix, target in service.volumes
        )
        ports = service.ports(plan) if callable(service.ports) else service.ports
        published = ", ".join(str(host) for host, _ in ports) or "none"
        lines.append(
            f"| `artisanhub-{name}-{service.name}` | `{service.name}` | `{service.image}` | "
            f"{volumes or 'none'} | {published} |"
        )
    lines += ["", "## In this order", ""]
    for number, (phase, title) in enumerate(PHASES, start=1):
        lines.append(f"{number}. **{title}.** {PHASE_MANUAL[phase]}")
    lines += ["", "## Settings for each container", ""]
    for name, service in _services(plan):
        lines += [f"### `artisanhub-{name}-{service.name}`", ""]
        if service.command:
            lines += [f"Command: `{' '.join(service.command)}`", ""]
        plain = service.env(plan)
        hidden = service.secret_env(plan, secrets)
        if not plain and not hidden:
            lines += ["No settings.", ""]
            continue
        lines += ["| Setting | Value |", "|---|---|"]
        for key, value in sorted(plain.items()):
            lines.append(f"| `{key}` | `{_cell(value)}` |")
        for key, value in sorted(hidden.items()):
            if key == "HUB_DATABASE_URL":
                value = (
                    f"postgresql://{comp.MANAGED_DB_USER}:<secret: database.password>@{comp.POSTGRES_HOST}"
                    f":5432/{comp.MANAGED_DB_NAME}"
                )
            elif key == "HUB_OIDC_CA_PEM":
                value = "<your certificate authority's certificate, in PEM>"
            elif key == "DATABASE_URL" and service.name in (comp.OPHQ_CONTROL_HOST, comp.OPHQ_ENGINE_HOST):
                database = (
                    comp.OPHQ_CONTROL_DB if service.name == comp.OPHQ_CONTROL_HOST else comp.OPHQ_ENGINE_DB
                )
                scheme = "postgresql" if service.name == comp.OPHQ_CONTROL_HOST else "postgresql+asyncpg"
                value = (
                    f"{scheme}://{comp.OPHQ_DB_USER}:<secret: openprinthq.db_password>@{comp.OPHQ_DB_HOST}"
                    f":5432/{database}"
                )
            lines.append(f"| `{key}` | {_cell(value)} |")
        lines.append("")
    if comp.ophq_mode(plan) is Mode.MANAGED:
        from manager import ophq

        lines += [
            "## ArtisanHub Farm's router configuration",
            "",
            f"Put this in the router's template volume as `{ophq.ROUTER_TEMPLATE}`. nginx fills in the "
            "gateway secret from the router's settings when it starts. It sends everyone through "
            "Authentik's forward-auth, except requests that carry an OpenPrintHQ API key and print-host "
            "uploads, which OpenPrintHQ checks itself.",
            "",
            "```nginx",
            ophq.router_template(plan).rstrip("\n"),
            "```",
            "",
            f"And this in the database's init volume as `{ophq.DB_INIT}`:",
            "",
            "```sql",
            ophq.db_init().rstrip("\n"),
            "```",
            "",
        ]
    lines += [
        "## Checks",
        "",
        "These are the checks the installer runs, with what each needs. Do the same by hand.",
        "",
    ]
    for current in steps:
        lines += render_step(current, level=3)
    return "\n".join(lines).rstrip("\n") + "\n"

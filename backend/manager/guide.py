"""The manual install guide for v1, generated from the installer's own definitions (decision 73, V1-DOC-01).

The installer is closed and the hub is open, so everything the installer does has to be possible by hand.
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
        "a certificate authority limited to your own domain and a certificate for the hub's name from it, "
        "for the proxy. Authelia also needs an RSA key to sign with: "
        "`openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048`."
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
        f"Start PostgreSQL {comp.POSTGRES_VERSION} with its volume and wait until it accepts connections. As "
        "its superuser, create a role with a password and a database it owns for each of: the hub (hub), "
        "Authelia (authelia), LLDAP (lldap), and with OpenPrintHQ Farm, ophq owning both ophq_control and "
        "ophq_engine. If you bring your own PostgreSQL for the hub, it must be version "
        f"{comp.POSTGRES_MIN_MAJOR} or newer: create the hub's role and database there instead; the others "
        "stay here."
    ),
    "spoolman": "Start Spoolman with its volume and wait until /api/v1/info answers.",
    "auth": (
        "Start LLDAP with the settings below. Signed in to its web page on the stack network as admin, "
        "create "
        "the groups hub-admins, hub-users, hub-owners, openprinthq-owners, openprinthq-users and "
        "orcaslicer-users; the "
        "user hub, in "
        "lldap_admin, and the user authelia, in lldap_strict_readonly, each with the password you generated; "
        f"and the owner's user, owner, with the address admin@{EXAMPLE_HUB}, in hub-admins and hub-users "
        "(and "
        "openprinthq-owners with OpenPrintHQ Farm)."
    ),
    "auth_config": (
        "Put the configuration below in Authelia's volume as configuration.yml, with your secrets in place "
        "of "
        "the placeholders, and start Authelia. Wait until /api/health under its path answers. The hub signs "
        "people in through it; the first person in hub-admins to sign in becomes the hub's owner. Its "
        '"Forgot your password?" opens the hub\'s own reset page, /account/password, which emails a '
        "one-time link when the hub's mail is set up; Authelia's own reset stays off."
    ),
    "openprinthq": (
        "Only when OpenPrintHQ Farm is the farm and you want it installed too, at "
        f"`https://{EXAMPLE_FARM}`. Put the router configuration below in the router's template volume, then "
        "start the farm's containers. Make its owner by sending `POST /api/instance/claim` to the "
        "control-plane on the stack network with the headers `X-ophq-gateway` (the gateway secret) and "
        "`X-authentik-email` (the owner's address), and an API key for the hub with `POST /api/api-keys` and "
        "the scope control. Load the farm's printer catalog, `farm/db/control-framework/ctl_framework.sql` "
        "in norjms/openprinthq, into the `ophq_engine` database as the farm's role (`psql -f`): Add a "
        "printer lists its models. Load it again after each update of the farm."
    ),
    "link": (
        "With the farm, start the Link server, `ghcr.io/norjms/openprinthq-link-server`, with a volume "
        "at /data, `LINK_ADMIN_TOKEN` set to a token you generated, and NET_ADMIN as its only capability. "
        f"Send /link of the hub's name to its port {comp.LINK_PORT}, whole. Then, in each of the farm's "
        f"engine, go2rtc and control-plane containers, as root: `ip route replace {comp.LINK_PREFIX} via "
        "<the Link server's address>`, again whenever one restarts. Wait until its API answers /healthz on "
        f"port {comp.LINK_API_PORT}."
    ),
    "orcaslicer": (
        "Only if you want OrcaSlicer in your browser, on an amd64 machine: start "
        "`ghcr.io/norjms/openprinthq-orcaslicer` (linuxserver.io's OrcaSlicer image in OpenPrintHQ's look), "
        "at the same OrcaSlicer version as the farm's slicing service, with `SUBFOLDER=/apps/orcaslicer/`, "
        "`HARDEN_DESKTOP=true`, `DASHBOARD=artisanhub-dashboard`, 1 GB of shared memory and a volume at "
        "/config. Set `SELKIES_FILE_TRANSFERS=upload,download` and `SELKIES_UI_SIDEBAR_SHOW_FILES=true` so "
        "people can upload models from their computer and download what they make (with `HARDEN_DESKTOP` "
        "the image turns that off unless you set them; the hub's Settings has the other choices). It has no "
        "sign-in of its own: have your proxy ask Authelia (forward-auth at "
        "/authelia/api/authz/forward-auth) before it, send /apps/orcaslicer to it whole, and never publish "
        "its port. Authelia lets in hub-admins and openprinthq-owners there, and who is in both "
        "orcaslicer-users and hub-users; give the hub "
        "`HUB_ORCASLICER_GROUP=orcaslicer-users` so its owner can add people to that group from People. "
        "Anyone using it is inside it, so put it on a Docker network of its own, created with `--internal` "
        "(no route to the internet), never on the stack network, and set `SELKIES_MODE=websockets` and "
        "`SELKIES_ENABLE_DUAL_MODE=false` (the picture then needs only the websocket your proxy forwards). "
        "Join only your proxy to that network as well, with the hub's name as its alias there. Have the "
        "proxy refuse requests from that network's subnet (`docker network inspect`) on the hub's name, all "
        "but /apps/farm/printhost/, and serve /apps/farm/printhost/ to that subnet alone over plain HTTP on "
        "a port of its own that you never publish (the installer uses 8480); give the farm's control-plane "
        "that address as `OPHQ_ORCASLICER_PRINTHOST_URL`, such as "
        "`http://<hub name>:8480/apps/farm/printhost`."
    ),
    "laser": (
        "Only with Laser Crafting: start OpenPrintHQ Laser, `ghcr.io/norjms/openprinthq-laser`, with no "
        "volume. It has no sign-in of its own: have your proxy ask Authelia (forward-auth at "
        "/authelia/api/authz/forward-auth) before it, send /apps/laser to it whole on port 80, and never "
        "publish its port. Authelia lets in hub-admins and hub-users there. "
        "Turn Laser Crafting on in the hub "
        "(Settings, Crafts). Wait until /apps/laser/healthz answers."
    ),
    "hub": "Start the hub and its worker with the settings below and wait until /healthz reports ready.",
    "models": (
        "Start the model library, `ghcr.io/norjms/gyroidhub`, with the hub's library volume mounted "
        "read-only at /library, a volume at /app/data and `AHI_BASE_PATH=/apps/models`. Give it a client of "
        "its own at Authelia (redirect `/apps/models/api/auth/oidc/callback` under the hub's name) and the "
        "`AHI_SETTING_OIDC_*` settings for it, have your proxy ask Authelia (forward-auth at "
        "/authelia/api/authz/forward-auth, passing Remote-User on) before it, and send /apps/models to it "
        "whole. Authelia lets in hub-admins and hub-users there. Wait until "
        "/apps/models/healthz answers."
    ),
    "hub_setup": (
        "Open the hub. With no one set up yet it asks for the setup token you generated and the shop's "
        "name, and records OpenPrintHQ Farm as its print farm. The hub's setup API, "
        "POST /api/setup/v1/initialize, does the same."
    ),
    "connections": (
        "In the hub's settings, connect Spoolman at its address on the stack network and test it. With "
        "OpenPrintHQ Farm installed, connect it too as OpenPrintHQ Farm: address "
        f"`{comp.ophq_internal_url()}`, "
        f"public address `https://{EXAMPLE_FARM}`, use as farm on, and the API key; then test it."
    ),
    "proxy": (
        "Put the Caddyfile below in Caddy's config volume, with the certificate files beside it for a hub "
        "used at home, and start Caddy, publishing ports 80 and 443 only. It sends the hub's name to the "
        "hub, "
        f"the path {comp.AUTH_PATH} to Authelia, {comp.MODELS_PATH} to the model library and, with "
        f"OpenPrintHQ Farm, {comp.OPHQ_PATH} to the farm's router, each whole, and allows uploads of any "
        f"size. It also sends {comp.MANAGE_PATH} to the installer on the stack network, port "
        f"{comp.MANAGER_PORT}, after asking Authelia (hub-admins, and whoever is in both hub-owners and "
        "hub-users), with the header X-Ahi-Manage set to a secret you generated and gave the installer."
    ),
    "proxy_host": (
        "Open the hub's /healthz and Authelia's /api/health at the hub's name, through the proxy, and check "
        "each name's certificate: from Let's Encrypt for a name used away from home, or from your own "
        "authority for one used at home."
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
    """A full install: everything the installer can run, at home, with Authelia and LLDAP beside the hub."""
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
            "directory": Component(mode=Mode.MANAGED),
            "models": Component(mode=Mode.MANAGED),
            "openprinthq": Component(mode=Mode.MANAGED, options={"owner_email": f"admin@{EXAMPLE_HUB}"}),
            "link": Component(mode=Mode.MANAGED),
            "proxy": Component(mode=Mode.MANAGED, options={"tls": "lan"}),
        },
        features={"away_from_home": False},
    )


def _services(plan: Plan) -> list[tuple[str, ServiceTemplate]]:
    order = ("database", "spoolman", "directory", "auth", "openprinthq", "link", "hub", "proxy")
    return [(name, service) for name in order for service in comp.CATALOGUE[name].services]


def _cell(value: str) -> str:
    return value.replace("|", "\\|")


def render_install_guide(steps: Iterable[Step], plan: Plan | None = None) -> str:
    plan = plan or example_plan()
    secrets = _Placeholders()
    lines = [
        "# Installing OpenPrintHQ by hand",
        "",
        f"Generated from the {PRODUCT_NAME}'s own definitions: the same components, settings, order and "
        "checks it uses. Follow it to install the open hub without the installer. The example uses "
        f"`{EXAMPLE_HUB}` for the hub, with Authelia at `{EXAMPLE_AUTH}`, a hub used at home, and every "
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
        image = service.image(plan) if callable(service.image) else service.image
        published = ", ".join(str(host) for host, _ in ports) or "none"
        lines.append(
            f"| `artisanhub-{name}-{service.name}` | `{service.name}` | `{image}` | "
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
                    f"{scheme}://{comp.OPHQ_DB_USER}:<secret: openprinthq.db_password>@{comp.POSTGRES_HOST}"
                    f":5432/{database}"
                )
            lines.append(f"| `{key}` | {_cell(value)} |")
        lines.append("")
    if comp.ophq_mode(plan) is Mode.MANAGED:
        from manager import ophq

        lines += [
            "## OpenPrintHQ Farm's router configuration",
            "",
            f"Put this in the router's template volume as `{ophq.ROUTER_TEMPLATE}`. nginx fills in the "
            "gateway secret from the router's settings when it starts. It sends everyone through "
            "Authelia's forward-auth, except requests that carry a farm API key and print-host "
            "uploads, which OpenPrintHQ Farm checks itself.",
            "",
            "```nginx",
            ophq.router_template(plan).rstrip("\n"),
            "```",
            "",
        ]
    from manager import authelia, caddy

    lines += [
        "## Authelia's configuration",
        "",
        f"Put this in Authelia's volume as `{authelia.CONFIG_FILE}`, with your secrets in place of the "
        "placeholders.",
        "",
        "```yaml",
        authelia.configuration(plan, secrets).rstrip("\n"),
        "```",
        "",
        f"Beside it, `{authelia.INSTALL_FILE}` gives the sign-in page the installation's name:",
        "",
        "```json",
        authelia.install_info(plan).rstrip("\n"),
        "```",
        "",
        "## Caddy's configuration",
        "",
        f"Put this in Caddy's config volume as `{caddy.CADDYFILE}`, with `{caddy.LAN_CERT}` (the hub's "
        "certificate"
        f" followed by your authority's) and `{caddy.LAN_KEY}` beside it for a hub used at home. The "
        "`handle_errors` block shows a page of your own when the hub does not answer: put it beside the "
        "Caddyfile as `error.html`, or leave the block out.",
        "",
        "```",
        caddy.caddyfile(plan, secrets).rstrip("\n"),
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

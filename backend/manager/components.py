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

from manager import desktop_apps, desktop_mounts, egress
from manager.apply.engine import ComponentTemplate, NetworkTemplate, ServiceTemplate
from manager.desktop_apps import CATALOG as APP_CATALOG
from manager.desktop_apps import DesktopApp
from manager.errors import InstallerError
from manager.plan.models import Mode, Plan, desktop_key
from manager.secrets import SecretStore

HUB_IMAGE = "ghcr.io/norjms/openprinthq:sha-0d765c2@sha256:d53a4b259c01efbd711db50c875d9449691d3b1dbc88bfdd88c1767a7ba6c72d"  # noqa: E501
POSTGRES_IMAGE = "ghcr.io/norjms/openprinthq-postgres:16.16@sha256:ace5e8cd95e42521828490f1226d745d84a8b441f501b714f6ffafb97985677b"  # noqa: E501
# The PostgreSQL the installer runs, read from its pinned image so the screens never disagree with it (B28,
# round 39), and the oldest major version accepted for a database the user already runs: the one the hub is
# built and tested on.
POSTGRES_VERSION = POSTGRES_IMAGE.split("@", 1)[0].rsplit(":", 1)[1].split("-", 1)[0]
POSTGRES_MIN_MAJOR = int(POSTGRES_VERSION.split(".", 1)[0])
# Signing in (round 29): Authelia, the OpenID Connect provider and forward-auth, with LLDAP as its directory.
# The image is the sign-in (norjms/openprinthq-auth-portal): the Authelia release its tag names, with
# its web portal converted to the OpenPrintHQ look by a script and nothing else changed (V2-SIGN-01).
AUTHELIA_IMAGE = "ghcr.io/norjms/openprinthq-auth-portal:4.39.28@sha256:80e0824c17f0bd5523aef655acff12421ceb72627355153cd019badd0ac5ab68"  # noqa: E501
# Authelia's sessions, kept in Valkey (BSD-3-Clause, the Redis fork) so a restart of Authelia or of the
# machine no longer ends everyone's sign-in to the desktops and the farm while the hub's own lasts.
AUTH_SESSIONS_IMAGE = (
    "valkey/valkey:9.1.5-alpine@sha256:c2047d12bffb8c00e1aafbb2b64322250bc3ca09a3da7e0cb740d678969e94bc"  # noqa: E501
)
LLDAP_IMAGE = "ghcr.io/norjms/openprinthq-lldap:0.6.4@sha256:b9de555329cf2fd87f725c977ab14a2174bbe5653407ddd1be74ffc7652899c3"  # noqa: E501
# The managed proxy (round 29): Caddy with the Cloudflare DNS module, for certificates proven by a DNS record
# (V2-CF-03). Built in openprinthq (caddy/) with current libraries, since the ready-made image keeps those of
# its month.
CADDY_IMAGE = "ghcr.io/norjms/openprinthq-caddy:sha-944e345@sha256:fe55fb45f4ed6076e6570d92ba4645a662e8770dd7b2e87476ac0857e7fe5790"  # noqa: E501
# Backups to S3-compatible storage or SFTP go through rclone (round 29).
# The model files' copies beside the backups are restic's (manager.library): its makers' release with the
# system's updates and the current Go, built in openprinthq (outside/restic).
RESTIC_IMAGE = "ghcr.io/norjms/openprinthq-restic:sha-1ba28e3@sha256:fd3eb3185b2efae7db3e299c2f0563c4d1f08615f0b99d0a01e8e9ef730be61f"  # noqa: E501
RCLONE_IMAGE = "rclone/rclone:1.76.1@sha256:62dae32d3bf7a5d665b6bdb184ae8a154f94a4ef3481de0172d9f25768166134"
SPOOLMAN_IMAGE = "ghcr.io/norjms/openprinthq-spoolman:0.27.1@sha256:45e1e22340aa53c2030d4775502b5144946efb5fec3a330e74b4110a7a9cbaba"  # noqa: E501
# OpenPrintHQ Farm, the installed print farm (decisions 121, 122 and 128): OpenPrintHQ's single-tenant
# mode, from farm/ in the public norjms/openprinthq, whose web image is built to be served at /farm. The
# engine is OpenPrintHQ's own, plus the slicing service and go2rtc it runs with.
OPHQ_CONTROL_PLANE_IMAGE = "ghcr.io/norjms/openprinthq-farm-control-plane:sha-4c99fa9@sha256:04a7d8864e6c57df5e06d7777f5bd8c364aa534c748bd4e144125fd807105d9d"  # noqa: E501
OPHQ_WEB_IMAGE = "ghcr.io/norjms/openprinthq-farm-web:sha-0d765c2@sha256:59c7b2f915db5132623f3bb04849008764e4074880cdecf3b7ba85f83af38107"  # noqa: E501
OPHQ_ROUTER_IMAGE = "ghcr.io/norjms/openprinthq-farm-router:sha-0e385f8@sha256:4e8516de3d4d0736a9e6b9d9e98c47bdba1452fa9ad91336032b56a481652a1a"  # noqa: E501
OPHQ_ENGINE_IMAGE = "ghcr.io/norjms/openprinthq-engine:sha-edea400@sha256:af243420a9efaf4d94d7f20218cd1982210b05638f484e22acec31be400a6725"  # noqa: E501
# OrcaSlicer (round 30): one version for both of its images, the farm's slicing service (its command line,
# built by OpenPrintHQ Farm from the official release, unmodified) and the optional desktop in the browser
# (linuxserver.io's image in OpenPrintHQ's look, norjms/openprinthq-orcaslicer, tagged with the linuxserver.io
# release it is built from; the retheme). tools/orcaslicer_bump.py moves the version and both digests
# together, and a test refuses two versions.
ORCASLICER_VERSION = "2.6.0"
OPHQ_SLICER_IMAGE = f"ghcr.io/norjms/openprinthq-farm-slicer:{ORCASLICER_VERSION}@sha256:6d2c1854c4f8e23f9c3e2c8c4cbf3baece7b36d8393e41a063ca9fa6ddeec5f4"  # noqa: E501
# The model library (round 34): gyroidhub, GyroidVault's latest release converted for OpenPrintHQ by a script
# (norjms/gyroidhub), built from its release tag by openprinthq-deploy's build/release.sh.
GYROIDHUB_IMAGE = (
    "ghcr.io/norjms/gyroidhub:2.5.0@sha256:286101cd99774d18a2df99229355e6fe9c788eff469bce218ee267902838811a"  # noqa: E501
)
# Link (B33): the Link server, which printer sites connect out to (norjms/openprinthq-link, built by
# openprinthq-deploy's build/release.sh link-server).
LINK_SERVER_IMAGE = "ghcr.io/norjms/openprinthq-link-server:sha-9b9f7a5@sha256:b38cb707a38d891cc6bd02f0bb68ab4add8d698a8e0a2c942c7eefcf4bf84afd"  # noqa: E501
# The site connector people run at a printer site, pulled there by its latest tag.
LINK_SITE_IMAGE = "ghcr.io/norjms/openprinthq-link:latest"
# OpenPrintHQ Laser (crafts): built by openprinthq-deploy build/release.sh laser.
LASER_IMAGE = "ghcr.io/norjms/openprinthq-laser:sha-7adbf05@sha256:3f1b6b1c281d31092d7ecf93cac6bd5d77b04361b244a7cc92ad5283cbc4db1b"  # noqa: E501
# OpenSCAD for the hub's adjustable models, a program of its own beside the hub: built from openprinthq's
# openscad/ by openprinthq-deploy build/release.sh openscad.
OPENSCAD_IMAGE = "ghcr.io/norjms/openprinthq-openscad:sha-0e385f8@sha256:e96983cf9a34f351ad174534487a5a0c1701a50667d2473a652ab0aace3f5ab3"  # noqa: E501
LINK_RELEASES_URL = "https://github.com/norjms/openprinthq-link/releases/latest"
# The desktop apps besides OrcaSlicer (manager.desktop_apps): built from openprinthq-desktops by
# openprinthq-deploy build/release.sh desktop-<app>, tagged with the linuxserver.io release it is built
# from.
BAMBUSTUDIO_IMAGE = "ghcr.io/norjms/openprinthq-bambustudio:02.09.02.62-ls183@sha256:7ed4cbbb8260fcc84e31f41ba87bb78bff5b48593e3dcc51bbe429375e0a2808"  # noqa: E501
PRUSASLICER_IMAGE = "ghcr.io/norjms/openprinthq-prusaslicer:2.9.2@sha256:469cbeb9d93555265cd30e654ec8525bdaea1ae3d9fbf7cf8f7514d30463e790"  # noqa: E501
CREALITYPRINT_IMAGE = "ghcr.io/norjms/openprinthq-crealityprint:7.3.3@sha256:297742e50d91fc7db0c8aef271d445e6351f6c995b8713aa533da1ee6c46f7a0"  # noqa: E501
# The Wine apps' images hold Wine, not the vendor's software, which each desktop downloads from the vendor
# when it first starts (openprinthq-desktops common/wine); the tag is the vendor version that start installs.
BAMBUSUITE_IMAGE = "ghcr.io/norjms/openprinthq-bambusuite:1.05.00.00@sha256:77d302fb0dc6c8c7564cccea424a61ebd74ef1ae6bb1dc74992ef98d6e142e92"  # noqa: E501
XTOOLSTUDIO_IMAGE = "ghcr.io/norjms/openprinthq-xtoolstudio:1.11.9@sha256:3dab4d6521aab343165a46ac1024af2454e4464b36e19d9716ce1acb4b7ddf21"  # noqa: E501
EUFYMAKESTUDIO_IMAGE = "ghcr.io/norjms/openprinthq-eufymakestudio:5.1.3@sha256:ead5e45b1061350f9bced54309aebb70405dca4168678284e850fd687f84e88c"  # noqa: E501
ORCASLICER_DESKTOP_IMAGE = f"ghcr.io/norjms/openprinthq-orcaslicer:{ORCASLICER_VERSION}-ls62@sha256:5572e0e24b93f0240bd0fccae3aabb8de1411f8e2225e1705569853548a89d52"  # noqa: E501


def orcaslicer_images(plan: Plan | None) -> tuple[str, str]:
    """The OrcaSlicer desktop's image and the farm's slicing service's, at one version: this build's pins, or
    a newer release the owner accepted on the summary (V2-ORCA-17). A build that pins the same or newer wins,
    so an accepted release never holds an installation back."""
    pins = plan.orcaslicer if plan is not None else None
    if pins is not None and pins.key() > desktop_key(
        ORCASLICER_DESKTOP_IMAGE.split("@", 1)[0].rsplit(":", 1)[1]
    ):
        return pins.desktop_image, pins.slicer_image
    return ORCASLICER_DESKTOP_IMAGE, OPHQ_SLICER_IMAGE


def orcaslicer_desktop_image(plan: Plan | None) -> str:
    return orcaslicer_images(plan)[0]


def orcaslicer_slicer_image(plan: Plan | None) -> str:
    return orcaslicer_images(plan)[1]


# The store (V2-STORE-03): WordPress's own image, WP-CLI's matching image, and a MariaDB LTS. That one is its
# makers' image with the system's updates (openprinthq, outside/), like PostgreSQL, LLDAP and Spoolman above.
STORE_DB_IMAGE = "ghcr.io/norjms/openprinthq-mariadb:11.8.10@sha256:eb394349e80112f07e5ed34905b9946b89ecf441366b575fddf9e981da63902a"  # noqa: E501
WORDPRESS_IMAGE = (
    "wordpress:7.2.0-php8.4-apache@sha256:0e2cddfaa14243973d6954a01d82f73e6c493cb350b4458a1a9230694118b311"  # noqa: E501
)
WP_CLI_IMAGE = (
    "wordpress:cli-3.0.1-php8.4@sha256:7da175c88b14338ff0ca9ae97171681b4c6254bec45a0c74fc8e939381835165"  # noqa: E501
)
# Cloudflare Tunnel's connector, for a store behind a router that cannot forward ports (V2-CF-04).
CLOUDFLARED_IMAGE = (
    "cloudflare/cloudflared:2026.12.2@sha256:1984c699f48667554b8249e4f4953bf3d217ec20a9f6974a3770fb79712087e4"  # noqa: E501
)
# The WooCommerce WP-CLI installs from wordpress.org, pinned like the images.
WOOCOMMERCE_VERSION = "11.2.2"
GO2RTC_IMAGE = "alexxit/go2rtc:1.11.0@sha256:9d36e11da12b098efae2342c50f11e4531874762f4b275151ddb23fe8f3e2a81"

# Aliases on the stack network. The hub reaches the others by these names.
POSTGRES_HOST = "postgres"
SPOOLMAN_HOST = "spoolman"
HUB_HOST = "hub"
CADDY_HOST = "caddy"
AUTHELIA_HOST = "authelia"
AUTHELIA_PORT = 9091
# Authelia's session store (Valkey), on the stack network, with a password of its own.
AUTH_SESSIONS_HOST = "authelia-sessions"
AUTH_SESSIONS_PORT = 6379
LLDAP_HOST = "lldap"
LLDAP_LDAP_PORT = 3890
LLDAP_HTTP_PORT = 17170
OIDC_CLIENT_ID = "artisanhub"
# The hub's port on the host when an existing proxy forwards to it (V1-PROXY-02).
DEFAULT_HUB_HOST_PORT = 8080
# Authelia's port on the host when an existing proxy forwards to it.
DEFAULT_AUTH_HOST_PORT = 9091
HUB_PORT = 8080
SPOOLMAN_PORT = 8000
# OpenPrintHQ's services on the stack network. Only the router is ever reached from outside the stack. Its
# two databases are in the stack's one Postgres (round 29).
OPHQ_ENGINE_HOST = "openprinthq-engine"
OPHQ_CONTROL_HOST = "openprinthq-control-plane"
OPHQ_WEB_HOST = "openprinthq-web"
OPHQ_ROUTER_HOST = "openprinthq-router"
OPHQ_SLICER_HOST = "openprinthq-slicer"
# The hub's slicer: the farm's slicing image running its other service, for the hub's Slicing page, a model's
# Slice button and instant quotes. A container of its own, so a queue in one never holds up the other.
HUB_SLICER_HOST = "hub-slicer"
HUB_SLICER_PORT = 8090
OPHQ_GO2RTC_HOST = "openprinthq-go2rtc"
OPHQ_ROUTER_PORT = 80
OPHQ_CONTROL_PORT = 8080
OPHQ_DB_USER = "ophq"
# The OrcaSlicer desktop (round 30): linuxserver.io's web desktop, served by the proxy under the hub's name
# behind Authelia's forward-auth. It is on a network of its own, internal (no route out of the machine), which
# only the proxy joins besides it, under the hub's name; never on the stack network (V2-ORCA-06).
ORCASLICER_HOST = "orcaslicer"
ORCASLICER_PORT = 3000
ORCASLICER_NETWORK = "orcaslicer"
# The desktop's network's subnet as Docker gave it out, kept beside the secrets so the proxy's configuration
# can tell the desktop's requests from everyone else's. Not a secret; recorded at every apply.
ORCASLICER_SUBNET = "secret:proxy.orcaslicer_subnet"
# The proxy's port for the desktop's print-host uploads to the farm, plain HTTP, never published on the host:
# the desktop does not trust the installation's own certificate authority (V2-ORCA-06).
ORCASLICER_PRINTHOST_PORT = 8480
ORCASLICER_UID = "1000"
# The web desktop's page in the OpenPrintHQ look: the image's own copy of Selkies' dashboard (the retheme).
ORCASLICER_DASHBOARD = "artisanhub-dashboard"
# A desktop per person (V2-ORCA-09): the plan's option says whether everyone shares one desktop or each
# person gets their own, which the manager starts on their first visit and stops when it is idle.
ORCASLICER_DESKTOPS_OPTION = "desktops"
DESKTOPS_SHARED = "shared"
DESKTOPS_PER_PERSON = "per-person"
# Each person's desktop answers on its own network to this name and the person's login; the proxy picks the
# desktop from the login Authelia gives it.
ORCASLICER_DESK_ALIAS = "orcaslicer-desk-"
# The network only the proxy and the manager share, over which the proxy asks the manager to start a
# person's desktop, on the manager's port for that and nothing else (V2-ORCA-09).
ORCASLICER_GATE_NETWORK = "orcaslicer-gate"
# Internet for the desktops (V2-ORCA-13): a router on every desktop network, whose own way out is a network
# that is not internal and has nothing else on it (manager.egress). Public addresses only.
ORCASLICER_EGRESS_HOST = "orcaslicer-egress"
ORCASLICER_EGRESS_NETWORK = "orcaslicer-egress"
DESKTOP_GATE_HOST = "installer-gate"
DESKTOP_GATE_PORT = 18368
# The range every person's desktop network comes out of, recorded at every apply, so the proxy refuses it as
# a whole as it refuses the shared desktop's network. Not a secret.
ORCASLICER_POOL = "secret:proxy.orcaslicer_pool"
# The model library (round 34): on the stack network, under the hub's name at its own path, signing people in
# through Authelia with a client of its own. It reads the hub's library and never writes to it.
MODELS_HOST = "models"
MODELS_PORT = 3000
# OpenPrintHQ Laser, Laser Crafting's tools (crafts): one static page, served whole at /apps/laser of the
# hub's name. It has no sign-in of its own, so the proxy asks Authelia first, as for the OrcaSlicer desktop.
LASER_HOST = "laser"
LASER_PORT = 80
MODELS_OIDC_CLIENT_ID = "artisanhub-models"
STORE_OIDC_CLIENT_ID = "artisanhub-store"
# Where Authelia sends the store's administrator back (B36), a path WordPress's OpenPrintHQ sign-in answers.
STORE_SSO_CALLBACK = "/artisanhub-sign-in/callback"
MODELS_LIBRARY = "/library"
# OpenPrintHQ Link (B33): the Link server on the stack network. Sites reach its site port through the proxy at
# /link of the hub's name; its API (status and pairing codes) is on the stack network only, for the manager.
# Every printer a site reports gets an address in LINK_PREFIX, and the farm's services that talk to printers
# route that range to the Link server (manager.link).
LINK_HOST = "link-server"
LINK_PORT = 8080
LINK_API_PORT = 7001
LINK_PATH = "/link"
LINK_PREFIX = "198.18.0.0/15"
# Its site port on the host when an existing proxy forwards to it.
DEFAULT_LINK_HOST_PORT = 8090
# Its port on the host when an existing proxy forwards to it.
DEFAULT_MODELS_HOST_PORT = 8089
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
# The stack's one Postgres (round 29): its superuser, which only the manager uses, and the databases of the
# other components, each with a role of its own.
POSTGRES_ADMIN = "postgres"
AUTHELIA_DB = "authelia"
LLDAP_DB = "lldap"

DATABASE_PASSWORD = "secret:database.password"
DATABASE_ADMIN_PASSWORD = "secret:database.admin_password"
HUB_SESSION_SECRET = "secret:hub.session_secret"
HUB_SETUP_TOKEN = "secret:hub.setup_token"
# What the hub's own slicer service asks for; only the hub and its worker have it.
HUB_SLICER_TOKEN = "secret:hub.slicer_token"
HUB_CONNECTION_KEY_OLD = "secret:hub.connection_key_old"
# Set once this installation's own passwords are newer than the hole closed in December 2026
# (_replace_exposed).
ROTATED = "secret:rotated.2026-12-23"
HUB_API_KEY = "secret:hub.api_key"
# Authelia: the hub's client secret, its database, its session and storage keys, the key of identity checks,
# the OpenID Connect HMAC secret and signing key, and its read-only account in LLDAP.
AUTH_CLIENT_SECRET = "secret:auth.client_secret"
# The model library's client at Authelia (round 34).
MODELS_CLIENT_SECRET = "secret:models.client_secret"
# The store's administrator signs in through Authelia (B36): the store's own OpenID Connect client.
STORE_CLIENT_SECRET = "secret:store.client_secret"
AUTH_DB_PASSWORD = "secret:auth.db_password"
AUTH_SESSION_SECRET = "secret:auth.session_secret"
AUTH_STORAGE_KEY = "secret:auth.storage_key"
AUTH_RESET_SECRET = "secret:auth.reset_secret"
AUTH_HMAC_SECRET = "secret:auth.hmac_secret"
AUTH_JWKS_KEY = "secret:auth.jwks_key"
AUTH_LDAP_PASSWORD = "secret:auth.ldap_password"
AUTH_SESSIONS_PASSWORD = "secret:auth.sessions_password"
# LLDAP: its database, its token and key seeds, its administrator, and the hub's account in it.
LLDAP_DB_PASSWORD = "secret:directory.db_password"
LLDAP_JWT_SECRET = "secret:directory.jwt_secret"
LLDAP_KEY_SEED = "secret:directory.key_seed"
LLDAP_ADMIN_PASSWORD = "secret:directory.admin_password"
HUB_LLDAP_PASSWORD = "secret:directory.hub_password"
OPHQ_DB_PASSWORD = "secret:openprinthq.db_password"
OPHQ_SESSION_SECRET = "secret:openprinthq.session_secret"
OPHQ_GATEWAY_SECRET = "secret:openprinthq.gateway_secret"
# The control-scope key the hub uses for OpenPrintHQ, minted by the manager (decision 121).
OPHQ_API_KEY = "secret:openprinthq.api_key"
# The installer under the hub's name (B45): the proxy sends /manage to the manager, after Authelia lets a hub
# admin in, with this secret, which the manager checks before it trusts who Authelia says is asking.
MANAGE_PROXY_SECRET = "secret:manage.proxy_secret"
# The manager's token for the Link server's API (B33).
LINK_ADMIN_TOKEN = "secret:link.admin_token"
# The Link server's read-only key (B48): the farm reads which printers Link sees with it, and nothing else.
LINK_STATUS_TOKEN = "secret:link.status_token"
# The store (V2-STORE): its database, the administrator's first password (the owner chooses their own from a
# one-time link), WooCommerce's REST key pair and webhook secret for the hub, and the hub key the connector
# uses.
STORE_DB_PASSWORD = "secret:store.db_password"
STORE_ADMIN_PASSWORD = "secret:store.admin_password"
# The password of the person's own login (V2-OWNER-01), as the step keeps it; deleted once the install
# finishes.
OWNER_PASSWORD = "secret:owner.account.password"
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
    # Whether "Install it" is shown as recommended: not for a component most installations do without.
    recommended: bool = True
    # A line under the title saying what the part is or why to choose it (round 39: B28, B30).
    about: str = ""


COMPONENTS: dict[str, ComponentInfo] = {
    "database": ComponentInfo(
        name="database",
        title="Database for the hub: PostgreSQL",
        choices=("have", "need"),
        about=(
            f"The installer runs PostgreSQL {POSTGRES_VERSION}. A PostgreSQL you already run must be version "
            f"{POSTGRES_MIN_MAJOR} or newer."
        ),
    ),
    "proxy": ComponentInfo(
        name="proxy",
        title="Reverse proxy, the hub's front door with its certificate (Caddy)",
        choices=("have", "need"),
    ),
    "openprinthq": ComponentInfo(
        name="openprinthq",
        title="OpenPrintHQ Farm, the print farm: install it, or connect the one you run",
        # The farm itself is never skipped (invariant 1).
        choices=("have", "need"),
        about=(
            "OpenPrintHQ Farm runs your printers and their print queue. The installer can install it "
            "as part of OpenPrintHQ, at /apps/farm of the hub's name, or the hub connects to one you "
            "already run. It grew from the standalone OpenPrintHQ project; the hub connects to either."
        ),
    ),
    "spoolman": ComponentInfo(
        name="spoolman",
        title="Spoolman, the filament inventory",
        # Part of every installation (round 29): installed, or the one the user already runs.
        choices=("have", "need"),
    ),
    "store": ComponentInfo(
        name="store",
        title="Store, a WordPress and WooCommerce shop for your products",
        choices=("have", "need", "skip"),
        skip_consequence=(
            "Without a store the hub keeps no shop: products are not published anywhere and orders do not "
            "reach the print queue. The installer can set its own store up only now, not later. "
            "A WooCommerce shop you already have can be connected in the hub at any time, under Connections. "
            "So can a Shopify or Etsy shop, as a preview: both were only tried with pretend shops so far."
        ),
    ),
    "orcaslicer": ComponentInfo(
        name="orcaslicer",
        title="OrcaSlicer in your browser, the full slicer as a desktop in a tab (about 1.5 GB of memory)",
        # Optional (round 30): the farm slices on the server with the same OrcaSlicer either way.
        choices=("need", "skip"),
        skip_consequence=(
            "OrcaSlicer still slices on the server, from the farm's Slice action, and on your own computers. "
            "You can add it later."
        ),
        labels=(("need", "Install it"), ("skip", "Not now")),
        recommended=False,
    ),
    # The other desktop apps (manager.desktop_apps), each asked the same way as OrcaSlicer.
    **{
        a.id: ComponentInfo(
            name=a.id,
            title=f"{a.title} in your browser, as a desktop in a tab (about 1.5 GB of memory)",
            choices=("need", "skip"),
            skip_consequence=f"{a.title} is not installed. You can add it later.",
            labels=(("need", "Install it"), ("skip", "Not now")),
            recommended=False,
            about=a.about,
        )
        for a in APP_CATALOG.values()
        if a.id != "orcaslicer"
    },
    "mail": ComponentInfo(
        name="mail",
        title="Email, for the hub's alerts and invitations and the store's orders",
        choices=("need", "have", "skip"),
        skip_consequence=(
            "Without email the hub cannot send alerts, invitations or a forgotten password's link by email, "
            "and the store's order emails may not arrive. The installer can set email up only now, not later."
        ),
        labels=(("need", "Send with Resend"), ("have", "My own mail server"), ("skip", "Not yet")),
        # Why Resend (B30, round 39). Resend's free plan as resend.com/pricing gave it on 2026-11-12:
        # 3,000 emails a month, 100 a day.
        about=(
            "Resend sends the hub's alerts and invitations and the store's order emails for you, so there is "
            "no mail server to run, and the installer adds the records your domain needs for them to be "
            "trusted. Its free plan, 3,000 emails a month and up to 100 a day, covers an installation like "
            "this."
        ),
    ),
}

# The hub is the product, so it is always installed and never a question; so are signing in (Authelia) and
# its directory (LLDAP), since round 29, and the model library, since round 34.
ALWAYS_MANAGED = ("hub", "auth", "directory", "models")


def components_for(arm: bool = False) -> list[str]:
    """The questions for this installation: every component. The OrcaSlicer desktop is offered on amd64 and
    arm64 alike, since linuxserver.io publishes it for both; another desktop app only where its image runs."""
    return [
        name
        for name in COMPONENTS
        if name not in APP_CATALOG or not arm or "arm64" in APP_CATALOG[name].platforms
    ]


def check_choice(name: str, choice: str) -> None:
    info = COMPONENTS.get(name)
    if info is None:
        raise InstallerError("COMPONENT_UNKNOWN", name)
    if choice not in info.choices:
        code = "COMPONENT_NOT_SKIPPABLE" if choice == "skip" else "COMPONENT_CHOICE_INVALID"
        raise InstallerError(code, f"{name}: {choice}")


def _replace_exposed(plan: Plan, store: SecretStore) -> None:
    """Once, new values for what the hub's container held and what stands next to it (V2-SEC-01). Until
    December 2026 the hub could be made to show files of its own container to someone who was not signed in,
    its settings among them, so an installation from before gets new ones with its next update: nothing read
    back then opens anything. The databases, the directory, Authelia and the farm get them in the same apply,
    which sets them again every time; everyone signs in once more. The passwords and keys of other services
    that the hub stores stay readable: the hub locks them with the new key when it starts.

    The farm's database password was never in the hub's container and stays, so the engine is not
    restarted."""
    if store.has(ROTATED):
        return
    if store.has(HUB_SESSION_SECRET):
        # As the hub makes it (its app/services/connections.py).
        store.put(HUB_CONNECTION_KEY_OLD, f"hub-connections:{store.get(HUB_SESSION_SECRET)}")
        exposed = [
            HUB_SESSION_SECRET, HUB_SETUP_TOKEN, AUTH_CLIENT_SECRET, HUB_LLDAP_PASSWORD,
            AUTH_SESSIONS_PASSWORD, OPHQ_GATEWAY_SECRET,
        ]  # fmt: skip
        if plan.components.get("database") and plan.components["database"].mode is Mode.MANAGED:
            # A connected database's password is its owner's to change.
            exposed.append(DATABASE_PASSWORD)
        for ref in exposed:
            store.discard(ref)
    # A value like any other in the store; that it is there is what counts.
    store.put(ROTATED, random_secrets.token_urlsafe(32))


def ensure_generated_secrets(plan: Plan, store: SecretStore) -> list[str]:
    """Create the secrets a managed install needs, once. Existing values are kept, so applying again never
    changes a password a running database already uses. The one exception is _replace_exposed."""
    _replace_exposed(plan, store)
    wanted = [
        HUB_SESSION_SECRET, HUB_SETUP_TOKEN, HUB_SLICER_TOKEN, DATABASE_ADMIN_PASSWORD, MANAGE_PROXY_SECRET,
    ]  # fmt: skip
    if plan.components.get("database") and plan.components["database"].mode is Mode.MANAGED:
        wanted.append(DATABASE_PASSWORD)
    wanted += [
        AUTH_CLIENT_SECRET, MODELS_CLIENT_SECRET, AUTH_DB_PASSWORD, AUTH_SESSION_SECRET, AUTH_STORAGE_KEY,
        AUTH_RESET_SECRET,
        AUTH_HMAC_SECRET, AUTH_LDAP_PASSWORD, AUTH_SESSIONS_PASSWORD, LLDAP_DB_PASSWORD, LLDAP_JWT_SECRET,
        LLDAP_KEY_SEED, LLDAP_ADMIN_PASSWORD, HUB_LLDAP_PASSWORD,
    ]  # fmt: skip
    if plan.components.get("openprinthq") and plan.components["openprinthq"].mode is Mode.MANAGED:
        wanted += [OPHQ_DB_PASSWORD, OPHQ_SESSION_SECRET, OPHQ_GATEWAY_SECRET]
    if link_mode(plan) is Mode.MANAGED:
        wanted += [LINK_ADMIN_TOKEN, LINK_STATUS_TOKEN]
    shop = plan.components.get("store")
    if shop and shop.mode in (Mode.MANAGED, Mode.CONNECT):
        wanted.append(STORE_WEBHOOK_SECRET)
    if shop and shop.mode is Mode.MANAGED:
        wanted += [STORE_DB_PASSWORD, STORE_ADMIN_PASSWORD, STORE_CLIENT_SECRET]
    created = []
    for ref in wanted:
        if not store.has(ref):
            store.put(ref, random_secrets.token_urlsafe(32))
            created.append(ref)
    if not store.has(AUTH_JWKS_KEY):
        from manager.authelia import new_jwks_key

        store.put(AUTH_JWKS_KEY, new_jwks_key())
        created.append(AUTH_JWKS_KEY)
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


def postgres_component(plan: Plan) -> str:
    """The component that runs the stack's one Postgres: the hub's database when the installer runs it, else
    a Postgres of the stack's own for the other components (round 29)."""
    database = plan.components.get("database")
    return "database" if database is not None and database.mode is Mode.MANAGED else "stackdb"


def stack_databases(plan: Plan) -> list[tuple[str, str, str]]:
    """(database, role, password reference) for each database in the stack's Postgres."""
    out = []
    if postgres_component(plan) == "database":
        out.append((MANAGED_DB_NAME, MANAGED_DB_USER, DATABASE_PASSWORD))
    out += [(AUTHELIA_DB, AUTHELIA_DB, AUTH_DB_PASSWORD), (LLDAP_DB, LLDAP_DB, LLDAP_DB_PASSWORD)]
    if ophq_mode(plan) is Mode.MANAGED:
        out += [
            (OPHQ_CONTROL_DB, OPHQ_DB_USER, OPHQ_DB_PASSWORD),
            (OPHQ_ENGINE_DB, OPHQ_DB_USER, OPHQ_DB_PASSWORD),
        ]
    return out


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


def _hub_ports(plan: Plan) -> tuple[tuple[int, int], ...]:
    # Only an existing proxy needs the hub on a host port. The managed proxy reaches it on the stack network.
    if proxy_mode(plan) is Mode.CONNECT:
        return ((int(proxy_option(plan, "hub_port", str(DEFAULT_HUB_HOST_PORT))), HUB_PORT),)
    return ()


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


# The stack's one Postgres, tuned for a small server (round 29): a few hundred connections never happen here,
# and the caches are sized for an installation with a few people.
POSTGRES_TUNING = (
    "postgres",
    "-c", "shared_buffers=32MB",
    "-c", "effective_cache_size=128MB",
    "-c", "work_mem=2MB",
    "-c", "maintenance_work_mem=32MB",
    "-c", "max_connections=100",
    "-c", "wal_buffers=1MB",
    "-c", "max_wal_size=256MB",
)  # fmt: skip


# MariaDB for the store only, tuned for a small shop (round 29): a 32 MB cache and no performance schema.
MARIADB_TUNING = (
    "--innodb-buffer-pool-size=32M",
    "--innodb-log-buffer-size=4M",
    "--performance-schema=OFF",
    "--key-buffer-size=8M",
    "--max-connections=40",
    "--table-open-cache=400",
    "--skip-name-resolve",
)
# WordPress's Apache with a few workers, written before WordPress's own entrypoint starts it (round 29).
WORDPRESS_TUNED = (
    "sh",
    "-c",
    "printf '<IfModule mpm_prefork_module>\\n StartServers 1\\n MinSpareServers 1\\n MaxSpareServers 3\\n"
    " MaxRequestWorkers 12\\n MaxConnectionsPerChild 500\\n</IfModule>\\n'"
    " > /etc/apache2/conf-enabled/zz-artisanhub.conf && exec docker-entrypoint.sh apache2-foreground",
)


def _lldap_env(plan: Plan) -> dict[str, str]:
    from manager import authelia

    return authelia.lldap_env(plan)


def _lldap_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    from manager import authelia

    return authelia.lldap_secret_env(plan, store)


def _caddy_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    """Cloudflare's token when certificates are proven by a DNS record, and a digest of the configuration,
    which is in Caddy's volume: a changed file replaces the container."""
    from manager import caddy

    env = {"AHI_CADDY_CONF": caddy.digest(plan, store)}
    if store.has(MANAGE_PROXY_SECRET):
        # Sent to the manager with /manage (B45), from the environment: the volume's file holds no secret.
        env["AHI_MANAGE_SECRET"] = store.get(MANAGE_PROXY_SECRET)
    if dns_cloudflare(plan):
        env["CF_API_TOKEN"] = store.get(CLOUDFLARE_TOKEN)
    return env


def _postgres_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    return {"POSTGRES_PASSWORD": store.get(DATABASE_ADMIN_PASSWORD)}


def auth_mode(plan: Plan) -> Mode | None:
    component = plan.components.get("auth")
    return component.mode if component else None


def oidc_issuer(plan: Plan) -> str:
    """Where the hub's sign-in comes from: the Authelia the installer runs, under the hub's name."""
    return auth_public_url(plan)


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


def store_sso_redirect_uri(plan: Plan) -> str:
    """Where Authelia sends the store's administrator back after signing in (B36)."""
    return f"https://{plan.hostnames['store']}{STORE_SSO_CALLBACK}"


def _store_sso_env(plan: Plan) -> dict[str, str]:
    """The store's OpenPrintHQ sign-in (B36): Authelia, and the store's client there."""
    return {"AHI_SSO_ISSUER": auth_public_url(plan), "AHI_SSO_CLIENT_ID": STORE_OIDC_CLIENT_ID}


def _store_wp_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    env = {"WORDPRESS_DB_PASSWORD": store.get(STORE_DB_PASSWORD)}
    if store.has(STORE_CLIENT_SECRET):
        env["AHI_SSO_CLIENT_SECRET"] = store.get(STORE_CLIENT_SECRET)
    if mail_settings(plan) is not None and mail_password(plan, store):
        env["AHI_SMTP_PASSWORD"] = mail_password(plan, store)
    return env


# The phone app: its id in both stores, and the public fingerprint of the key its Android builds are signed
# with (openprinthq-mobile docs/BUILD.md). With them the hub's QR code and labels open the app itself.
PHONE_APP_ID = "com.openprinthq.app"
PHONE_APP_ANDROID_CERT = (
    "30:E9:F0:B4:17:2C:98:D7:84:8C:91:E7:1F:2C:DB:D3:4E:39:05:95:A6:54:4E:25:9F:64:70:43:F0:2C:72:F1"
)
# Where an owner puts the Android app for people to download from the hub's page /get-app: a folder in the
# hub's own data volume, so it is still there after an update. Empty until openprinthq-<version>.apk is put
# in it.
HUB_PHONE_APP_DIR = "/data/phone-app"
# Passes the phone app's notifications on to Apple and Google, which only the app's maker can do. They are
# sealed on the hub, so the relay can't read them. The hub sends none until a person turns theirs on in the
# app, and its owner can turn the relay off or name another in Settings, Alerts, Phone app notifications.
PHONE_PUSH_RELAY = "https://push.openprinthq.com"


def _hub_env(plan: Plan) -> dict[str, str]:
    env = {
        "HUB_PUBLIC_URL": f"https://{plan.hostnames['hub']}",
        # The farm beside it reports printers and jobs there: it does not trust the certificate of a hub used
        # only at home, and may not reach the public name of one behind a router (V1-HUB-06).
        "HUB_INTERNAL_URL": f"http://{HUB_HOST}:{HUB_PORT}",
        "HUB_APP_ID": PHONE_APP_ID,
        "HUB_ANDROID_CERT_SHA256": PHONE_APP_ANDROID_CERT,
        "HUB_ANDROID_APK_DIR": HUB_PHONE_APP_DIR,
        "HUB_PUSH_RELAY_URL": PHONE_PUSH_RELAY,
        # The slicer every team uses until it connects its own on Connections (V1-SLICE-01).
        "HUB_SLICER_URL": f"http://{HUB_SLICER_HOST}:{HUB_SLICER_PORT}",
    }
    settings = mail_settings(plan)
    if settings is not None:
        env.update(
            HUB_SMTP_HOST=settings["host"],
            HUB_SMTP_PORT=settings["port"],
            HUB_SMTP_USER=settings["user"],
            HUB_SMTP_FROM=settings["from"],
        )
    if proxy_mode(plan) is not Mode.MANAGED:
        # The user's own proxy may have a certificate the hub does not know, or be out of reach from inside:
        # the hub's own part of a sign-in stays on the stack network (V1-PROXY-10).
        env["HUB_OIDC_INTERNAL_URL"] = auth_internal_url()
    from manager import authelia

    env.update(
        HUB_OIDC_ISSUER=oidc_issuer(plan),
        HUB_OIDC_CLIENT_ID=OIDC_CLIENT_ID,
        # Authelia decides about every request to the hub that comes with a sign-in, as it does for the apps,
        # so there is one sign-in with one end (V2-SIGN-05). Asked on the stack network.
        HUB_SIGNIN_URL=auth_internal_url(),
        HUB_OIDC_LOGOUT_URL=f"{auth_public_url(plan)}/logout?rd=https://{plan.hostnames['hub']}/",
        HUB_ADMIN_GROUP=authelia.ADMIN_GROUP,
        HUB_USER_GROUPS=authelia.USER_GROUP,
        # Invites make logins in LLDAP, the directory behind Authelia.
        HUB_LLDAP_URL=f"http://{LLDAP_HOST}:{LLDAP_HTTP_PORT}",
        HUB_LDAP_URL=f"ldap://{LLDAP_HOST}:{LLDAP_LDAP_PORT}",
        HUB_LDAP_BASE_DN=authelia.BASE_DN,
        HUB_LLDAP_USER=authelia.HUB_ACCOUNT,
        HUB_LLDAP_GROUP=authelia.USER_GROUP,
        # Everyone whose role on People is Owner, whom the hub puts in this group (V2-MANAGE-05).
        HUB_OWNERS_GROUP=authelia.OWNERS_GROUP,
    )
    if models_mode(plan) is Mode.MANAGED:
        # The model library (round 34): the hub links to it from its menu and from each model.
        env["HUB_MODELS_URL"] = models_public_url(plan)
    if orcaslicer_mode(plan) is Mode.MANAGED:
        # The hub's owner gives OrcaSlicer in the browser per person on People, through this group
        # (V2-ORCA-05).
        env["HUB_ORCASLICER_GROUP"] = authelia.ORCASLICER_GROUP
        # Where the worker finds the desktop's outbox, "Send to hub" in the desktop (V2-ORCA-08).
        env["HUB_ORCASLICER_OUTBOX"] = desktop_mounts.HUB_OUTBOX
        if per_person(plan):
            # Each person has a desktop of their own: People shows the owner the desktops' files to remove
            # once their person has gone (V2-ORCA-10).
            env["HUB_ORCASLICER_DESKTOPS"] = DESKTOPS_PER_PERSON
    elif installed_apps(plan):
        # Another desktop app without OrcaSlicer: its "Send to hub" arrives the same way.
        env["HUB_ORCASLICER_OUTBOX"] = desktop_mounts.HUB_OUTBOX
        if any_per_person(plan):
            env["HUB_ORCASLICER_DESKTOPS"] = DESKTOPS_PER_PERSON
    return env


def _hub_worker_mounts(plan: Plan, secrets: SecretStore) -> list:
    """The desktops' outbox, read-write, in the hub's worker, when any desktop app is installed."""
    if not installed_apps(plan):
        return []
    return desktop_mounts.hub_outbox_mounts(plan, secrets)


def _hub_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    env = {
        "HUB_DATABASE_URL": database_url(plan, store),
        "HUB_SESSION_SECRET": store.get(HUB_SESSION_SECRET),
        "HUB_SETUP_TOKEN": store.get(HUB_SETUP_TOKEN),
        "HUB_SLICER_TOKEN": store.get(HUB_SLICER_TOKEN),
    }
    # The hub locks other services' passwords and keys with a key it makes from its session secret. After
    # _replace_exposed the old one goes along, and the hub locks everything again with the new one when it
    # starts.
    if store.has(HUB_CONNECTION_KEY_OLD):
        env["HUB_CONNECTION_KEY_OLD"] = store.get(HUB_CONNECTION_KEY_OLD)
    env["HUB_OIDC_CLIENT_SECRET"] = store.get(AUTH_CLIENT_SECRET)
    env["HUB_LLDAP_PASSWORD"] = store.get(HUB_LLDAP_PASSWORD)
    if mail_settings(plan) is not None and mail_password(plan, store):
        env["HUB_SMTP_PASSWORD"] = mail_password(plan, store)
    # Authelia behind the managed proxy at home carries a certificate from the install's own authority, which
    # the hub must trust to talk to it (V1-PROXY-05).
    from manager.tls import CA_CERT

    if proxy_mode(plan) is Mode.MANAGED and proxy_option(plan, "tls") == "lan" and store.has(CA_CERT):
        env["HUB_OIDC_CA_PEM"] = store.get(CA_CERT)
    return env


def _authelia_ports(plan: Plan) -> tuple[tuple[int, int], ...]:
    if proxy_mode(plan) is Mode.CONNECT:
        return ((int(proxy_option(plan, "auth_port", str(DEFAULT_AUTH_HOST_PORT))), AUTHELIA_PORT),)
    return ()


def _authelia_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    # Only a digest of the configuration, which is in Authelia's volume: a changed file replaces the
    # container.
    from manager import authelia

    return {"AHI_AUTHELIA_CONF": authelia.digest(authelia.configuration(plan, store))}


def ophq_mode(plan: Plan) -> Mode | None:
    component = plan.components.get("openprinthq")
    return component.mode if component else None


def link_mode(plan: Plan) -> Mode | None:
    component = plan.components.get("link")
    return component.mode if component else None


def link_api_url() -> str:
    """The Link server's API on the stack network, where the manager makes pairing codes and reads its
    status."""
    return f"http://{LINK_HOST}:{LINK_API_PORT}"


def link_public_url(plan: Plan) -> str:
    """The hub's address as a printer site is given it: the site connects to /link under it."""
    return f"https://{plan.hostnames['hub']}"


# The farm's services that open connections to printers themselves: the engine (MQTT, file transfer, the
# printers' own APIs), go2rtc (cameras) and the control-plane (snapshots and checks). Each routes LINK_PREFIX
# to the Link server.
LINK_CONSUMERS = (
    ("openprinthq", OPHQ_ENGINE_HOST),
    ("openprinthq", OPHQ_GO2RTC_HOST),
    ("openprinthq", OPHQ_CONTROL_HOST),
)


def _link_ports(plan: Plan) -> tuple[tuple[int, int], ...]:
    if proxy_mode(plan) is Mode.CONNECT:
        return ((int(proxy_option(plan, "link_port", str(DEFAULT_LINK_HOST_PORT))), LINK_PORT),)
    return ()


# Everything an installation serves is under the hub's one name (decision 133): the hub at its root, and
# the stack's other apps under /apps/, a path the hub keeps free for them. The proxy in front sends each
# app's path to it, whole.
APPS_PATH = "/apps"
# The installer itself, under the hub's name once installed (B45), and always under this path on its own port.
MANAGE_PATH = "/manage"
# The manager's name on the stack network, which it joins during apply.
MANAGER_ALIAS = "ahi-manager"
MANAGER_PORT = 18367


def manage_url(plan: Plan) -> str:
    return f"https://{plan.hostnames['hub']}{MANAGE_PATH}/"


OPHQ_PATH = f"{APPS_PATH}/farm"
ORCASLICER_PATH = f"{APPS_PATH}/orcaslicer"
# The pages and calls of the desktop's start, under the desktop's own path, which the proxy sends to the
# manager's gate rather than to a desktop (V2-ORCA-09).
DESKTOP_GATE_PATH = f"{ORCASLICER_PATH}/_desktop"
MODELS_PATH = f"{APPS_PATH}/models"
LASER_PATH = f"{APPS_PATH}/laser"
# The path the hub names when it asks Authelia whether a browser is signed in (its app/services/signin.py).
HUB_SESSION_PATH = "/auth/session"
# Authelia serves only under a single path segment (its own rule, found validating its configuration), so it
# is at /authelia of the hub's name rather than under /apps (round 29; decision 133 otherwise holds).
AUTH_PATH = "/authelia"


def auth_public_url(plan: Plan) -> str:
    """Authelia, as people and the hub reach it: under the hub's name."""
    return f"https://{plan.hostnames['hub']}{AUTH_PATH}"


def auth_internal_url() -> str:
    """The same Authelia on the stack network."""
    return f"http://{AUTHELIA_HOST}:{AUTHELIA_PORT}{AUTH_PATH}"


def lldap_url() -> str:
    """LLDAP's web API on the stack network, where the manager makes the logins and groups."""
    return f"http://{LLDAP_HOST}:{LLDAP_HTTP_PORT}"


def app_paths(plan: Plan) -> list[tuple[str, str, int]]:
    """(path, service, port) for each app this installation serves under the hub's name."""
    paths = [(AUTH_PATH, AUTHELIA_HOST, AUTHELIA_PORT)]
    if ophq_mode(plan) is Mode.MANAGED:
        paths.append((OPHQ_PATH, OPHQ_ROUTER_HOST, OPHQ_ROUTER_PORT))
    if orcaslicer_mode(plan) is Mode.MANAGED:
        paths.append((ORCASLICER_PATH, ORCASLICER_HOST, ORCASLICER_PORT))
    if models_mode(plan) is Mode.MANAGED:
        # It takes its path whole, like the farm (round 34).
        paths.append((MODELS_PATH, MODELS_HOST, MODELS_PORT))
    if link_mode(plan) is Mode.MANAGED:
        # Printer sites connect here (B33). The Link server checks each site's key itself, so nothing signs in
        # first.
        paths.append((LINK_PATH, LINK_HOST, LINK_PORT))
    if laser_mode(plan) is Mode.MANAGED:
        paths.append((LASER_PATH, LASER_HOST, LASER_PORT))
    for app in installed_apps(plan):
        if app.id != "orcaslicer":
            paths.append((app.path, app.host, desktop_apps.PORT))
    return paths


def models_mode(plan: Plan) -> Mode | None:
    component = plan.components.get("models")
    return component.mode if component else None


def models_public_url(plan: Plan) -> str:
    """The model library as people open it: under the hub's name, with the trailing slash its page needs."""
    return f"https://{plan.hostnames['hub']}{MODELS_PATH}/"


def models_redirect_uri(plan: Plan) -> str:
    """Where Authelia sends people back to the model library after signing in."""
    return f"https://{plan.hostnames['hub']}{MODELS_PATH}/api/auth/oidc/callback"


def guarded_paths(plan: Plan) -> set[str]:
    """The paths the proxy itself asks Authelia about before forwarding: the OrcaSlicer desktop (round 30) and
    OpenPrintHQ Laser (crafts), which have no sign-in of their own, and the model library. The farm's router
    asks for the farm's own paths."""
    guarded = set()
    if orcaslicer_mode(plan) is Mode.MANAGED:
        guarded.add(ORCASLICER_PATH)
    if laser_mode(plan) is Mode.MANAGED:
        guarded.add(LASER_PATH)
    if models_mode(plan) is Mode.MANAGED:
        # The model library has a sign-in of its own through Authelia, but keeps it by itself, so the proxy
        # asks as well: it is open exactly as long as the hub is (V2-SIGN-05).
        guarded.add(MODELS_PATH)
    guarded.update(app.path for app in installed_apps(plan))
    return guarded


# Crafts (V2-CRAFT-01): what the hub is for. 3D printing always is; these are chosen at the components
# question and kept in the plan as features craft_<name>. The hub shows a craft's tools only when it is on
# (the hub's docs/crafts.md); Laser Crafting also installs OpenPrintHQ Laser.
CRAFTS: dict[str, tuple[str, str]] = {
    "laser": (
        "Laser Crafting",
        "Convert laser projects between Bambu Suite, xTool Studio, Falcon Design Space (crystal projects "
        "only) and SVG. Installs OpenPrintHQ Laser at /apps/laser.",
    ),
    "sublimation": (
        "Sublimation",
        "Shows Sublimation in the hub. It has no tools yet.",
    ),
    "graphic_art": (
        "Graphic Art",
        "For UV printers. Shows Graphic Art in the hub, with eufyMake Studio if you choose that app.",
    ),
}

# Without a tool a craft is not offered (OPHQ-379). One that an installation has on already stays on the list,
# so that it can be taken off, and an answer that names it is still taken.
CRAFTS_WITHOUT_TOOLS = frozenset({"sublimation"})


def crafts(plan: Plan) -> list[str]:
    """The optional crafts the plan has on, in CRAFTS order."""
    return [name for name in CRAFTS if plan.features.get(f"craft_{name}")]


def laser_mode(plan: Plan) -> Mode | None:
    component = plan.components.get("laser")
    return component.mode if component else None


def orcaslicer_mode(plan: Plan) -> Mode | None:
    component = plan.components.get("orcaslicer")
    return component.mode if component else None


def orcaslicer_desktops(plan: Plan) -> str:
    """Whether people share one OrcaSlicer desktop or each has their own (V2-ORCA-09); shared when the plan
    says nothing, as before."""
    if orcaslicer_mode(plan) is not Mode.MANAGED:
        return DESKTOPS_SHARED
    component = plan.components["orcaslicer"]
    value = component.options.get(ORCASLICER_DESKTOPS_OPTION, DESKTOPS_SHARED)
    return DESKTOPS_PER_PERSON if value == DESKTOPS_PER_PERSON else DESKTOPS_SHARED


def per_person(plan: Plan) -> bool:
    return orcaslicer_desktops(plan) == DESKTOPS_PER_PERSON


# Every desktop app (manager.desktop_apps), OrcaSlicer included: the functions above are OrcaSlicer's.


def app_mode(plan: Plan, app_id: str) -> Mode | None:
    component = plan.components.get(app_id)
    return component.mode if component else None


SHARED_SIGNINS = "desktop_shared_signins"

# What may move between people's computers and the desktops through the desktop's file panel (V2-APPS-09):
# both ways, download only, upload only, or off. Written down only when something is refused, so a plan
# without either has both, the default.
DESKTOP_FILES = ("both", "download", "upload", "off")
FILES_NO_UPLOAD = "desktop_no_upload"
FILES_NO_DOWNLOAD = "desktop_no_download"


def desktop_files(plan: Plan | None) -> str:
    """The plan's choice for the desktops' file panel (V2-APPS-09)."""
    features = plan.features if plan is not None else {}
    up, down = not features.get(FILES_NO_UPLOAD), not features.get(FILES_NO_DOWNLOAD)
    return "both" if up and down else "upload" if up else "download" if down else "off"


def with_desktop_files(features: dict[str, bool], value: str) -> dict[str, bool]:
    """The plan's features with the file panel's choice in place of the one before (V2-APPS-09)."""
    if value not in DESKTOP_FILES:
        raise InstallerError("INTERVIEW_ANSWER_INVALID", f"not a choice for files: {value}")
    out = {k: v for k, v in features.items() if k not in (FILES_NO_UPLOAD, FILES_NO_DOWNLOAD)}
    if value in ("download", "off"):
        out[FILES_NO_UPLOAD] = True
    if value in ("upload", "off"):
        out[FILES_NO_DOWNLOAD] = True
    return out


def files_env(value: str) -> dict[str, str]:
    """The desktop image's settings for the choice (linuxserver.io's Selkies desktops, V2-APPS-09)."""
    allowed = {"both": "upload,download", "download": "download", "upload": "upload", "off": ""}[value]
    return {
        "SELKIES_FILE_TRANSFERS": allowed,
        "SELKIES_UI_SIDEBAR_SHOW_FILES": "false" if value == "off" else "true",
    }


def shared_signins(plan: Plan) -> bool:
    """Whether the shared desktops share one set of web sign-ins (OPHQ-163); a person's desktops always share
    that person's own."""
    return bool(plan.features.get(SHARED_SIGNINS))


def installed_apps(plan: Plan) -> list[DesktopApp]:
    """The desktop apps this plan installs, in the catalog's order."""
    return [a for a in APP_CATALOG.values() if app_mode(plan, a.id) is Mode.MANAGED]


def app_desktops(plan: Plan, app_id: str) -> str:
    """Whether people share one desktop of this app or each has their own (V2-ORCA-09)."""
    if app_mode(plan, app_id) is not Mode.MANAGED:
        return DESKTOPS_SHARED
    value = plan.components[app_id].options.get(ORCASLICER_DESKTOPS_OPTION, DESKTOPS_SHARED)
    return DESKTOPS_PER_PERSON if value == DESKTOPS_PER_PERSON else DESKTOPS_SHARED


def app_per_person(plan: Plan, app_id: str) -> bool:
    return app_desktops(plan, app_id) == DESKTOPS_PER_PERSON


def any_per_person(plan: Plan) -> bool:
    """Whether any installed app gives each person a desktop of their own: the outbox is then per person."""
    return any(app_per_person(plan, a.id) for a in installed_apps(plan))


def app_subnet(store: SecretStore | None, app: DesktopApp) -> str:
    return store.get(app.subnet_ref) if store is not None and store.has(app.subnet_ref) else ""


def app_pool(store: SecretStore | None, app: DesktopApp) -> str:
    return store.get(app.pool_ref) if store is not None and store.has(app.pool_ref) else ""


def app_image(plan: Plan | None, app_id: str) -> str:
    """An app's desktop image: OrcaSlicer's as the plan chooses it (V2-ORCA-17), the others' pinned here."""
    if app_id == "orcaslicer":
        return orcaslicer_desktop_image(plan)
    return DESKTOP_IMAGES[app_id]


DESKTOP_IMAGES = {
    "bambustudio": BAMBUSTUDIO_IMAGE,
    "prusaslicer": PRUSASLICER_IMAGE,
    "crealityprint": CREALITYPRINT_IMAGE,
    "bambusuite": BAMBUSUITE_IMAGE,
    "xtoolstudio": XTOOLSTUDIO_IMAGE,
    "eufymakestudio": EUFYMAKESTUDIO_IMAGE,
}


def orcaslicer_pool(store: SecretStore | None) -> str:
    """The range of every person's desktop network, once an apply has recorded it."""
    return store.get(ORCASLICER_POOL) if store is not None and store.has(ORCASLICER_POOL) else ""


def orcaslicer_public_url(plan: Plan) -> str:
    """The OrcaSlicer desktop as people open it: under the hub's name."""
    return f"https://{plan.hostnames['hub']}{ORCASLICER_PATH}"


def ophq_printhost_desktop_url(plan: Plan) -> str:
    """The farm's print host as the OrcaSlicer desktop reaches it: through the proxy at the hub's name, which
    on the desktop's network is the proxy, on the proxy's print-host port, over plain HTTP so a certificate
    from the installation's own authority, which the desktop does not trust, never matters. That port serves
    the print host alone, and only to the desktop; the farm checks the print host's own key (V2-ORCA-06)."""
    return f"http://{plan.hostnames['hub']}:{ORCASLICER_PRINTHOST_PORT}{OPHQ_PATH}/printhost"


def orcaslicer_subnet(store: SecretStore | None) -> str:
    """The desktop's network's subnet, once an apply has recorded it."""
    return store.get(ORCASLICER_SUBNET) if store is not None and store.has(ORCASLICER_SUBNET) else ""


def _caddy_networks(plan: Plan) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """The proxy joins the OrcaSlicer desktop's network, where the hub's name is the proxy (V2-ORCA-06)."""
    if orcaslicer_mode(plan) is Mode.MANAGED and per_person(plan):
        # With a desktop per person it is also on the gate's network, to ask the manager to start one; the
        # manager joins each person's network to it as their desktop starts (V2-ORCA-09).
        own = ((ORCASLICER_GATE_NETWORK, ()), (ORCASLICER_NETWORK, (plan.hostnames["hub"],)))
        return own + _other_app_networks(plan)
    if orcaslicer_mode(plan) is Mode.MANAGED:
        return ((ORCASLICER_NETWORK, (plan.hostnames["hub"],)),) + _other_app_networks(plan)
    return _other_app_networks(plan)


def _other_app_networks(plan: Plan) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """The same for every other desktop app: its gate's network with a desktop per person, and its own."""
    out: tuple[tuple[str, tuple[str, ...]], ...] = ()
    for app in installed_apps(plan):
        if app.id == "orcaslicer":
            continue
        if app_per_person(plan, app.id):
            out += ((app.gate_network, ()),)
        out += ((app.network, (plan.hostnames["hub"],)),)
    return out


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
    """The first OpenPrintHQ account, made its owner: the owner's login in LLDAP has this address, so the
    owner signing in is that account."""
    return plan.components["openprinthq"].options.get("owner_email") or owner_email(plan)


# The person's own login (V2-OWNER-01), as the plan carries it in the sign-in component. An installation from
# before it has the login "owner" at admin@ the hub's name.


def owner(plan: Plan) -> str:
    component = plan.components.get("auth")
    return (component.options.get("owner") if component else None) or "owner"


def owner_email(plan: Plan) -> str:
    component = plan.components.get("auth")
    return (component.options.get("owner_email") if component else None) or f"admin@{plan.hostnames['hub']}"


def owner_name(plan: Plan) -> str:
    component = plan.components.get("auth")
    return (component.options.get("owner_name") if component else None) or "Owner"


def _ophq_db_url(store: SecretStore, database: str, driver: str = "postgresql") -> str:
    password = quote(store.get(OPHQ_DB_PASSWORD), safe="")
    return f"{driver}://{OPHQ_DB_USER}:{password}@{POSTGRES_HOST}:5432/{database}"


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
        # One set of printers for the installation's one team (B32, round 39): everyone signed in is a member
        # of the owner's farm, and sees and sends to the printers the hub's owner allows them.
        "OPHQ_TEAM_MODE": "1",
    }
    # The hub's Spoolman, so filament on hand has one record (decision 123).
    spoolman = spoolman_url(plan)
    if spoolman:
        env["OPHQ_SPOOLMAN_URL"] = spoolman
    # The OrcaSlicer desktop, which the farm's Slice tab shows, and where it sends plates (round 30).
    if orcaslicer_mode(plan) is Mode.MANAGED:
        env["OPHQ_ORCASLICER_DESKTOP_URL"] = orcaslicer_public_url(plan)
        env["OPHQ_ORCASLICER_PRINTHOST_URL"] = ophq_printhost_desktop_url(plan)
        # Where "Open in OrcaSlicer" puts a file for the desktop (B49, desktop_mounts.farm_inbox_mounts).
        env["OPHQ_ORCASLICER_INBOX"] = desktop_mounts.FARM_INBOX
        if per_person(plan):
            env["OPHQ_ORCASLICER_DESKTOPS"] = DESKTOPS_PER_PERSON
    # OpenPrintHQ Link's printers for Add a printer, read with the Link server's read-only key (B48).
    if link_mode(plan) is Mode.MANAGED:
        env["OPHQ_LINK_URL"] = link_api_url()
    return env


def _ophq_control_mounts(plan: Plan, secrets: SecretStore) -> list:
    """The OrcaSlicer desktops' inboxes, read-write, in the farm's control-plane, when the desktop is
    installed (B49)."""
    if orcaslicer_mode(plan) is not Mode.MANAGED:
        return []
    return desktop_mounts.farm_inbox_mounts(plan, secrets)


def _ophq_control_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    env = {
        "DATABASE_URL": _ophq_db_url(store, OPHQ_CONTROL_DB),
        "SESSION_SECRET": store.get(OPHQ_SESSION_SECRET),
        "OPHQ_GATEWAY_SECRET": store.get(OPHQ_GATEWAY_SECRET),
    }
    if link_mode(plan) is Mode.MANAGED:
        env["OPHQ_LINK_TOKEN"] = store.get(LINK_STATUS_TOKEN)
    return env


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


def _orcaslicer_env(plan: Plan) -> dict[str, str]:
    return _desktop_env(APP_CATALOG["orcaslicer"], plan)


def _desktop_env(app: DesktopApp, plan: Plan | None = None) -> dict[str, str]:
    """Every desktop app's web desktop settings (OrcaSlicer's since round 30)."""
    return {
        "PUID": ORCASLICER_UID,
        "PGID": ORCASLICER_UID,
        "TZ": "Etc/UTC",
        # Served under the hub's name at its own path, which the web desktop needs to know (both slashes).
        # The proxy forwards the path whole, so the web desktop's page and its websocket match it.
        "SUBFOLDER": f"{app.path}/",
        "TITLE": app.title,
        # The page in the OpenPrintHQ look (the image's default too; named so a change of default is seen).
        "DASHBOARD": ORCASLICER_DASHBOARD,
        # The desktop is reachable from the web: no terminal, no sudo, nothing opened outside OrcaSlicer.
        "HARDEN_DESKTOP": "true",
        "NO_GAMEPAD": "true",
        "NO_WEBCAM": "true",
        # The picture and input go over the websocket the proxy already forwards. WebRTC would need UDP
        # ports and a TURN relay on the internet, which the desktop's network has no route to (V2-ORCA-06),
        # so the page does not offer to switch to it.
        "SELKIES_MODE": "websockets",
        "SELKIES_ENABLE_DUAL_MODE": "false",
        # The web desktop's file panel: uploads from the browser land here and downloads are offered from
        # here, with the library, exports and the outbox to the hub inside it (V2-ORCA-07).
        "FILE_MANAGER_PATH": desktop_mounts.FILES,
        # What that panel may do, as the owner chose (V2-APPS-09). Always set: HARDEN_DESKTOP turns transfers
        # off and hides the panel when these are left unset.
        **files_env(desktop_files(plan)),
    }


def _models_env(plan: Plan) -> dict[str, str]:
    """The model library's settings (round 34). AHI_SETTING_* are written into its own settings at every start
    (norjms/gyroidhub), so sign-in and features are the installer's, not left to its settings page."""
    from manager import authelia

    env = {
        "AHI_BASE_PATH": MODELS_PATH,
        # Signed in through Authelia straight away: no second sign-in screen after the hub's.
        "AHI_SSO": "1",
        "LIBRARY_PATH": MODELS_LIBRARY,
        "TZ": "Etc/UTC",
        "AHI_SETTING_OIDC_ENABLED": "true",
        "AHI_SETTING_OIDC_ISSUER_URL": oidc_issuer(plan),
        "AHI_SETTING_OIDC_CLIENT_ID": MODELS_OIDC_CLIENT_ID,
        "AHI_SETTING_OIDC_SCOPES": "openid profile email groups",
        "AHI_SETTING_OIDC_REDIRECT_URI": models_redirect_uri(plan),
        "AHI_SETTING_OIDC_BUTTON_LABEL": "Sign in with OpenPrintHQ",
        "AHI_SETTING_OIDC_AUTO_CREATE_USER": "true",
        # The hub's admins run the library; everyone else who may use the hub can browse it.
        "AHI_SETTING_OIDC_ADMIN_GROUP": authelia.ADMIN_GROUP,
        "AHI_SETTING_OIDC_VIEWER_GROUP": authelia.USER_GROUP,
        "AHI_SETTING_OIDC_DEFAULT_ROLE": "viewer",
        "AHI_SETTING_REQUIRE_LOGIN_TO_VIEW": "true",
        "AHI_SETTING_OPEN_REGISTRATION": "false",
        # Printers belong to the farm, and the hub shares models; the library only shows them.
        "AHI_SETTING_ENABLE_PRINTERS": "false",
        "AHI_SETTING_ENABLE_SHARING": "false",
        "AHI_SETTING_DEFAULT_THEME": "glass",
    }
    if proxy_mode(plan) is not Mode.MANAGED:
        env["AHI_OIDC_INTERNAL_URL"] = auth_internal_url()  # as the hub (V1-PROXY-10)
    return env


def _models_secret_env(plan: Plan, store: SecretStore) -> dict[str, str]:
    env = {"AHI_SETTING_OIDC_CLIENT_SECRET": store.get(MODELS_CLIENT_SECRET)}
    # Authelia behind the managed proxy at home carries a certificate from the install's own authority, which
    # the library must trust to talk to it, as the hub does (V1-PROXY-05).
    from manager.tls import CA_CERT

    if proxy_mode(plan) is Mode.MANAGED and proxy_option(plan, "tls") == "lan" and store.has(CA_CERT):
        env["AHI_CA_PEM"] = store.get(CA_CERT)
    return env


def _models_ports(plan: Plan) -> tuple[tuple[int, int], ...]:
    # As with the hub: only an existing proxy needs it on a host port.
    if proxy_mode(plan) is Mode.CONNECT:
        return ((int(proxy_option(plan, "models_port", str(DEFAULT_MODELS_HOST_PORT))), MODELS_PORT),)
    return ()


def desktop_template(app: DesktopApp) -> ComponentTemplate:
    """A desktop app's containers and networks: OrcaSlicer's since round 30, for every app in the catalog.

    The comments are OrcaSlicer's, and hold for every app: the network of its own, the gate's, the router."""

    def image(plan: Plan | None) -> str:
        return app_image(plan, app.id)

    return ComponentTemplate(
        networks=(
            NetworkTemplate(app.network, internal=True),
            # With a desktop per person, the network the proxy asks the manager's gate on (V2-ORCA-09).
            NetworkTemplate(app.gate_network, internal=True, when=lambda plan: app_per_person(plan, app.id)),
            # The router's way out (V2-ORCA-13): the one network of OrcaSlicer's that is not internal, with
            # nothing on it but the router.
            NetworkTemplate(app.egress_network, internal=False),
        ),
        services=(
            ServiceTemplate(
                name=app.host,
                image=image,
                env=lambda plan: _desktop_env(app, plan),
                # Its settings at /config, the hub's library read-only and the outbox to the hub, under the
                # folder the web desktop's file panel serves (manager.desktop_mounts, V2-ORCA-07).
                mounts=lambda plan, secrets: desktop_mounts.desktop_mounts(
                    plan, secrets, None, frozenset(), app_id=app.id, shared_signins=shared_signins(plan)
                ),
                # The web desktop's browser engine needs more shared memory than Docker's 64 MB default.
                shm_size=1024 * 1024 * 1024,
                network=app.network,
                # Shared by everyone only when people share it; otherwise each person has their own, which
                # the manager starts (manager.desktops, V2-ORCA-09).
                when=lambda plan: not app_per_person(plan, app.id),
                # The host's graphics card, when the manager is told to give it (V2-ORCA-16).
                gpu=True,
            ),
            # The desktops' router (V2-ORCA-13, manager.egress): the desktop's own image, which has nftables,
            # running only the router's script, with NET_ADMIN and no other capability, forwarding in its own
            # namespace. On its way out, and on the shared desktop's network; the manager joins it to each
            # person's. Nothing is published and nothing reaches it.
            ServiceTemplate(
                name=app.egress_host,
                image=image,
                entrypoint=("sh", "-c", egress.ROUTER_SCRIPT),
                cap_drop=("ALL",),
                cap_add=("NET_ADMIN",),
                sysctls=(("net.ipv4.ip_forward", "1"),),
                network=app.egress_network,
                extra_networks=lambda plan: () if app_per_person(plan, app.id) else ((app.network, ()),),
                image_healthcheck=False,
            ),
        ),
    )


CATALOGUE: dict[str, ComponentTemplate] = {
    # The model library (round 34): gyroidhub over the hub's library, which it mounts read-only, so the hub
    # stays the only writer. Its own data (its index, thumbnails, settings) is in its data volume.
    "models": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=MODELS_HOST,
                image=GYROIDHUB_IMAGE,
                env=_models_env,
                secret_env=_models_secret_env,
                volumes=(("data", "/app/data"),),
                shared_volumes=(("hub", "library", MODELS_LIBRARY),),
                ports=_models_ports,
            ),
        )
    ),
    # The OrcaSlicer desktop (round 30): the same OrcaSlicer as the farm's slicing service, in a web desktop.
    # It has no sign-in of its own, so the proxy asks Authelia first (manager.caddy), and it is never
    # published on a host port. Its settings and profiles live in its config volume. Anyone using it is
    # inside it, so it is on a network of its own, internal, which only the proxy joins (V2-ORCA-06): the
    # database, LLDAP, Spoolman, the farm and the hub are not on it. Its way to the internet, public addresses
    # only, is the router below (V2-ORCA-13).
    "orcaslicer": desktop_template(APP_CATALOG["orcaslicer"]),
    # The other desktop apps (manager.desktop_apps), on the same engine.
    **{a.id: desktop_template(a) for a in APP_CATALOG.values() if a.id != "orcaslicer"},
    # OpenPrintHQ Link (B33): the Link server, which printer sites on other networks connect out to. It needs
    # NET_ADMIN, and nothing else, for the redirect of LINK_PREFIX in its own network namespace. Its key and
    # the sites paired with it are in its data volume.
    # OpenPrintHQ Laser (crafts, V2-CRAFT-03): nginx serving one page that converts files in the browser,
    # so it keeps nothing and needs no volume. Only the proxy reaches it, on the stack network.
    "laser": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=LASER_HOST,
                image=LASER_IMAGE,
            ),
        )
    ),
    "link": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=LINK_HOST,
                image=LINK_SERVER_IMAGE,
                env=lambda plan: {"LINK_PREFIX": LINK_PREFIX},
                secret_env=lambda plan, store: {
                    "LINK_ADMIN_TOKEN": store.get(LINK_ADMIN_TOKEN),
                    "LINK_STATUS_TOKEN": store.get(LINK_STATUS_TOKEN),
                },
                volumes=(("data", "/data"),),
                cap_drop=("ALL",),
                cap_add=("NET_ADMIN",),
                ports=_link_ports,
            ),
        )
    ),
    "tunnel": ComponentTemplate(
        services=(
            ServiceTemplate(
                name="cloudflared",
                image=CLOUDFLARED_IMAGE,
                command=("tunnel", "--no-autoupdate", "run"),
                # The tunnel's own token, which the tunnel phase gets from Cloudflare just before it starts
                # cloudflared (V2-CF-07); empty until then.
                secret_env=lambda plan, store: {
                    "TUNNEL_TOKEN": store.get(TUNNEL_TOKEN) if store.has(TUNNEL_TOKEN) else ""
                },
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
                command=MARIADB_TUNING,
                volumes=(("db", "/var/lib/mysql"),),
            ),
            ServiceTemplate(
                name=STORE_WP_HOST,
                image=WORDPRESS_IMAGE,
                env=lambda plan: {
                    **store_wordpress_db_env(),
                    **_store_mail_env(plan),
                    **_store_sso_env(plan),
                },
                secret_env=_store_wp_secret_env,
                command=WORDPRESS_TUNED,
                volumes=(("html", "/var/www/html"),),
            ),
        )
    ),
    # OpenPrintHQ in single-tenant mode. Its router signs people in through Authelia's forward-auth itself
    # (manager.ophq), so whatever proxy is in front only forwards to it, as for the hub. Its two databases are
    # in the stack's Postgres. No service here gets the Docker socket (invariant 5, decision 122).
    "openprinthq": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=OPHQ_SLICER_HOST,
                image=orcaslicer_slicer_image,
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
                    # Bambu Lab snapshots from go2rtc's one camera connection, not one of their own each.
                    "GO2RTC_URL": f"http://{OPHQ_GO2RTC_HOST}:1984",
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
                mounts=_ophq_control_mounts,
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
    # Authelia: the hub's OpenID Connect provider and the farm's forward-auth (round 29). Its whole
    # configuration is a file in its volume, written by the manager (manager.authelia).
    "auth": ComponentTemplate(
        services=(
            # Its sessions first, so Authelia finds the store when it starts. Valkey's own start script runs
            # it as the valkey user; the password comes from the secret store, never the configuration file.
            ServiceTemplate(
                name=AUTH_SESSIONS_HOST,
                image=AUTH_SESSIONS_IMAGE,
                command=(
                    "sh",
                    "-c",
                    'exec docker-entrypoint.sh valkey-server --appendonly yes --save "" '
                    '--requirepass "$AHI_SESSIONS_PASSWORD"',
                ),
                secret_env=lambda plan, store: {"AHI_SESSIONS_PASSWORD": store.get(AUTH_SESSIONS_PASSWORD)},
                volumes=(("sessions", "/data"),),
            ),
            ServiceTemplate(
                name=AUTHELIA_HOST,
                image=AUTHELIA_IMAGE,
                env=lambda plan: {"TZ": "Etc/UTC", "X_AUTHELIA_CONFIG": "/config/configuration.yml"},
                secret_env=_authelia_secret_env,
                volumes=(("config", "/config"),),
                ports=_authelia_ports,
            ),
        )
    ),
    # LLDAP: the people, their groups and their passwords, behind Authelia. Reached by nothing outside the
    # stack network.
    "directory": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=LLDAP_HOST,
                image=LLDAP_IMAGE,
                env=lambda plan: _lldap_env(plan),
                secret_env=lambda plan, store: _lldap_secret_env(plan, store),
                volumes=(("data", "/data"),),
            ),
        )
    ),
    # Caddy, the managed proxy (round 29): its configuration is a file in its config volume, written by the
    # manager (manager.caddy); certificates it gets itself live in its data volume.
    "proxy": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=CADDY_HOST,
                image=CADDY_IMAGE,
                env=lambda plan: {"TZ": "Etc/UTC"},
                secret_env=lambda plan, store: _caddy_secret_env(plan, store),
                volumes=(("config", "/etc/caddy"), ("data", "/data")),
                # Web traffic only. Caddy's admin API is off (V1-PROXY-03).
                ports=((80, 80), (443, 443)),
                extra_aliases=lambda plan: tuple(sorted(set(plan.hostnames.values()))),
                extra_networks=_caddy_networks,
            ),
        )
    ),
    # The stack's Postgres when the hub's database is one the user runs: Authelia's, LLDAP's and the farm's
    # databases still need one (round 29). The same service, by the same name, as the managed database.
    "stackdb": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=POSTGRES_HOST,
                image=POSTGRES_IMAGE,
                env=lambda plan: {"POSTGRES_DB": "postgres", "POSTGRES_USER": POSTGRES_ADMIN},
                secret_env=_postgres_env,
                command=POSTGRES_TUNING,
                volumes=(("data", "/var/lib/postgresql/data"),),
            ),
        )
    ),
    "database": ComponentTemplate(
        services=(
            ServiceTemplate(
                name=POSTGRES_HOST,
                image=POSTGRES_IMAGE,
                # The stack's one Postgres (round 29): the manager makes the hub's database and the others.
                env=lambda plan: {"POSTGRES_DB": "postgres", "POSTGRES_USER": POSTGRES_ADMIN},
                secret_env=_postgres_env,
                command=POSTGRES_TUNING,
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
                # The OrcaSlicer desktop's outbox, which the worker empties into the library (V2-ORCA-08).
                mounts=_hub_worker_mounts,
                # The hub image's check asks the web server on 8080, which the worker does not run. The
                # hub's own compose file turns it off for the worker too.
                image_healthcheck=False,
            ),
            # It reads model files from anywhere, so all it gets is its own token: no volume, no port and no
            # capability (V1-SLICE-01).
            ServiceTemplate(
                name=HUB_SLICER_HOST,
                image=OPHQ_SLICER_IMAGE,
                command=(
                    "/opt/venv/bin/uvicorn",
                    "hub.main:app",
                    "--app-dir",
                    "/srv",
                    "--host",
                    "0.0.0.0",
                    "--port",
                    str(HUB_SLICER_PORT),
                ),  # fmt: skip
                env=lambda plan: {"PORT": str(HUB_SLICER_PORT)},
                secret_env=lambda plan, store: {"SLICER_TOKEN": store.get(HUB_SLICER_TOKEN)},
                cap_drop=("ALL",),
            ),
            # It makes a script from the internet into a 3D model, so it gets nothing of the stack's: no
            # settings, no volume, no port and no capability. The hub finds it by its name.
            ServiceTemplate(
                name="openscad",
                image=OPENSCAD_IMAGE,
                cap_drop=("ALL",),
            ),
        )
    ),
}

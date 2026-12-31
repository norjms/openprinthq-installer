"""The managed proxy, Caddy (round 29; it took over from NPMplus).

The manager writes Caddy's whole configuration, a Caddyfile, into Caddy's config volume from the plan, with
the installation's own certificate when it has one. Caddy's admin API is off, so nothing on the stack network
can change it; a changed configuration replaces the container, which reads it at start (its digest is in the
container's environment). Certificates Caddy gets itself, from Let's Encrypt or the authority the manager is
set to, stay in its data volume across those restarts.

Each name the installation serves is a site:

- the hub's name: Authelia at /authelia, OpenPrintHQ Farm at /apps/farm when installed, the OrcaSlicer
  desktop at /apps/orcaslicer when installed (round 30), the hub everywhere else (decision 133);
- the store's name, when the installer runs the store: WordPress.

The OrcaSlicer desktop is on a network of its own, which only Caddy joins besides it, where the hub's name is
Caddy (V2-ORCA-06). Requests from that network's subnet are refused on the hub's name, all but the farm's
print host; and the print host is served to it, and to nothing else, over plain HTTP on a port of its own
that is never published, since the desktop does not trust the installation's own certificate authority.

With a desktop per person (V2-ORCA-09), the desktop's path goes to the person's own desktop, by the login
Authelia answers with: the login headers the browser sent are taken off first, then set from Authelia's
answer, and only a login made of lower-case letters, digits, dots, dashes and underscores picks a desktop.
When the person's desktop is not running (no such name on any of Caddy's networks, a 502), or the login is
not usable, the manager's "Starting your desktop" page is shown instead, from the gate. The gate's own calls,
under /apps/orcaslicer/_desktop, go to the gate after the same check; nothing else reaches it. Every person's
desktop network comes out of one range, refused as a whole like the shared desktop's network.

When the hub does not answer (502, 503 or 504), Caddy shows the installer's own page from its config volume
instead of an empty one (manager.pages): "starting up" while an apply is starting things again, "the hub is
not answering" otherwise (V2-LOOK-02, V2-LOOK-03).

A name used away from home gets its certificate by ACME, over HTTP on port 80, or by a DNS record at
Cloudflare when the installer manages DNS there (V2-CF-03). A name used only at home gets the installation's
own certificate (V1-PROXY-05), and Caddy asks no authority for anything.
"""

import hashlib
import json
import ssl
from urllib.parse import quote, urlsplit

from manager import components as comp
from manager import desktop_apps, pages
from manager.config import DEFAULT_PORT
from manager.desktop_apps import DesktopApp
from manager.plan import Mode, Plan
from manager.secrets import SecretStore

CADDYFILE = "Caddyfile"
CERT_DIR = "/etc/caddy"
LAN_CERT = "lan.crt"
LAN_KEY = "lan.key"
ACME_ROOT = "acme-ca.pem"
# The authority a test's own ACME server presents, when the manager is told not to verify it.
ACME_CA_ROOT = "secret:proxy.acme_ca_root"
# What Caddy logs when an authority refuses a certificate: the runner reports the line (PROXY_ACME_FAILED).
ACME_FAILURES = ("could not get certificate", "challenge failed", "obtaining certificate", "rateLimited")


def _q(value: str) -> str:
    return json.dumps(value)


def _site(name: str, tls: str, body: str) -> str:
    return f"https://{name} {{\n{tls}{body}}}\n"


def _tls(plan: Plan, name: str) -> str:
    """How this name gets its certificate."""
    if name not in set(comp.acme_names(plan)):
        return f"\ttls {CERT_DIR}/{LAN_CERT} {CERT_DIR}/{LAN_KEY}\n"
    if comp.dns_cloudflare(plan):
        return "\ttls {\n\t\tdns cloudflare {env.CF_API_TOKEN}\n\t\tresolvers 1.1.1.1 1.0.0.1\n\t}\n"
    return ""


def _proxy(target: str, port: int, streaming: bool = False) -> str:
    if streaming:
        return f"reverse_proxy {target}:{port} {{\n\t\t\tflush_interval -1\n\t\t}}"
    return f"reverse_proxy {target}:{port}"


# What the sign-in's "no access" page calls each guarded path (V2-SIGN-03).
APP_NAMES = {
    comp.ORCASLICER_PATH: "OrcaSlicer",
    comp.LASER_PATH: "Laser Crafting",
    comp.MANAGE_PATH: "the installer",
    comp.MODELS_PATH: "the model library",
    # The other desktop apps (manager.desktop_apps).
    **{a.path: a.title for a in comp.APP_CATALOG.values() if a.id != "orcaslicer"},
}
# Tells the manager a request came through this proxy, after Authelia let an owner of the hub in (B45).
MANAGE_HEADER = "X-Ahi-Manage"


def _manage() -> str:
    """The installer under the hub's name (B45): Authelia lets the hub's owners in, and the manager is told so
    with a secret from Caddy's environment, which a request from anywhere else cannot carry."""
    path = comp.MANAGE_PATH
    return (
        f"\t@manage path {path} {path}/*\n"
        f"\thandle @manage {{\n\t\t{_forward_auth(APP_NAMES[path])}"
        f"reverse_proxy {comp.MANAGER_ALIAS}:{comp.MANAGER_PORT} {{\n"
        f"\t\t\theader_up {MANAGE_HEADER} {{env.AHI_MANAGE_SECRET}}\n"
        "\t\t\tflush_interval -1\n\t\t}\n\t}\n"
    )


def _forward_auth(app: str) -> str:
    """Ask Authelia, on the stack network, whether this person may open the path; a person not signed in is
    sent to Authelia's sign-in page under the hub's name, which brings them back (round 30). A person signed
    in whom Authelia refuses is sent to the sign-in's "no access" page, which names the app (V2-SIGN-03)."""
    return (
        f"forward_auth {comp.AUTHELIA_HOST}:{comp.AUTHELIA_PORT} {{\n"
        f"\t\t\turi {comp.AUTH_PATH}/api/authz/forward-auth\n"
        "\t\t\tcopy_headers Remote-User Remote-Groups Remote-Email Remote-Name\n"
        "\t\t\t@denied status 403\n"
        "\t\t\thandle_response @denied {\n"
        f"\t\t\t\tredir * {comp.AUTH_PATH}/denied?app={quote(app)} 302\n"
        "\t\t\t}\n"
        "\t\t}\n\t\t"
    )


def _auth_proxy() -> str:
    """Authelia's pages, which the hub's own pages may show in a frame. A desktop or app the hub shows in a
    frame sends a person whose Authelia session has ended (Authelia keeps them in memory, so a restart ends
    them all; they also end after 12 hours, or 2 idle) to Authelia's sign-in, in that frame. Authelia sends
    X-Frame-Options DENY and frame-ancestors 'none', so the browser showed its own refusal instead of the
    sign-in. The hub's own name may frame them now, and no other site may."""
    return (
        f"reverse_proxy {comp.AUTHELIA_HOST}:{comp.AUTHELIA_PORT} {{\n"
        "\t\t\theader_down X-Frame-Options SAMEORIGIN\n"
        "\t\t\theader_down Content-Security-Policy \"frame-ancestors 'none'\" \"frame-ancestors 'self'\"\n"
        "\t\t\tflush_interval -1\n\t\t}"
    )


_LOGIN_HEADERS = ("Remote-User", "Remote-Groups", "Remote-Email", "Remote-Name")
# The logins that may name a desktop: the characters a login of the hub's has (manager.desktop_mounts).
DESK_LOGIN = "^[a-z0-9][a-z0-9_.-]*$"


def _gate(desktop: DesktopApp | None = None) -> str:
    """An app's gate: the manager under that app's own name on that app's gate network."""
    host = comp.DESKTOP_GATE_HOST
    if desktop is not None and desktop.id != "orcaslicer":
        host = f"{comp.DESKTOP_GATE_HOST}-{desktop.id}"
    return _proxy(host, comp.DESKTOP_GATE_PORT)


def _signed_in(app: str) -> str:
    """The login headers from Authelia's answer alone, never from the browser."""
    strip = "".join(f"\t\t\trequest_header -{h}\n" for h in _LOGIN_HEADERS)
    return strip + "\t\t\t" + _forward_auth(app).rstrip("\t") + "\t\t\t"


def _per_person_desktop(plan: Plan, desktop: DesktopApp | None = None) -> str:
    """The desktop's path with a desktop per person (V2-ORCA-09), for OrcaSlicer or another desktop app."""
    desktop = desktop or comp.APP_CATALOG["orcaslicer"]
    app = APP_NAMES[desktop.path]
    gate, path = desktop.gate_path, desktop.path
    upstream = f"{desktop.desk_alias}{{http.request.header.Remote-User}}"
    return (
        f"\t@{desktop.id}_gate path {gate} {gate}/*\n"
        f"\thandle @{desktop.id}_gate {{\n\t\troute {{\n{_signed_in(app)}{_gate(desktop)}\n\t\t}}\n\t}}\n"
        f"\t@apps_{desktop.id} path {path} {path}/*\n"
        f"\thandle @apps_{desktop.id} {{\n\t\troute {{\n{_signed_in(app)}"
        f"@desk header_regexp Remote-User {DESK_LOGIN}\n"
        f"\t\t\treverse_proxy @desk {upstream}:{desktop_apps.PORT} {{\n"
        "\t\t\t\tflush_interval -1\n\t\t\t}\n"
        f"\t\t\trewrite * {gate}/page\n\t\t\t{_gate(desktop)}\n\t\t}}\n\t}}\n"
    )


def _desktop_down(plan: Plan) -> str:
    """A person's desktop not running: the gate's page, for the login already checked on the way in."""
    out = ""
    for desktop in comp.installed_apps(plan):
        if not comp.app_per_person(plan, desktop.id):
            continue
        path = desktop.path
        # OrcaSlicer's matcher keeps its name; the others are named by their app.
        name = "desk_down" if desktop.id == "orcaslicer" else f"desk_down_{desktop.id}"
        out += (
            f"\t\t@{name} path {path} {path}/*\n"
            f"\t\thandle @{name} {{\n"
            '\t\t\theader Cache-Control "no-store"\n'
            f"\t\t\trewrite * {desktop.gate_path}/page\n\t\t\t{_gate(desktop)}\n"
            "\t\t}\n"
        )
    return out


def _error_pages(plan: Plan, name: str) -> str:
    """The hub's own pages for 502, 503 and 504, from the config volume. Every request is rewritten to one
    fixed file, so nothing else in the volume can be asked for. For a name used only at home the error page
    links to the installer on this machine (the manager listens on the LAN, never through the proxy)."""
    installer = ""
    if name not in set(comp.acme_names(plan)):
        installer = f'\t\t\tvars ahi_installer "http://{{http.request.host}}:{DEFAULT_PORT}/"\n'
    return (
        "\thandle_errors 502 503 504 {\n"
        f"\t\troot * {CERT_DIR}\n"
        '\t\theader Cache-Control "no-store"\n'
        f"\t\t@starting file /{pages.STARTING_PAGE}\n"
        "\t\thandle @starting {\n"
        f"\t\t\trewrite * /{pages.STARTING_PAGE}\n"
        "\t\t\tfile_server {\n\t\t\t\tstatus 503\n\t\t\t}\n"
        "\t\t}\n"
        f"{_desktop_down(plan)}"
        "\t\thandle {\n"
        f"{installer}"
        f"\t\t\trewrite * /{pages.ERROR_PAGE}\n"
        "\t\t\ttemplates\n"
        "\t\t\tfile_server {\n\t\t\t\tstatus {err.status_code}\n\t\t\t}\n"
        "\t\t}\n"
        "\t}\n"
    )


def caddyfile(plan: Plan, secrets: SecretStore) -> str:
    hub = plan.hostnames["hub"]
    globals_ = ["\tadmin off"]
    if comp.needs_acme(plan):
        email = comp.proxy_option(plan, "acme_email")
        server = comp.proxy_option(plan, "acme_server")
        if email:
            globals_.append(f"\temail {email}")
        if server:
            globals_.append(f"\tacme_ca {server}")
            if comp.proxy_option(plan, "acme_server_tls_verify") == "false" and secrets.has(ACME_CA_ROOT):
                globals_.append(f"\tacme_ca_root {CERT_DIR}/{ACME_ROOT}")
    else:
        # Only the installation's own certificate: Caddy asks no authority for anything.
        globals_.append("\tauto_https disable_certs")
    out = [
        f"# Caddy for {plan.install_id}, written by the OpenPrintHQ installer. Changes here are replaced.\n",
        "{\n" + "\n".join(globals_) + "\n}\n",
    ]
    body = _no_claims() + _desktop_refusals(plan, secrets) + _own_window(plan)
    guarded = comp.guarded_paths(plan)
    per_person = {a.path: a for a in comp.installed_apps(plan) if comp.app_per_person(plan, a.id)}
    for path, target, port in comp.app_paths(plan):
        if path in per_person:
            body += _per_person_desktop(plan, per_person[path])
            continue
        matcher = path.strip("/").replace("/", "_")
        if path == comp.AUTH_PATH:
            body += f"\t@{matcher} path {path} {path}/*\n"
            body += f"\thandle @{matcher} {{\n\t\t{_auth_proxy()}\n\t}}\n"
            continue
        auth = _forward_auth(APP_NAMES.get(path, "this page")) if path in guarded else ""
        body += f"\t@{matcher} path {path} {path}/*\n"
        body += f"\thandle @{matcher} {{\n\t\t{auth}{_proxy(target, port, streaming=True)}\n\t}}\n"
    body += _manage()
    body += f"\thandle {{\n\t\t{_proxy(comp.HUB_HOST, comp.HUB_PORT, streaming=True)}\n\t}}\n"
    body += _error_pages(plan, hub)
    out.append(_site(hub, _tls(plan, hub), body))
    if comp.store_mode(plan) is Mode.MANAGED:
        store = plan.hostnames["store"]
        refused = _desktop_refusals(plan, secrets, printhost=False)
        site = f"{refused}\t{_proxy(comp.STORE_WP_HOST, comp.STORE_WP_PORT)}\n"
        out.append(_site(store, _tls(plan, store), site))
    out.extend(_desktop_printhost(plan, secrets))
    return "\n".join(out)


def _no_claims() -> str:
    """Who someone is comes from Authelia's answers alone, so what a request says about itself is taken off
    first, for every app under the hub's name, whether it reads these headers or not."""
    names = (*_LOGIN_HEADERS, "Remote-Session-*", "X-Authentik-*", "X-Ophq-*", MANAGE_HEADER)
    return "".join(f"\trequest_header -{h}\n" for h in names)


def _own_window(plan: Plan) -> str:
    """A desktop opened on its own goes to the hub's page for it, which fills the window with it (V2-SIGN-05).
    The desktop's own page knows nothing of the sign-in and would go on showing the desktop after it ended;
    the hub's page empties itself then, and the desktop's connection closes with it. Frames, the desktop's
    files and its websocket are not such a request."""
    out = ""
    for desktop in comp.installed_apps(plan):
        out += (
            f"\t@{desktop.id}_alone {{\n\t\tpath {desktop.path} {desktop.path}/\n"
            "\t\theader Sec-Fetch-Dest document\n\t}\n"
            f"\tredir @{desktop.id}_alone /open/{desktop.id}?window=1 302\n"
        )
    return out


def _printhost_path() -> str:
    return f"{comp.OPHQ_PATH}/printhost/*"


def _desktop_ranges(plan: Plan, secrets: SecretStore) -> str:
    """The shared desktop's network's subnet, and with a desktop per person the range every person's desktop
    network comes out of (V2-ORCA-09), as Caddy's remote_ip takes them."""
    ranges = [comp.orcaslicer_subnet(secrets)]
    if comp.per_person(plan):
        ranges.append(comp.orcaslicer_pool(secrets))
    return " ".join(r for r in ranges if r)


def _desktop_refusals(plan: Plan, secrets: SecretStore, printhost: bool = True) -> str:
    """Everything asked from the OrcaSlicer desktop's network is refused, on the hub's name all but the
    farm's print host, on the store's name all of it (V2-ORCA-06). Nothing until an apply has recorded the
    network's subnet, which it does before it writes this file. Caddy puts a handle before the site's other
    handles and before a bare reverse_proxy, so it is decided first."""
    subnet = _desktop_ranges(plan, secrets)
    out = ""
    if comp.orcaslicer_mode(plan) is Mode.MANAGED and subnet:
        allowed = ""
        if printhost and comp.ophq_mode(plan) is Mode.MANAGED:
            allowed = f"\t\tnot path {_printhost_path()}\n"
        out = (
            f"\t@from_orcaslicer {{\n\t\tremote_ip {subnet}\n{allowed}\t}}\n"
            "\thandle @from_orcaslicer {\n\t\trespond 403\n\t}\n"
        )
    # Every other desktop app's networks: refused everything, on every name (they have no print host).
    for desktop in comp.installed_apps(plan):
        if desktop.id == "orcaslicer":
            continue
        ranges = [comp.app_subnet(secrets, desktop)]
        if comp.app_per_person(plan, desktop.id):
            ranges.append(comp.app_pool(secrets, desktop))
        ranges = [r for r in ranges if r]
        if ranges:
            out += (
                f"\t@from_{desktop.id} remote_ip {' '.join(ranges)}\n"
                f"\thandle @from_{desktop.id} {{\n\t\trespond 403\n\t}}\n"
            )
    return out


def _farm_api_path() -> str:
    return f"{comp.OPHQ_PATH}/api/*"


def _desktop_printhost(plan: Plan, secrets: SecretStore) -> list[str]:
    """The farm's print host for the OrcaSlicer desktop: plain HTTP at the hub's name on a port that is never
    published, the print host only, and only to the desktop's network (V2-ORCA-06). And the farm's API for the
    OrcaSlicer add-on (Q9), only with a farm key (Bearer ophqk_), which the farm checks."""
    subnet = _desktop_ranges(plan, secrets)
    if comp.orcaslicer_mode(plan) is not Mode.MANAGED or comp.ophq_mode(plan) is not Mode.MANAGED:
        return []
    site = f"http://{plan.hostnames['hub']}:{comp.ORCASLICER_PRINTHOST_PORT}"
    body = ""
    if subnet:
        body = (
            f"\t@printhost {{\n\t\tremote_ip {subnet}\n\t\tpath {_printhost_path()}\n\t}}\n"
            f"\thandle @printhost {{\n\t\t{_proxy(comp.OPHQ_ROUTER_HOST, comp.OPHQ_ROUTER_PORT)}\n\t}}\n"
            f"\t@farm_api {{\n\t\tremote_ip {subnet}\n\t\tpath {_farm_api_path()}\n"
            f'\t\theader Authorization "Bearer ophqk_*"\n\t}}\n'
            f"\thandle @farm_api {{\n\t\t{_proxy(comp.OPHQ_ROUTER_HOST, comp.OPHQ_ROUTER_PORT)}\n\t}}\n"
        )
    body += "\thandle {\n\t\trespond 404\n\t}\n"
    return [f"{site} {{\n{body}}}\n"]


def files(plan: Plan, secrets: SecretStore) -> dict[str, str]:
    """Every file of Caddy's config volume, by its path in the volume."""
    from manager import tls

    out = {CADDYFILE: caddyfile(plan, secrets), pages.ERROR_PAGE: pages.error_page()}
    if set(plan.hostnames.values()) - set(comp.acme_names(plan)) and secrets.has(tls.HUB_CERT):
        out[LAN_CERT] = secrets.get(tls.HUB_CERT) + secrets.get(tls.CA_CERT)
        out[LAN_KEY] = secrets.get(tls.HUB_KEY)
    if secrets.has(ACME_CA_ROOT):
        out[ACME_ROOT] = secrets.get(ACME_CA_ROOT)
    return out


def digest(plan: Plan, secrets: SecretStore) -> str:
    body = json.dumps(files(plan, secrets), sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:16]


def presented_root(acme_server: str, timeout: float = 10) -> str:
    """The certificate an ACME server presents, as PEM: trusted for that server alone, only when the manager
    is told not to verify it (a test's own authority)."""
    parts = urlsplit(acme_server)
    pem = ssl.get_server_certificate((parts.hostname or "", parts.port or 443), timeout=timeout)
    return pem


def acme_failure(logs: str) -> str:
    """The last line of Caddy's log saying why a certificate was refused, if any."""
    found = ""
    for line in logs.splitlines():
        if any(word in line for word in ACME_FAILURES) and ('"error"' in line or "error" in line.lower()):
            try:
                entry = json.loads(line)
                found = str(entry.get("error") or entry.get("msg") or line)[:300]
            except ValueError:
                found = line.strip()[:300]
    return found

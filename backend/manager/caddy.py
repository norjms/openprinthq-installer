"""The managed proxy, Caddy (round 29; it took over from NPMplus).

The manager writes Caddy's whole configuration, a Caddyfile, into Caddy's config volume from the plan, with
the installation's own certificate when it has one. Caddy's admin API is off, so nothing on the stack network
can change it; a changed configuration replaces the container, which reads it at start (its digest is in the
container's environment). Certificates Caddy gets itself, from Let's Encrypt or the authority the manager is
set to, stay in its data volume across those restarts.

Each name the installation serves is a site:

- the hub's name: Authelia at /authelia, ArtisanHub Farm at /apps/farm when installed, the OrcaSlicer
  desktop at /apps/orcaslicer when installed (round 30), the hub everywhere else (decision 133);
- the store's name, when the installer runs the store: WordPress.

The OrcaSlicer desktop is on a network of its own, which only Caddy joins besides it, where the hub's name is
Caddy (V2-ORCA-06). Requests from that network's subnet are refused on the hub's name, all but the farm's
print host; and the print host is served to it, and to nothing else, over plain HTTP on a port of its own
that is never published, since the desktop does not trust the installation's own certificate authority.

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
from manager import pages
from manager.config import DEFAULT_PORT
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
APP_NAMES = {comp.ORCASLICER_PATH: "OrcaSlicer"}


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
        f"# Caddy for {plan.install_id}, written by the ArtisanHub installer. Changes here are replaced.\n",
        "{\n" + "\n".join(globals_) + "\n}\n",
    ]
    body = _desktop_refusals(plan, secrets)
    guarded = comp.guarded_paths(plan)
    for path, target, port in comp.app_paths(plan):
        matcher = path.strip("/").replace("/", "_")
        auth = _forward_auth(APP_NAMES.get(path, "this page")) if path in guarded else ""
        body += f"\t@{matcher} path {path} {path}/*\n"
        body += f"\thandle @{matcher} {{\n\t\t{auth}{_proxy(target, port, streaming=True)}\n\t}}\n"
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


def _printhost_path() -> str:
    return f"{comp.OPHQ_PATH}/printhost/*"


def _desktop_refusals(plan: Plan, secrets: SecretStore, printhost: bool = True) -> str:
    """Everything asked from the OrcaSlicer desktop's network is refused, on the hub's name all but the
    farm's print host, on the store's name all of it (V2-ORCA-06). Nothing until an apply has recorded the
    network's subnet, which it does before it writes this file. Caddy puts a handle before the site's other
    handles and before a bare reverse_proxy, so it is decided first."""
    subnet = comp.orcaslicer_subnet(secrets)
    if comp.orcaslicer_mode(plan) is not Mode.MANAGED or not subnet:
        return ""
    allowed = ""
    if printhost and comp.ophq_mode(plan) is Mode.MANAGED:
        allowed = f"\t\tnot path {_printhost_path()}\n"
    return (
        f"\t@from_orcaslicer {{\n\t\tremote_ip {subnet}\n{allowed}\t}}\n"
        "\thandle @from_orcaslicer {\n\t\trespond 403\n\t}\n"
    )


def _desktop_printhost(plan: Plan, secrets: SecretStore) -> list[str]:
    """The farm's print host for the OrcaSlicer desktop: plain HTTP at the hub's name on a port that is never
    published, the print host only, and only to the desktop's network (V2-ORCA-06)."""
    subnet = comp.orcaslicer_subnet(secrets)
    if comp.orcaslicer_mode(plan) is not Mode.MANAGED or comp.ophq_mode(plan) is not Mode.MANAGED:
        return []
    site = f"http://{plan.hostnames['hub']}:{comp.ORCASLICER_PRINTHOST_PORT}"
    body = ""
    if subnet:
        body = (
            f"\t@printhost {{\n\t\tremote_ip {subnet}\n\t\tpath {_printhost_path()}\n\t}}\n"
            f"\thandle @printhost {{\n\t\t{_proxy(comp.OPHQ_ROUTER_HOST, comp.OPHQ_ROUTER_PORT)}\n\t}}\n"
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

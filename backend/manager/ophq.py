"""OpenPrintHQ Farm, OpenPrintHQ installed as the farm (decisions 121 to 124 and 128 to 131).

OpenPrintHQ runs in its single-tenant mode: one engine and one Spoolman by address, and no Docker socket for
anything (decision 122). Three things here are particular to it:

- **Its router signs people in.** The router configuration is generated here and put in a volume as an nginx
  template. It asks the Authelia the installer runs about every request, by forward-auth, and passes the
  identity Authelia answers on, under the header names OpenPrintHQ reads (X-authentik-*, from when it was
  Authentik), with the gateway secret that tells OpenPrintHQ to believe it. Requests that
  carry an OpenPrintHQ API key, and print-host uploads with their own token, skip forward-auth and are
  judged by OpenPrintHQ alone, as OpenPrintHQ's own documentation asks of the proxy in front. So whatever
  proxy is in front of the router only forwards to it, the same as for the hub.
- **Its first account is the owner's**, made by the manager straight on the control-plane, with the gateway
  secret and the owner's address, before anyone signs in.
- **The hub's key** is a control-scope API key minted for that account (decision 121).
"""

import base64
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx

from manager import components as comp
from manager.errors import InstallerError
from manager.plan import Plan

ROUTER_TEMPLATE = "default.conf.template"
DB_INIT = "10-openprinthq-engine.sql"
KEY_LABEL = "OpenPrintHQ hub"
OWNER_GROUP = "openprinthq-owners"
USER_GROUP = "openprinthq-users"
PROVIDER_NAME = "OpenPrintHQ Farm"
APP_SLUG = "artisanhub-farm"


def auth_upstream(plan: Plan) -> str:
    """Where the router finds forward-auth: Authelia's auth-request endpoint, on the stack network."""
    return f"http://{comp.AUTHELIA_HOST}:{comp.AUTHELIA_PORT}{comp.AUTH_PATH}"


def _proxy_to(var: str, upstream: str) -> str:
    return (
        f"        set ${var} {upstream};\n"
        f"        proxy_pass ${var};\n"
        "        proxy_http_version 1.1;\n"
        "        proxy_set_header Upgrade $http_upgrade;\n"
        "        proxy_set_header Connection $connection_upgrade;\n"
        "        proxy_set_header Host $host;\n"
        "        proxy_set_header X-Real-IP $remote_addr;\n"
        "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
        "        proxy_set_header X-Forwarded-Proto https;\n"
        "        proxy_request_buffering off;\n"
        "        proxy_read_timeout 900s;\n"
    )


# What forward-auth hands on for a signed-in person, from Authelia's Remote-* headers. Each header is always
# set,
# so a value a client sent itself never reaches OpenPrintHQ: an empty value drops the header.
_SIGNED_IN = (
    "        auth_request /__authelia;\n"
    "        error_page 401 = @signin;\n"
    "        auth_request_set $ah_email $upstream_http_remote_email;\n"
    "        auth_request_set $ah_name $upstream_http_remote_name;\n"
    "        auth_request_set $ah_username $upstream_http_remote_user;\n"
    "        auth_request_set $ah_groups $upstream_http_remote_groups;\n"
    "        proxy_set_header X-authentik-email $ah_email;\n"
    "        proxy_set_header X-authentik-name $ah_name;\n"
    "        proxy_set_header X-authentik-username $ah_username;\n"
    "        proxy_set_header X-authentik-groups $ah_groups;\n"
    "        proxy_set_header X-ophq-gateway ${OPHQ_GATEWAY_SECRET};\n"
    # When the password was typed: the farm makes a key only shortly after that (V2-SIGN-05).
    "        auth_request_set $ah_since $upstream_http_remote_session_since;\n"
    "        proxy_set_header X-ophq-signin-since $ah_since;\n"
    # Nothing a signed-in person was sent stays in the browser, unless its sender said how long it may.
    "        add_header Cache-Control $ophq_not_kept always;\n"
)

# A request judged by its own key or token: no identity at all, and no gateway secret.
_NO_IDENTITY = (
    '        proxy_set_header X-authentik-email "";\n'
    '        proxy_set_header X-authentik-name "";\n'
    '        proxy_set_header X-authentik-username "";\n'
    '        proxy_set_header X-authentik-groups "";\n'
    '        proxy_set_header X-ophq-gateway "";\n'
    '        proxy_set_header X-ophq-signin-since "";\n'
)


# A person signed in whom Authelia refuses is told so on the sign-in's own page, as at the proxy (V2-SIGN-03).
# Only for pages: a 403 that the farm itself answers passes through as it is.
_REFUSED_PAGE = "        error_page 403 = @denied;\n"


def _strip_path(var: str, upstream: str) -> str:
    """Proxy to the control-plane without the farm's path, which it does not know about. The address is set
    before the rewrite: "break" ends the rewrite directives, set among them."""
    path = comp.OPHQ_PATH
    return _proxy_to(var, upstream).replace(
        "        proxy_pass", f"        rewrite ^{path}(/.*)$ $1 break;\n        proxy_pass", 1
    )


def router_template(plan: Plan) -> str:
    """The router's nginx configuration, as a template nginx fills in at start. ``${OPHQ_GATEWAY_SECRET}`` is
    the only placeholder; every other ``$name`` is an nginx variable, left alone.

    The proxy in front sends it the farm's path of the hub's name (decisions 129 and 133). Forward-auth asks
    Authelia on the stack network, and a person who has to sign in is sent to Authelia's sign-in page under
    the hub's name, which brings them back. The web app is built for the farm's path and gets it whole; the
    control-plane gets requests without it."""
    control = f"http://{comp.OPHQ_CONTROL_HOST}:{comp.OPHQ_CONTROL_PORT}"
    web = f"http://{comp.OPHQ_WEB_HOST}:3000"
    auth = auth_upstream(plan)
    path = comp.OPHQ_PATH
    return (
        f"# OpenPrintHQ Farm at {comp.ophq_public_url(plan)}, generated by the OpenPrintHQ installer for"
        f" {plan.install_id}.\n"
        "# People sign in through Authelia's forward-auth here; the proxy in front only forwards.\n\n"
        'map $http_upgrade $connection_upgrade {\n    default upgrade;\n    "" "";\n}\n\n'
        "# A request carrying a farm API key is judged by the key alone.\n"
        'map $http_authorization $ophq_bearer {\n    default 0;\n    "~*^Bearer ophqk_" 1;\n}\n'
        'map $http_x_api_key $ophq_header {\n    default 0;\n    "~^ophqk_" 1;\n}\n'
        'map "$ophq_bearer$ophq_header" $ophq_key {\n    default 1;\n    "00" 0;\n}\n\n'
        "# A page or an answer that does not say how long it may be kept is not kept.\n"
        'map "$upstream_http_cache_control|$upstream_http_content_type" $ophq_not_kept {\n    default "";\n'
        '    "~*^\\|(text/html|application/json)" no-store;\n}\n\n'
        "server {\n"
        "    listen 80;\n"
        "    server_name _;\n"
        "    # Model and plate uploads reach the farm whole.\n"
        "    client_max_body_size 0;\n"
        "    # TLS ends at the proxy in front, so a redirect stays relative rather than naming http://.\n"
        "    absolute_redirect off;\n"
        "    resolver 127.0.0.11 valid=10s ipv6=off;\n"
        "    # A page answers with a Link header that lists every module it preloads, which can pass\n"
        "    # the default 4 KB header buffer of nginx and turn the page into a 502.\n"
        "    proxy_buffer_size 16k;\n"
        "    proxy_buffers 8 16k;\n"
        "    proxy_busy_buffers_size 32k;\n\n"
        # Only for forward-auth's own questions.
        "    location = /__authelia {\n"
        "        internal;\n"
        f"        set $authelia {auth}/api/authz/auth-request;\n"
        "        proxy_pass $authelia;\n"
        "        proxy_pass_request_body off;\n"
        '        proxy_set_header Content-Length "";\n'
        "        proxy_set_header X-Original-Method $request_method;\n"
        "        proxy_set_header X-Original-URL https://$host$request_uri;\n"
        "        proxy_set_header X-Forwarded-For $remote_addr;\n"
        "    }\n\n"
        "    location @signin {\n"
        "        internal;\n"
        f"        return 302 https://$host{comp.AUTH_PATH}/?rd=https://$host$request_uri;\n"
        "    }\n\n"
        "    location @denied {\n"
        "        internal;\n"
        f"        return 302 https://$host{comp.AUTH_PATH}/denied?app={quote('the print farm')};\n"
        "    }\n\n"
        "    # For the installer's check: through here to Authelia, which answers without a sign-in.\n"
        f"    location = {path}/__auth_ping {{\n"
        f"        set $authelia_ping {auth}/api/health;\n"
        "        proxy_pass $authelia_ping;\n"
        "    }\n\n"
        "    # Only ever called between the farm's own containers.\n"
        f"    location {path}/api/internal/ {{\n        return 404;\n    }}\n\n"
        # Only these: the farm's other open pages under /api/pub, such as asking for an account, stay behind
        # the sign-in.
        "    # Dashboards and the browser extension carry a token of their own, which the farm checks.\n"
        f"    location ~ ^{path}/api/pub/(summary|metrics|v1/.+)$ {{\n"
        + _NO_IDENTITY
        + _strip_path("ophq_control_pub", control)
        + "    }\n\n"
        f"    location {path}/api/ {{\n"
        f"        if ($ophq_key) {{\n            rewrite ^{path}(/.*)$ /__ophq_key$1 last;\n        }}\n"
        + _SIGNED_IN
        + _strip_path("ophq_control", control)
        + "    }\n\n"
        "    location /__ophq_key/ {\n"
        "        internal;\n"
        # The address is set before the rewrite: "break" ends the rewrite directives, set among them.
        + _proxy_to("ophq_control_key", control).replace(
            "        proxy_pass", "        rewrite ^/__ophq_key(/.*)$ $1 break;\n        proxy_pass", 1
        )
        + _NO_IDENTITY
        + "    }\n\n"
        "    # Print-host uploads carry their own token, which the farm checks.\n"
        f"    location {path}/printhost/ {{\n"
        + _NO_IDENTITY
        + _strip_path("ophq_control_ph", control)
        + "    }\n\n"
        f"    location = {path} {{\n        return 301 {path}/;\n    }}\n\n"
        f"    location {path}/ {{\n" + _SIGNED_IN + _REFUSED_PAGE + _proxy_to("ophq_web", web) + "    }\n\n"
        "    # Everything else on the hub's name is the hub's, and never sent here.\n"
        "    location / {\n        return 404;\n    }\n"
        "}\n"
    )


def db_init() -> str:
    """Run by OpenPrintHQ's Postgres on its first start: the engine's database, beside the control-plane's."""
    return f"CREATE DATABASE {comp.OPHQ_ENGINE_DB} OWNER {comp.OPHQ_DB_USER};\n"


_SEED_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def seed_files(files: dict[str, str]) -> tuple[str, ...]:
    """A shell command for the seed container that writes these files into /seed, replacing what is there.
    A name may hold folders (``assets/locales/en/install.json``); each top folder named is replaced whole, and
    other folders are left alone. Contents go base64-encoded, so nothing in them is read by the shell."""
    parts = ["set -e", "find /seed -mindepth 1 -maxdepth 1 ! -type d -exec rm -f {} +"]
    folders = set()
    for name in files:
        pieces = name.split("/")
        if not all(_SEED_PART.match(p) for p in pieces):
            raise InstallerError("APPLY_INTERNAL_ERROR", f"bad seed file name {name}")
        if len(pieces) > 1:
            folders.add(pieces[0])
    for folder in sorted(folders):
        parts.append(f"rm -rf /seed/{folder}")
    for name, content in sorted(files.items()):
        if "/" in name:
            parts.append(f"mkdir -p /seed/{name.rsplit('/', 1)[0]}")
        data = base64.b64encode(content.encode()).decode()
        parts.append(f"echo {data} | base64 -d > /seed/{name}")
    return ("sh", "-c", " && ".join(parts))


# The control-plane, as the manager sets it up


def _default_http() -> httpx.Client:
    return httpx.Client(timeout=30, follow_redirects=False)


class ControlPlane:
    """OpenPrintHQ's control-plane, reached on the stack network as a named person: the gateway secret plus
    that person's address, exactly what the router passes on after forward-auth."""

    def __init__(
        self,
        base_url: str,
        gateway_secret: str,
        email: str,
        http: Callable[[], httpx.Client] = _default_http,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._headers = {"X-ophq-gateway": gateway_secret, "X-authentik-email": email}
        self._http = http

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            with self._http() as client:
                return client.request(method, f"{self.base_url}{path}", headers=self._headers, **kwargs)
        except httpx.HTTPError as exc:
            raise InstallerError("OPHQ_UNREACHABLE", f"{method} {path}: {type(exc).__name__}") from None

    def ready(self) -> None:
        """Raises until the control-plane answers, with its database migrated."""
        response = self._request("GET", "/api/health")
        if response.status_code != 200:
            raise InstallerError("OPHQ_NOT_READY", f"/api/health answered {response.status_code}")

    def claim_owner(self) -> bool:
        """Make this person's account, the first one, which OpenPrintHQ makes its owner. True when made now,
        False when it already existed. Refuses when someone else got there first."""
        response = self._request("POST", "/api/instance/claim", json={})
        if response.status_code == 409:
            return False
        if response.status_code != 200:
            raise InstallerError("OPHQ_API_REFUSED", f"claim answered {response.status_code}")
        if not response.json().get("owner"):
            raise InstallerError("OPHQ_OWNER_TAKEN")
        return True

    def instance(self) -> dict[str, Any]:
        response = self._request("GET", "/api/instance")
        if response.status_code != 200:
            raise InstallerError("OPHQ_NOT_READY", f"/api/instance answered {response.status_code}")
        return response.json()

    def mint_key(self, label: str = KEY_LABEL) -> str:
        """A control-scope API key, shown once. Old keys with the same label are revoked, so a retry leaves
        exactly one."""
        listed = self._request("GET", "/api/api-keys")
        if listed.status_code == 200:
            for key in listed.json():
                if key.get("label") == label:
                    self._request("DELETE", f"/api/api-keys/{key['id']}")
        response = self._request("POST", "/api/api-keys", json={"label": label, "scope": "control"})
        if response.status_code != 201:
            raise InstallerError("OPHQ_API_REFUSED", f"API key answered {response.status_code}")
        token = response.json().get("token")
        if not isinstance(token, str) or not token.startswith("ophqk_"):
            raise InstallerError("OPHQ_API_REFUSED", "the API key answer held no key")
        return token


def printers(base_url: str, api_key: str, http: Callable[[], httpx.Client] = _default_http) -> list[dict]:
    """OpenPrintHQ's printers, as the hub sees them: through the router, with the hub's key."""
    try:
        with http() as client:
            response = client.get(
                f"{base_url.rstrip('/')}/api/engine/api/v1/printers/",
                headers={"Authorization": f"Bearer {api_key}"},
            )
    except httpx.HTTPError as exc:
        raise InstallerError("OPHQ_UNREACHABLE", f"printers: {type(exc).__name__}") from None
    if response.status_code != 200:
        raise InstallerError("OPHQ_API_REFUSED", f"printers answered {response.status_code}")
    body = response.json()
    return body if isinstance(body, list) else body.get("printers", [])

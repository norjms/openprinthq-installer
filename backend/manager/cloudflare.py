"""Cloudflare, recommended and optional (decisions 14, 15 and 16, V2-CF).

With an API token scoped to editing DNS on the zones in use, the installer finds the zone of each public
name, creates the DNS records the installation needs, and lets the proxy prove a name to Let's Encrypt by a
DNS record instead of on port 80. The token is checked for real: a TXT record is made and removed beside each
name.

A storefront behind a router that cannot forward ports goes out through a Cloudflare Tunnel, made by its
owner in Cloudflare (a DNS edit token cannot make one); the installer runs ``cloudflared`` with its token
(V2-CF-04).
"""

import base64
import binascii
import json
from collections.abc import Callable
from typing import Any

import httpx

from manager.errors import InstallerError

API = "https://api.cloudflare.com/client/v4"
TRACE = "https://cloudflare.com/cdn-cgi/trace"
TOKEN_PAGE = "https://dash.cloudflare.com/profile/api-tokens"
TUNNEL_PAGE = "https://one.dash.cloudflare.com/"
CHECK_LABEL = "_artisanhub-check"
# Seconds certbot waits for a DNS challenge record to reach Cloudflare's servers.
PROPAGATION_SECONDS = 30


def _default_http() -> httpx.Client:
    return httpx.Client(timeout=30)


class Cloudflare:
    def __init__(self, token: str, http: Callable[[], httpx.Client] = _default_http) -> None:
        self.headers = {"Authorization": f"Bearer {token}"}
        self.http = http

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            with self.http() as client:
                response = client.request(method, API + path, headers=self.headers, **kwargs)
        except httpx.HTTPError as exc:
            raise InstallerError("CF_UNREACHABLE", f"{path}: {type(exc).__name__}") from None
        try:
            body = response.json()
        except ValueError:
            raise InstallerError("CF_API_REFUSED", f"{path} answered {response.status_code}") from None
        if response.status_code in (401, 403) or (body.get("errors") and not body.get("success")):
            codes = ", ".join(f"{e.get('code')}" for e in body.get("errors") or [])
            code = "CF_TOKEN_INVALID" if response.status_code == 401 else "CF_API_REFUSED"
            raise InstallerError(code, f"{method} {path}: {response.status_code} {codes}".strip())
        if response.status_code >= 400:
            raise InstallerError("CF_API_REFUSED", f"{method} {path}: {response.status_code}")
        return body.get("result")

    def verify(self) -> None:
        result = self._call("GET", "/user/tokens/verify")
        if not result or result.get("status") != "active":
            raise InstallerError("CF_TOKEN_INVALID", "the token is not active")

    def zone_for(self, name: str) -> tuple[str, str]:
        """The zone a name is in: its own, or the nearest parent the token can see."""
        labels = name.rstrip(".").split(".")
        for i in range(len(labels) - 1):
            candidate = ".".join(labels[i:])
            zones = self._call("GET", "/zones", params={"name": candidate}) or []
            if zones:
                zone = zones[0]
                if zone.get("status") != "active":
                    raise InstallerError("CF_ZONE_NOT_ACTIVE", f"{candidate} is {zone.get('status')}")
                return str(zone["id"]), str(zone["name"])
        raise InstallerError("CF_ZONE_NOT_FOUND", name)

    def records(self, zone_id: str, name: str, kind: str | None = None) -> list[dict[str, Any]]:
        params = {"name": name, "per_page": 100}
        if kind:
            params["type"] = kind
        return self._call("GET", f"/zones/{zone_id}/dns_records", params=params) or []

    def upsert(
        self,
        zone_id: str,
        kind: str,
        name: str,
        content: str,
        proxied: bool = False,
        priority: int | None = None,
    ) -> str:
        """Make one record of this type and name hold ``content``. Returns what changed: created, updated or
        nothing. Other records of the name are left alone."""
        body = {"type": kind, "name": name, "content": content, "ttl": 1, "proxied": proxied}
        if kind not in ("A", "AAAA", "CNAME"):
            body.pop("proxied")
        if priority is not None:
            body["priority"] = int(priority)
        found = self.records(zone_id, name, kind)
        if kind in ("TXT",):
            # Several TXT records can share a name (SPF beside a verification): match on the value's start.
            prefix = content.split(" ", 1)[0].strip('"')
            found = [r for r in found if str(r.get("content", "")).strip('"').startswith(prefix)]
        if not found:
            self._call("POST", f"/zones/{zone_id}/dns_records", json=body)
            return "created"
        record = found[0]
        same = str(record.get("content", "")).strip('"') == content.strip('"') and (
            "proxied" not in body or bool(record.get("proxied")) == proxied
        )
        if same:
            return "nothing"
        self._call("PATCH", f"/zones/{zone_id}/dns_records/{record['id']}", json=body)
        return "updated"

    def delete(self, zone_id: str, record_id: str) -> None:
        self._call("DELETE", f"/zones/{zone_id}/dns_records/{record_id}")

    def check_edit(self, zone_id: str, name: str) -> None:
        """Proves the token may edit the zone's DNS: a TXT record beside the name, made and removed."""
        probe = f"{CHECK_LABEL}.{name}"
        record = self._call(
            "POST",
            f"/zones/{zone_id}/dns_records",
            json={"type": "TXT", "name": probe, "content": '"ArtisanHub installer check"', "ttl": 60},
        )
        self.delete(zone_id, record["id"])

    def tunnel(self, account_id: str, tunnel_id: str) -> dict[str, Any]:
        return self._call("GET", f"/accounts/{account_id}/cfd_tunnel/{tunnel_id}") or {}


def public_ip(http: Callable[[], httpx.Client] = _default_http) -> str:
    """This network's public IPv4 address, as Cloudflare sees it."""
    try:
        with http() as client:
            text = client.get(TRACE).text
    except httpx.HTTPError as exc:
        raise InstallerError("PUBLIC_IP_UNKNOWN", f"{TRACE}: {type(exc).__name__}") from None
    for line in text.splitlines():
        if line.startswith("ip="):
            ip = line.removeprefix("ip=").strip()
            if ip.count(".") == 3:
                return ip
            raise InstallerError("PUBLIC_IP_UNKNOWN", f"not an IPv4 address: {ip}")
    raise InstallerError("PUBLIC_IP_UNKNOWN", f"{TRACE} said nothing about the address")


def tunnel_parts(token: str) -> tuple[str, str]:
    """(account, tunnel) from a tunnel token, which is base64 JSON with ``a``, ``t`` and ``s``."""
    try:
        body = json.loads(base64.b64decode(token.strip() + "=" * (-len(token.strip()) % 4)))
        return str(body["a"]), str(body["t"])
    except (binascii.Error, ValueError, KeyError, TypeError):
        raise InstallerError("CF_TUNNEL_TOKEN_INVALID", "not a Cloudflare Tunnel token") from None


def credentials(token: str) -> str:
    """The proxy's DNS challenge credentials for Cloudflare, in certbot's own format."""
    return f"dns_cloudflare_api_token = {token}"

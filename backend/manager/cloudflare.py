"""Cloudflare, recommended and optional (decisions 14, 15 and 16, V2-CF).

With an API token scoped to editing DNS on the zones in use, the installer finds the zone of each public
name, creates the DNS records the installation needs, and lets the proxy prove a name to Let's Encrypt by a
DNS record instead of on port 80. The token is checked for real: a TXT record is made and removed beside each
name.

A store customers reach through a Cloudflare Tunnel needs no open port: with a token that may also edit the
account's tunnels, the installer makes the tunnel, routes the store's name to the store, points the name's DNS
record at it, and runs ``cloudflared`` with the tunnel's own token (V2-CF-04, V2-CF-07).
"""

from collections.abc import Callable
from typing import Any

import httpx

from manager.errors import InstallerError

API = "https://api.cloudflare.com/client/v4"
TRACE = "https://cloudflare.com/cdn-cgi/trace"
TOKEN_PAGE = "https://dash.cloudflare.com/profile/api-tokens"
# Where a tunnel sends the store's name: the store's WordPress on the stack network.
STORE_SERVICE = "http://store-wordpress:80"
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

    def zone(self, name: str) -> dict[str, Any]:
        """The zone a name is in, as Cloudflare describes it, with its account: its own, or the nearest parent
        the token can see."""
        labels = name.rstrip(".").split(".")
        for i in range(len(labels) - 1):
            candidate = ".".join(labels[i:])
            zones = self._call("GET", "/zones", params={"name": candidate}) or []
            if zones:
                zone = zones[0]
                if zone.get("status") != "active":
                    raise InstallerError("CF_ZONE_NOT_ACTIVE", f"{candidate} is {zone.get('status')}")
                return dict(zone)
        raise InstallerError("CF_ZONE_NOT_FOUND", name)

    def zone_for(self, name: str) -> tuple[str, str]:
        zone = self.zone(name)
        return str(zone["id"]), str(zone["name"])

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
            json={"type": "TXT", "name": probe, "content": '"OpenPrintHQ installer check"', "ttl": 60},
        )
        self.delete(zone_id, record["id"])

    # Tunnels (V2-CF-07): made and configured in Cloudflare by the installer, run by cloudflared.

    def check_tunnels(self, account_id: str) -> None:
        """Proves the token may manage the account's tunnels, by listing them."""
        try:
            self._call(
                "GET", f"/accounts/{account_id}/cfd_tunnel", params={"per_page": 1, "is_deleted": "false"}
            )
        except InstallerError as exc:
            if exc.code == "CF_UNREACHABLE":
                raise
            raise InstallerError("CF_TUNNEL_NOT_ALLOWED", exc.detail) from None

    def ensure_tunnel(self, account_id: str, name: str) -> str:
        """The ID of the tunnel of this name, made if there is none. Its configuration is kept in Cloudflare,
        so cloudflared needs nothing but its token."""
        path = f"/accounts/{account_id}/cfd_tunnel"
        found = self._call("GET", path, params={"name": name, "is_deleted": "false"}) or []
        if found:
            return str(found[0]["id"])
        made = self._call("POST", path, json={"name": name, "config_src": "cloudflare"})
        return str(made["id"])

    def route(self, account_id: str, tunnel_id: str, hostname: str, service: str) -> None:
        """The tunnel sends ``hostname`` to ``service`` and answers anything else with a 404."""
        ingress = [{"hostname": hostname, "service": service}, {"service": "http_status:404"}]
        self._call(
            "PUT",
            f"/accounts/{account_id}/cfd_tunnel/{tunnel_id}/configurations",
            json={"config": {"ingress": ingress}},
        )

    def tunnel_healthy(self, account_id: str, tunnel_id: str) -> bool:
        """Whether Cloudflare has the tunnel connected: its status is "healthy" (or "degraded", connected with
        fewer connections than it may have)."""
        found = self._call("GET", f"/accounts/{account_id}/cfd_tunnel/{tunnel_id}") or {}
        return str(found.get("status", "")) in ("healthy", "degraded")

    def tunnel_token(self, account_id: str, tunnel_id: str) -> str:
        """The token cloudflared runs the tunnel with."""
        return str(self._call("GET", f"/accounts/{account_id}/cfd_tunnel/{tunnel_id}/token"))

    def point_at_tunnel(self, zone_id: str, name: str, tunnel_id: str) -> str:
        """The name's record becomes a proxied CNAME to the tunnel. Its A, AAAA or other CNAME records go
        first, since Cloudflare keeps no CNAME beside them, such as an A record from an install that went
        direct."""
        target = f"{tunnel_id}.cfargotunnel.com"
        for record in self.records(zone_id, name):
            kind = record.get("type")
            if kind in ("A", "AAAA") or (kind == "CNAME" and str(record.get("content")) != target):
                self.delete(zone_id, str(record["id"]))
        return self.upsert(zone_id, "CNAME", name, target, proxied=True)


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


def credentials(token: str) -> str:
    """The proxy's DNS challenge credentials for Cloudflare, in certbot's own format."""
    return f"dns_cloudflare_api_token = {token}"

"""The managed proxy's own API (decision 86, V1-PROXY-03 to 06).

NPMplus keeps the Nginx Proxy Manager API. Sign-in is a POST to /api/tokens, which sets a signed cookie
rather than returning a token, so this client keeps one cookie jar per session. The admin interface is
HTTPS with NPMplus's own self-signed certificate on port 81, reached only over the stack network: it is
never published on the host.

Everything here is idempotent: a certificate or proxy host is found by its domain names first and changed
in place, so applying again changes nothing.
"""

from collections.abc import Callable
from typing import Any

import httpx

from manager.errors import InstallerError

ADMIN_PORT = 81


def _default_client(base_url: str) -> httpx.Client:
    # verify=False: the admin interface uses NPMplus's own self-signed certificate, on a private network.
    return httpx.Client(base_url=base_url, verify=False, timeout=120, follow_redirects=False)  # noqa: S501


class NPMplus:
    def __init__(
        self,
        host: str,
        email: str,
        password: str,
        client: Callable[[str], httpx.Client] = _default_client,
    ) -> None:
        self._http = client(f"https://{host}:{ADMIN_PORT}")
        self._email = email
        self._password = password
        self._signed_in = False

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "NPMplus":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self._http.request(method, f"/api{path}", **kwargs)
        except httpx.HTTPError as exc:
            raise InstallerError(
                "PROXY_ADMIN_UNREACHABLE", f"{method} {path}: {type(exc).__name__}"
            ) from None
        if response.status_code >= 400:
            try:
                message = response.json().get("error", {}).get("message", "")
            except ValueError:
                message = response.text[:200]
            raise InstallerError("PROXY_API_REFUSED", f"{method} {path}: {response.status_code} {message}")
        return response.json() if response.content else None

    def ready(self) -> None:
        """Raises until the admin API answers."""
        self._call("GET", "/")

    def sign_in(self) -> None:
        if not self._signed_in:
            self._call("POST", "/tokens", json={"identity": self._email, "secret": self._password})
            self._signed_in = True

    # Certificates

    def certificates(self) -> list[dict[str, Any]]:
        self.sign_in()
        return self._call("GET", "/nginx/certificates") or []

    def _find_certificate(self, provider: str, names: list[str]) -> dict[str, Any] | None:
        for cert in self.certificates():
            if cert.get("provider") == provider and sorted(cert.get("domain_names") or []) == sorted(names):
                return cert
        return None

    def custom_certificate(self, nice_name: str, names: list[str], cert_pem: str, key_pem: str) -> int:
        """A certificate NPMplus did not obtain itself, such as one from the install's own authority."""
        found = None
        for cert in self.certificates():
            if cert.get("provider") == "other" and cert.get("nice_name") == nice_name:
                found = cert
        cert_id = (
            found["id"]
            if found
            else self._call(
                "POST", "/nginx/certificates", json={"provider": "other", "nice_name": nice_name}
            )["id"]
        )
        self._call(
            "POST",
            f"/nginx/certificates/{cert_id}/upload",
            files={
                "certificate": ("cert.pem", cert_pem.encode(), "application/x-pem-file"),
                "certificate_key": ("key.pem", key_pem.encode(), "application/x-pem-file"),
            },
        )
        return int(cert_id)

    def acme_certificate(self, names: list[str], dns: tuple[str, str, int] | None = None) -> int:
        """A certificate NPMplus obtains by ACME, from the server it was started with (V1-PROXY-04). With
        ``dns``, (provider, credentials, seconds to wait), the names are proven by a DNS record (V2-CF-03)."""
        found = self._find_certificate("letsencrypt", names)
        if found:
            return int(found["id"])
        meta: dict[str, Any] = {"dns_challenge": False}
        if dns is not None:
            provider, credentials, seconds = dns
            meta = {
                "dns_challenge": True,
                "dns_provider": provider,
                "dns_provider_credentials": credentials,
                "propagation_seconds": seconds,
            }
        try:
            created = self._call(
                "POST",
                "/nginx/certificates",
                json={"provider": "letsencrypt", "domain_names": names, "meta": meta},
            )
        except InstallerError as exc:
            if exc.code == "PROXY_API_REFUSED":
                raise InstallerError("PROXY_ACME_FAILED", exc.detail) from None
            raise
        return int(created["id"])

    # Proxy hosts

    def proxy_hosts(self) -> list[dict[str, Any]]:
        self.sign_in()
        return self._call("GET", "/nginx/proxy-hosts") or []

    def proxy_host(
        self,
        names: list[str],
        forward_host: str,
        forward_port: int,
        certificate_id: int,
        locations: list[tuple[str, str, int]] | None = None,
    ) -> int:
        """A proxy host for these names. ``locations`` are (path, host, port) sent somewhere else, such as
        the farm's paths of the hub's name (decision 129); NPMplus passes their requests on whole."""
        body = {
            "domain_names": names,
            "forward_scheme": "http",
            "forward_host": forward_host,
            "forward_port": forward_port,
            "certificate_id": certificate_id,
            "ssl_forced": True,
            "http2_support": True,
            "allow_websocket_upgrade": True,
            "block_exploits": False,
            "caching_enabled": False,
            # Model uploads are never limited by the proxy below the hub's own limit (V1-PROXY-06). NPMplus
            # sets no limit by default; this keeps it so if that default ever changes.
            "advanced_config": "client_max_body_size 0;",
            "enabled": True,
            "locations": [
                {
                    # A prefix that wins over any pattern location the host has.
                    "location_type": "^~ ",
                    "path": path,
                    "forward_scheme": "http",
                    "forward_host": target,
                    "forward_port": target_port,
                    "allow_websocket_upgrade": True,
                    "block_exploits": False,
                    "caching_enabled": False,
                    # As the host's own: no access list of NPMplus's ("global" follows the host's, public).
                    "npmplus_access_list_ids": [],
                    "npmplus_access_list_type": "global",
                    "advanced_config": "",
                }
                for path, target, target_port in (locations or [])
            ],
        }
        for host in self.proxy_hosts():
            if sorted(host.get("domain_names") or []) == sorted(names):
                if any(host.get(k) != v for k, v in body.items()):
                    self._call("PUT", f"/nginx/proxy-hosts/{host['id']}", json=body)
                return int(host["id"])
        return int(self._call("POST", "/nginx/proxy-hosts", json=body)["id"])

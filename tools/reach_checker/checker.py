"""The public reachability checker (decision 17, moved to v2 by decision 89, V2-CF-05).

A small service that fetches one URL from outside a home network, so the installer can tell whether a hub used
away from home can be reached from the internet. It is optional and disclosed: the installer uses it only when
it is configured with its address, and sends it only the URL and a throwaway token. Anyone can host their own.

Hardened as decision 17 asks:

- the URL has a fixed shape, ``https://<name>/api/setup/v1/reach/<token>``, the hub's own one-time check,
  so it cannot be pointed at anything else;
- the name must resolve, and only to public addresses: no private, loopback, link-local, reserved or
  multicast address, so it cannot reach into the network it runs in;
- the connection goes to the address it checked, never re-resolved, and redirects are not followed;
- the answer is read up to a few kilobytes, within a few seconds, and requests are limited per client and per
  name.

Standard library only, so it runs on any Python 3.11 or newer: ``python checker.py --port 8080``.
"""

import argparse
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

URL_SHAPE = re.compile(
    r"^https://(?P<host>[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+)"
    r"(?::(?P<port>\d{1,5}))?/api/setup/v1/reach/(?P<token>[A-Za-z0-9_-]{16,64})\Z",
    re.IGNORECASE,
)
MAX_BODY = 4096
TIMEOUT = 8.0
PER_CLIENT = (20, 3600.0)  # checks per client address per hour
PER_NAME = (10, 3600.0)  # checks per checked name per hour


class Refused(Exception):
    """The request is not one the checker answers."""


@dataclass
class Report:
    url: str
    addresses: list[str] = field(default_factory=list)
    tls_valid: bool = False
    tls_issuer: str = ""
    tls_error: str = ""
    status: int = 0
    answered: bool = False
    error: str = ""


def parse(url: str) -> tuple[str, int]:
    match = URL_SHAPE.match(url)
    if not match:
        raise Refused("the URL is not a hub's one-time check")
    host = match.group("host").lower()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise Refused("the URL names an address, not a hub's name")
    if host.rsplit(".", 1)[-1].isdigit():
        raise Refused("the URL names an address, not a hub's name")
    port = int(match.group("port") or 443)
    if not 1 <= port <= 65535:
        raise Refused("bad port")
    return host, port


def public_only(addresses: list[str]) -> list[str]:
    if not addresses:
        raise Refused("the name does not resolve")
    for text in addresses:
        ip = ipaddress.ip_address(text)
        if not ip.is_global or ip.is_multicast:
            raise Refused(f"the name resolves to a non-public address, {text}")
    return addresses


def _resolve(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return []
    return sorted({info[4][0] for info in infos})


def _issuer(cert: dict[str, Any]) -> str:
    for rdn in cert.get("issuer", ()):
        for key, value in rdn:
            if key == "organizationName":
                return str(value)
    return ""


def fetch(host: str, port: int, path: str, address: str) -> tuple[int, bytes, bool, str, str]:
    """GET ``path`` from ``address``, presenting ``host``: (status, body, tls valid, issuer, tls error). The
    certificate is checked first; when it fails, the request is made without checking, to say whether the hub
    answers at all."""
    raw = socket.create_connection((address, port), timeout=TIMEOUT)
    valid, issuer, error = True, "", ""
    try:
        try:
            wrapped = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        except ssl.SSLError as exc:
            valid, error = False, getattr(exc, "verify_message", "") or exc.__class__.__name__
            raw.close()
            raw = socket.create_connection((address, port), timeout=TIMEOUT)
            loose = ssl.create_default_context()
            loose.check_hostname = False
            loose.verify_mode = ssl.CERT_NONE
            wrapped = loose.wrap_socket(raw, server_hostname=host)
        if valid:
            issuer = _issuer(wrapped.getpeercert() or {})
        wrapped.settimeout(TIMEOUT)
        request = f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: artisanhub-reach-checker\r\n"
        wrapped.sendall((request + "Accept: application/json\r\nConnection: close\r\n\r\n").encode())
        data = b""
        deadline = time.monotonic() + TIMEOUT
        while len(data) < MAX_BODY + 4096 and time.monotonic() < deadline:
            chunk = wrapped.recv(4096)
            if not chunk:
                break
            data += chunk
        wrapped.close()
    finally:
        raw.close()
    head, _, body = data.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n", 1)[0].decode("latin-1")
    parts = status_line.split(" ")
    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    return status, body[:MAX_BODY], valid, issuer, error


class Limits:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.seen: dict[str, list[float]] = {}
        self.lock = threading.Lock()
        self.clock = clock

    def take(self, key: str, limit: tuple[int, float]) -> None:
        count, window = limit
        now = self.clock()
        with self.lock:
            recent = [t for t in self.seen.get(key, []) if now - t < window]
            if len(recent) >= count:
                raise Refused("too many checks; try again later")
            recent.append(now)
            self.seen[key] = recent


def check(
    url: str,
    client: str,
    limits: Limits,
    resolve: Callable[[str, int], list[str]] = _resolve,
    get: Callable[[str, int, str, str], tuple[int, bytes, bool, str, str]] = fetch,
) -> Report:
    host, port = parse(url)
    limits.take(f"client:{client}", PER_CLIENT)
    limits.take(f"name:{host}", PER_NAME)
    report = Report(url=url)
    report.addresses = public_only(resolve(host, port))
    path = url[url.index("/api/setup/v1/reach/") :]
    try:
        status, body, valid, issuer, error = get(host, port, path, report.addresses[0])
    except OSError as exc:
        report.error = exc.__class__.__name__
        return report
    report.status, report.tls_valid, report.tls_issuer, report.tls_error = status, valid, issuer, error
    # 3xx is reported, never followed.
    try:
        report.answered = status == 200 and json.loads(body or b"{}").get("ok") is True
    except ValueError:
        report.answered = False
    return report


def serve(port: int) -> None:
    limits = Limits()

    class Handler(BaseHTTPRequestHandler):
        server_version = "artisanhub-reach-checker"

        def _send(self, code: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/v1/check":
                self._send(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > 1024:
                self._send(413, {"error": "too large"})
                return
            try:
                url = str(json.loads(self.rfile.read(length) or b"{}").get("url", ""))
                report = check(url, self.client_address[0], limits)
            except Refused as exc:
                self._send(400, {"error": str(exc)})
                return
            except (ValueError, AttributeError):
                self._send(400, {"error": "send JSON with the url"})
                return
            self._send(200, asdict(report))

        def log_message(self, fmt: str, *args: Any) -> None:
            # Only that a check was made: never the URL, which carries the token.
            pass

    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()  # noqa: S104


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--port", type=int, default=8080)
    serve(parser.parse_args().port)

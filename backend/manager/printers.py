"""Work out what kind of printer answers at an address (B3).

The person installing usually knows the printer's address, not its brand's ports, so preflight asks the
printer instead. Every probe reads only what the printer shows anyone on the network, without signing in:

- Bambu Lab: the TLS certificate on 8883 (MQTT) or 990 (file transfer) is issued by Bambu Lab's own CA
  ("BBL CA", "BBL Device CA ..."), and its common name is the printer's serial number, whose first three
  characters name the model.
- Klipper: Moonraker's ``/server/info`` on 7125, or on 80 behind Mainsail or Fluidd, reports ``klippy_state``;
  ``/printer/info`` gives the printer's host name.
- Prusa: PrusaLink asks for a sign-in with the realm "Printer API", or names itself in ``/api/version``.
- OctoPrint: ``/api/version`` names OctoPrint, or its sign-in page does, with the X-Clacks-Overhead header
  OctoPrint always sends.
- Elegoo: SDCP printers answer the discovery message ``M99999`` on UDP 3000 with their name and model.

The probes run at the same time, so an address that answers nothing costs one timeout (three seconds), not one
per probe.
"""

import json
import socket
import ssl
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import httpx
from cryptography import x509
from cryptography.x509.oid import NameOID

# Printers answer slowly: a Bambu Lab H2D takes about two seconds to finish its TLS handshake, and PrusaLink's
# small web server is not quick either. The probes run at once, so this is also the most the check waits.
TIMEOUT = 3.0
BODY_LIMIT = 65536

# The first three characters of a Bambu Lab serial number name the model. Unknown codes still identify a
# Bambu Lab printer; only the model is left out.
BAMBU_MODELS = {
    "00M": "X1 Carbon",
    "00W": "X1",
    "03W": "X1E",
    "01S": "P1P",
    "01P": "P1S",
    "030": "A1 mini",
    "039": "A1",
    "094": "H2D",
}


@dataclass(frozen=True)
class Printer:
    kind: str  # bambu, klipper, prusalink, octoprint, elegoo
    name: str  # what to call it: "Bambu Lab H2D", "Klipper", ...
    port: int
    about: str = ""  # serial number, host name or software version, when the printer gives one

    def describe(self) -> str:
        return f"{self.name} ({self.about})" if self.about else self.name


@dataclass(frozen=True)
class HttpAnswer:
    status: int
    headers: dict[str, str]  # names in lower case
    body: str


def _tls_certificate(host: str, port: int, timeout: float) -> x509.Certificate | None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # only reading who issued it, never trusting it
    with socket.create_connection((host, port), timeout=timeout) as raw:
        with context.wrap_socket(raw) as tls:
            der = tls.getpeercert(binary_form=True)
    return x509.load_der_x509_certificate(der) if der else None


def _http_get(url: str, timeout: float, follow: bool = False) -> HttpAnswer:
    with httpx.Client(timeout=timeout, verify=False, follow_redirects=follow) as client:
        with client.stream("GET", url) as response:
            body = b""
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) >= BODY_LIMIT:
                    break
            headers = {k.lower(): v for k, v in response.headers.items()}
            return HttpAnswer(response.status_code, headers, body[:BODY_LIMIT].decode("utf-8", "replace"))


def _udp_ask(host: str, port: int, payload: bytes, timeout: float) -> bytes:
    family, kind, proto, _, address = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)[0]
    with socket.socket(family, kind, proto) as sock:
        sock.settimeout(timeout)
        sock.sendto(payload, address)
        data, _ = sock.recvfrom(65535)
    return data


@dataclass(frozen=True)
class Probes:
    """How the network is asked. Tests replace these with recorded answers."""

    tls_certificate: Callable[[str, int, float], x509.Certificate | None] = _tls_certificate
    http_get: Callable[..., HttpAnswer] = _http_get
    udp_ask: Callable[[str, int, bytes, float], bytes] = _udp_ask
    timeout: float = TIMEOUT
    workers: int = field(default=8)


def _url(host: str, port: int, path: str) -> str:
    shown = f"[{host}]" if ":" in host else host
    scheme = "https" if port == 443 else "http"
    return f"{scheme}://{shown}:{port}{path}"


def _json(text: str) -> dict:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _bambu(probes: Probes, host: str, port: int) -> Printer | None:
    cert = probes.tls_certificate(host, port, probes.timeout)
    if cert is None:
        return None
    issuer = " ".join(a.value for a in cert.issuer if isinstance(a.value, str))
    if "BBL" not in issuer:
        return None
    names = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    serial = str(names[0].value) if names else ""
    model = BAMBU_MODELS.get(serial[:3].upper(), "")
    return Printer("bambu", f"Bambu Lab {model}".strip(), port, f"serial {serial}" if serial else "")


def _klipper(probes: Probes, host: str, port: int) -> Printer | None:
    info = _json(probes.http_get(_url(host, port, "/server/info"), probes.timeout).body).get("result")
    if not isinstance(info, dict) or "klippy_state" not in info:
        return None
    about = ""
    try:
        printer = _json(probes.http_get(_url(host, port, "/printer/info"), probes.timeout).body).get("result")
        if isinstance(printer, dict) and printer.get("hostname"):
            about = f"host {printer['hostname']}"
    except (OSError, httpx.HTTPError):
        pass
    return Printer("klipper", "Klipper", port, about)


def _web(probes: Probes, host: str, port: int) -> Printer | None:
    """PrusaLink or OctoPrint, from the API's version call and, for OctoPrint, its sign-in page."""
    answer = probes.http_get(_url(host, port, "/api/version"), probes.timeout)
    challenge = answer.headers.get("www-authenticate", "")
    if answer.status == 401 and 'realm="Printer API"' in challenge:
        return Printer("prusalink", "Prusa (PrusaLink)", port)
    text = str(_json(answer.body).get("text", ""))
    if "PrusaLink" in text:
        return Printer("prusalink", "Prusa (PrusaLink)", port, text)
    if text.startswith("OctoPrint"):
        return Printer("octoprint", "OctoPrint", port, text.removeprefix("OctoPrint").strip())
    if "x-clacks-overhead" in answer.headers or answer.status in (401, 403):
        page = probes.http_get(_url(host, port, "/"), probes.timeout, follow=True)
        if "OctoPrint" in page.body:
            return Printer("octoprint", "OctoPrint", port)
    return None


def _elegoo(probes: Probes, host: str, port: int) -> Printer | None:
    data = _json(probes.udp_ask(host, port, b"M99999", probes.timeout).decode("utf-8", "replace")).get("Data")
    if not isinstance(data, dict):
        return None
    attributes = data.get("Attributes") if isinstance(data.get("Attributes"), dict) else data
    brand = str(attributes.get("BrandName") or "Elegoo").strip().title()
    model = str(attributes.get("MachineName") or "").strip()
    name = str(attributes.get("Name") or "").strip()
    return Printer(
        "elegoo", f"{brand} {model}".strip(), port, f"named {name}" if name and name != model else ""
    )


# What is tried, most specific first. With a port in the address, only the probes for that port run.
PROBES: tuple[tuple[Callable[[Probes, str, int], Printer | None], int], ...] = (
    (_bambu, 8883),
    (_bambu, 990),
    (_klipper, 7125),
    (_klipper, 80),
    (_web, 80),
    (_elegoo, 3000),
    (_web, 443),
)


def identify(host: str, port: int | None = None, probes: Probes | None = None) -> Printer | None:
    """The printer at host, or None when nothing there looks like a printer the installer knows."""
    probes = probes or Probes()
    chosen = [(probe, p) for probe, p in PROBES if port is None or p == port]
    if port is not None and not chosen:
        chosen = [(_klipper, port), (_web, port), (_bambu, port)]

    def attempt(item):
        probe, p = item
        try:
            return probe(probes, host, p)
        except (OSError, ssl.SSLError, httpx.HTTPError, ValueError):
            return None

    # All at once, but answered in order of priority: the first printer found, once every probe before it has
    # given up. Probes still waiting on a slower address are not waited for.
    pool = ThreadPoolExecutor(max_workers=probes.workers)
    try:
        for future in [pool.submit(attempt, item) for item in chosen]:
            printer = future.result()
            if printer:
                return printer
        return None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

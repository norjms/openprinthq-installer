"""Recognising a printer from what it shows the network (B3, V1-PRE-01). The answers are the ones real
printers gave on 2026-11-10: a Bambu Lab H2D, a newer Bambu Lab, Klipper (Moonraker), PrusaLink and OctoPrint.
Elegoo's answer follows its SDCP discovery reply."""

import datetime
import json

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from manager.printers import PROBES, HttpAnswer, Probes, identify


def _certificate(serial: str, issuer_org: str, issuer_cn: str) -> x509.Certificate:
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, serial)]))
        .issuer_name(
            x509.Name(
                [
                    x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
                    x509.NameAttribute(NameOID.ORGANIZATION_NAME, issuer_org),
                    x509.NameAttribute(NameOID.COMMON_NAME, issuer_cn),
                ]
            )
        )
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )


class Network:
    """Recorded answers by (port, path); anything not recorded is refused, as a closed port would be."""

    def __init__(self, tls=None, http=None, udp=None):
        self.tls = tls or {}
        self.http = http or {}
        self.udp = udp or {}
        self.asked = []

    def probes(self) -> Probes:
        return Probes(tls_certificate=self.tls_certificate, http_get=self.http_get, udp_ask=self.udp_ask)

    def tls_certificate(self, host, port, timeout):
        self.asked.append(("tls", port))
        if port not in self.tls:
            raise ConnectionRefusedError(111, "Connection refused")
        return self.tls[port]

    def http_get(self, url, timeout, follow=False):
        port = int(url.split(":")[2].split("/")[0])
        path = "/" + url.split("/", 3)[3]
        self.asked.append(("http", port, path))
        if (port, path) not in self.http:
            raise ConnectionRefusedError(111, "Connection refused")
        return self.http[(port, path)]

    def udp_ask(self, host, port, payload, timeout):
        self.asked.append(("udp", port))
        if port not in self.udp:
            raise TimeoutError("timed out")
        assert payload == b"M99999"
        return self.udp[port]


def _ok(body: dict | str, status: int = 200, headers: dict | None = None) -> HttpAnswer:
    text = body if isinstance(body, str) else json.dumps(body)
    return HttpAnswer(status, headers or {"content-type": "application/json"}, text)


@pytest.mark.req("V1-PRE-01")
def test_a_bambu_lab_h2d_is_named_from_its_certificate_and_serial():
    cert = _certificate("0948AD5C0204357", "BBL Technologies Co., Ltd", "BBL CA")
    printer = identify("192.0.2.224", None, Network(tls={8883: cert, 990: cert}).probes())
    assert printer.kind == "bambu" and printer.port == 8883
    assert printer.describe() == "Bambu Lab H2D (serial 0948AD5C0204357)"


@pytest.mark.req("V1-PRE-01")
def test_a_bambu_lab_model_the_installer_does_not_know_is_still_bambu_lab():
    cert = _certificate("31B8AP610800641", "BBL Technologies Co. Ltd", "BBL Device CA O1C2-V2")
    printer = identify("192.0.2.60", None, Network(tls={990: cert}).probes())
    assert printer.kind == "bambu" and printer.port == 990
    assert printer.describe() == "Bambu Lab (serial 31B8AP610800641)"


@pytest.mark.req("V1-PRE-01")
def test_a_certificate_from_anyone_else_is_not_bambu_lab():
    cert = _certificate("mqtt.example", "Example Org", "Example CA")
    assert identify("192.0.2.9", None, Network(tls={8883: cert}).probes()) is None


@pytest.mark.req("V1-PRE-01")
def test_klipper_is_found_through_moonraker_with_its_host_name():
    network = Network(
        http={
            (7125, "/server/info"): _ok({"result": {"klippy_connected": True, "klippy_state": "ready"}}),
            (7125, "/printer/info"): _ok({"result": {"state": "ready", "hostname": "voron24"}}),
        }
    )
    printer = identify("192.0.2.181", None, network.probes())
    assert printer.kind == "klipper" and printer.port == 7125
    assert printer.describe() == "Klipper (host voron24)"


@pytest.mark.req("V1-PRE-01")
def test_klipper_behind_mainsail_on_port_80_is_found_too():
    network = Network(http={(80, "/server/info"): _ok({"result": {"klippy_state": "startup"}})})
    printer = identify("192.0.2.182", None, network.probes())
    assert printer.kind == "klipper" and printer.port == 80


@pytest.mark.req("V1-PRE-01")
def test_prusalink_is_known_by_the_sign_in_it_asks_for():
    challenge = 'Digest realm="Printer API", nonce="d6a47a540003720d", stale=false'
    network = Network(http={(80, "/api/version"): _ok("", 401, {"www-authenticate": challenge})})
    printer = identify("192.0.2.37", None, network.probes())
    assert printer.kind == "prusalink" and printer.describe() == "Prusa (PrusaLink)"


@pytest.mark.req("V1-PRE-01")
def test_octoprint_is_known_by_its_version_answer():
    body = {"api": "0.1", "server": "1.10.0", "text": "OctoPrint 1.10.0"}
    printer = identify("192.0.2.203", None, Network(http={(80, "/api/version"): _ok(body)}).probes())
    assert printer.kind == "octoprint" and printer.describe() == "OctoPrint (1.10.0)"


@pytest.mark.req("V1-PRE-01")
def test_octoprint_that_needs_a_sign_in_is_known_by_its_sign_in_page():
    forbidden = _ok(
        {"error": "You don't have the permission"}, 403, {"x-clacks-overhead": "GNU Terry Pratchett"}
    )
    page = _ok("<title>OctoPrint Login</title>", 200, {"content-type": "text/html"})
    network = Network(http={(80, "/api/version"): forbidden, (80, "/"): page})
    printer = identify("192.0.2.73", None, network.probes())
    assert printer.kind == "octoprint" and printer.describe() == "OctoPrint"


@pytest.mark.req("V1-PRE-01")
def test_an_elegoo_printer_answers_the_sdcp_discovery_message():
    reply = {
        "Id": "abc",
        "Data": {
            "Name": "Shop Carbon",
            "MachineName": "Centauri Carbon",
            "BrandName": "ELEGOO",
            "MainboardID": "x",
        },
    }
    printer = identify("192.0.2.70", None, Network(udp={3000: json.dumps(reply).encode()}).probes())
    assert printer.kind == "elegoo" and printer.port == 3000
    assert printer.describe() == "Elegoo Centauri Carbon (named Shop Carbon)"


@pytest.mark.req("V1-PRE-01")
def test_an_ordinary_web_server_is_not_a_printer():
    network = Network(
        http={(80, "/api/version"): _ok("<html>router</html>", 404, {"content-type": "text/html"})}
    )
    assert identify("192.0.2.1", None, network.probes()) is None


@pytest.mark.req("V1-PRE-01")
def test_nothing_answering_is_none_and_every_probe_was_tried_once():
    network = Network()
    assert identify("192.0.2.250", None, network.probes()) is None
    assert len(network.asked) == len(PROBES)


@pytest.mark.req("V1-PRE-01")
def test_a_port_in_the_address_limits_the_probes_to_that_port():
    network = Network(http={(7125, "/server/info"): _ok({"result": {"klippy_state": "ready"}})})
    printer = identify("192.0.2.181", 7125, network.probes())
    assert printer.kind == "klipper"
    assert {entry[1] for entry in network.asked} == {7125}


@pytest.mark.req("V1-PRE-01")
def test_an_unusual_port_in_the_address_is_still_asked_as_a_printer():
    network = Network(http={(8081, "/api/version"): _ok({"text": "OctoPrint 1.11.2"})})
    printer = identify("192.0.2.203", 8081, network.probes())
    assert printer.kind == "octoprint" and printer.port == 8081

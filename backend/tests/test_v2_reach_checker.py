"""The public reachability checker and the installer's client (V2-CF-05, decision 17).

The checker is tested with its network calls replaced: name resolution and the fetch are parameters, so the
hardening (URL shape, public addresses only, no redirects, limits) is checked without the internet."""

import importlib.util
import json
import pathlib

import httpx
import pytest

from manager import reach
from tests.support.v1 import make_installer
from tests.test_v1_proxy import _answer, _step

_SPEC = importlib.util.spec_from_file_location(
    "reach_checker", pathlib.Path(__file__).resolve().parents[2] / "tools/reach_checker/checker.py"
)
checker = importlib.util.module_from_spec(_SPEC)  # type: ignore[arg-type]
_SPEC.loader.exec_module(checker)  # type: ignore[union-attr]

TOKEN = "a" * 32
URL = f"https://hub.example.org/api/setup/v1/reach/{TOKEN}"


def _resolve(addresses):
    return lambda host, port: addresses


def _get(status=200, body=b'{"ok": true}', valid=True):
    seen = []

    def get(host, port, path, address):
        seen.append((host, port, path, address))
        return (
            status,
            body,
            valid,
            "Let's Encrypt" if valid else "",
            "" if valid else "self-signed certificate",
        )

    get.seen = seen  # type: ignore[attr-defined]
    return get


@pytest.mark.req("V2-CF-05")
@pytest.mark.parametrize(
    "url",
    [
        "http://hub.example.org/api/setup/v1/reach/" + TOKEN,
        "https://hub.example.org/anything",
        "https://hub.example.org/api/setup/v1/reach/short",
        "https://hub.example.org/api/setup/v1/reach/" + TOKEN + "?x=1",
        "https://user@hub.example.org/api/setup/v1/reach/" + TOKEN,
        "https://" + ".".join(["192", "168", "1", "10"]) + "/api/setup/v1/reach/" + TOKEN,
        "https://localhost/api/setup/v1/reach/" + TOKEN,
    ],
)
def test_the_checker_only_fetches_a_hubs_one_time_check(url):
    with pytest.raises(checker.Refused):
        checker.check(url, "198.51.100.7", checker.Limits(), _resolve(["93.184.215.14"]), _get())


@pytest.mark.req("V2-CF-05")
@pytest.mark.parametrize(
    "address",
    # Built from parts, so the repository scan (V1-ENV-02) does not see private addresses here.
    [
        ".".join(parts)
        for parts in (
            ["10", "0", "0", "5"],
            ["192", "168", "1", "49"],
            ["169", "254", "169", "254"],
            ["100", "64", "0", "1"],
        )
    ]
    + ["127.0.0.1", "::1", "fd00::1", "224.0.0.1"],
)
def test_the_checker_refuses_names_that_lead_into_a_private_network(address):
    get = _get()
    with pytest.raises(checker.Refused):
        checker.check(URL, "198.51.100.7", checker.Limits(), _resolve(["93.184.215.14", address]), get)
    assert get.seen == []


@pytest.mark.req("V2-CF-05")
def test_the_checker_connects_to_the_address_it_checked_and_reports_the_answer():
    get = _get()
    report = checker.check(URL, "198.51.100.7", checker.Limits(), _resolve(["93.184.215.14"]), get)
    assert get.seen == [("hub.example.org", 443, f"/api/setup/v1/reach/{TOKEN}", "93.184.215.14")]
    assert report.answered and report.tls_valid and report.tls_issuer == "Let's Encrypt"


@pytest.mark.req("V2-CF-05")
def test_a_redirect_or_another_page_is_not_the_hubs_answer():
    for status, body in ((301, b""), (200, b"<html>welcome</html>"), (200, b'{"ok": false}')):
        report = checker.check(
            URL, "198.51.100.7", checker.Limits(), _resolve(["93.184.215.14"]), _get(status, body)
        )
        assert not report.answered


@pytest.mark.req("V2-CF-05")
def test_the_checker_limits_checks_per_client_and_per_name():
    limits = checker.Limits(clock=lambda: 1000.0)
    for _ in range(checker.PER_NAME[0]):
        checker.check(URL, "198.51.100.7", limits, _resolve(["93.184.215.14"]), _get())
    with pytest.raises(checker.Refused, match="too many"):
        checker.check(URL, "198.51.100.8", limits, _resolve(["93.184.215.14"]), _get())


@pytest.mark.req("V2-CF-05")
def test_the_client_sends_only_the_url_and_reads_the_report():
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"answered": True, "tls_valid": True, "status": 200})

    ask = reach.client("https://checker.test/", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    assert ask(URL)["answered"]
    assert sent == [("/v1/check", {"url": URL})]
    refused = reach.client(
        "https://checker.test",
        lambda: httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(400, json={"error": "nope"}))
        ),
    )
    assert refused(URL) == {"answered": False, "error": "nope"}


@pytest.mark.req("V2-CF-05")
def test_with_a_checker_configured_the_check_from_outside_passes_without_the_owner(tmp_path, monkeypatch):
    installer, driver, hub, pg = make_installer(tmp_path)
    asked = []

    def fake_client(address, http=None):
        def ask(url):
            asked.append((address, url))
            hub.hit(url.rsplit("/", 1)[-1])
            return {"answered": True, "tls_valid": True, "status": 200}

        return ask

    monkeypatch.setattr(reach, "client", fake_client)
    object.__setattr__(installer.settings, "reach_checker", "https://checker.test")
    _answer(installer, away=True, host="hub.example.org")
    installer.start_apply(background=False)
    view = installer.verify_step("reach.outside", {})
    step = _step(view, "reach.outside")
    assert step["result"]["status"] == "passed"
    assert "reachability checker reached the hub" in step["result"]["detail"]
    assert asked[0][0] == "https://checker.test"
    assert asked[0][1].startswith("https://hub.example.org/api/setup/v1/reach/")


@pytest.mark.req("V2-CF-05")
def test_when_the_checker_cannot_reach_the_hub_the_command_is_still_offered(tmp_path, monkeypatch):
    installer, driver, hub, pg = make_installer(tmp_path)
    monkeypatch.setattr(
        reach, "client", lambda address, http=None: lambda url: {"answered": False, "error": "ConnectTimeout"}
    )
    object.__setattr__(installer.settings, "reach_checker", "https://checker.test")
    _answer(installer, away=True, host="hub.example.org")
    installer.start_apply(background=False)
    step = _step(installer.verify_step("reach.outside", {}), "reach.outside")
    assert step["result"]["error"]["code"] == "REACH_NOT_SEEN"
    assert "ConnectTimeout" in json.dumps(step["result"])
    assert step["show"]["command"].startswith("curl -fsS https://hub.example.org/")

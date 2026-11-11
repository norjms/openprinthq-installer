"""The license agreement's terms (B12 to B17): published on GitHub, a new version asked again, and every
acceptance sent with the installation's fingerprint (V2-LIC). Fakes only; no network."""

import dataclasses
import hashlib
import importlib.util
import json
import pathlib
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import httpx
import pytest

from manager import license as lic
from manager.main import create_app
from tests.support.api import signed_in
from tests.support.v1 import make_installer

_SPEC = importlib.util.spec_from_file_location(
    "acceptance_recorder",
    pathlib.Path(__file__).resolve().parents[2] / "tools/acceptance_recorder/recorder.py",
)
rec = importlib.util.module_from_spec(_SPEC)  # type: ignore[arg-type]
_SPEC.loader.exec_module(rec)  # type: ignore[union-attr]

URL = "https://raw.githubusercontent.com/norjms/artisan-hub-legal/main/installer-license.md"


def newer(version: str = "3") -> str:
    body = lic.bundled().replace(f"Version {lic.LICENSE_VERSION},", f"Version {version},", 1)
    return body + "\n## 11. New terms\n\nSomething new.\n"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.req("V2-LIC-01")
def test_the_agreement_says_who_owns_what_how_it_changes_and_the_new_cap():
    body = lic.bundled()
    assert lic.LICENSE_VERSION == "2"
    assert "James Norman develops and owns the Installer, the ArtisanHub hub and ArtisanHub Farm" in body
    assert "owning them does not limit what that license lets you do" in body
    assert "A new version binds you only once you accept it" in body
    assert "or 1 US dollar if you paid\nnothing" in body and "50 US dollars" not in body
    assert "fingerprint of this installation" in body


@pytest.mark.req("V2-LIC-02")
def test_the_published_text_is_used_cached_and_checked(tmp_path):
    clock = Clock()
    calls = []

    def fetch(url):
        calls.append(url)
        return newer()

    terms = lic.Terms(tmp_path, URL, fetch=fetch, clock=clock)
    assert terms.current() == lic.bundled() and terms.source == "shipped"  # nothing fetched yet
    assert terms.current(refresh=True) == newer() and terms.source == "published"
    assert (tmp_path / lic.CACHE_FILE).read_text() == newer()
    # At most once an hour.
    terms.current(refresh=True)
    assert calls == [URL]
    clock.now += lic.REFRESH_SECONDS
    terms.current(refresh=True)
    assert len(calls) == 2
    # A restart starts from the last good copy, without the network.
    assert lic.Terms(tmp_path, URL, fetch=lambda u: "", clock=clock).current() == newer()

    # Something that is not the agreement, or no answer at all, changes nothing.
    for answer in ("<html>Not Found</html>", "# ArtisanHub Installer License Agreement\nno version line\n"):
        bad = lic.Terms(tmp_path / answer[:3].strip("<#"), URL, fetch=lambda u, a=answer: a, clock=clock)
        assert bad.current(refresh=True) == lic.bundled()

    def down(url):
        raise httpx.ConnectError("no network")

    (tmp_path / "off").mkdir()
    assert lic.Terms(tmp_path / "off", URL, fetch=down, clock=clock).current(refresh=True) == lic.bundled()
    # No address: the shipped text only.
    assert lic.Terms(tmp_path / "off", "", fetch=fetch, clock=clock).current(refresh=True) == lic.bundled()


@pytest.mark.req("V2-LIC-03")
def test_a_new_version_is_asked_again_and_nothing_goes_on_until_it_is_accepted(tmp_path):
    installer, *_ = make_installer(tmp_path)  # accepted the shipped text
    client = signed_in(create_app(installer.settings, installer))
    assert client.post("/api/v1/install/preflight", json={}).status_code == 200

    installer.terms = lic.Terms(installer.settings.data_dir, URL, fetch=lambda u: newer(), clock=Clock())
    view = client.get("/api/v1/install/license").json()
    assert view["version"] == "3" and view["accepted"] is None and view["updated"] is True
    assert view["source"] == "published"
    refused = client.post("/api/v1/install/preflight", json={})
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "LICENSE_NOT_ACCEPTED"
    assert client.get("/api/v1/install/state").json()["license"] == {"accepted": False, "version": "3"}

    # Accepting the old version is refused; the new one is taken, and both acceptances are kept.
    stale = client.post("/api/v1/install/license/accept", json={"version": lic.LICENSE_VERSION})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "LICENSE_VERSION_CHANGED"
    accepted = client.post("/api/v1/install/license/accept", json={"version": "3"}).json()
    assert accepted["accepted"]["sha256"] == lic.fingerprint(newer())
    kept = json.loads((installer.settings.data_dir / "license.json").read_text())["acceptances"]
    assert [r["version"] for r in kept] == [lic.LICENSE_VERSION, "3"]
    assert client.post("/api/v1/install/preflight", json={}).status_code == 200


@pytest.mark.req("V2-LIC-04")
def test_each_acceptance_is_sent_with_the_installations_fingerprint_and_resent_until_recorded(tmp_path):
    installer, driver, *_ = make_installer(tmp_path, license_accepted=False)
    driver.host = dataclasses.replace(driver.host, engine_id="ABCD:EFGH")
    sent = []
    up = {"ok": False}

    class Answer:
        def __init__(self, status):
            self.status_code = status

        def json(self):
            return {"receipt": "r-1"}

    def post(url, json, timeout):
        sent.append((url, json))
        if not up["ok"]:
            raise httpx.ConnectError("down")
        return Answer(201)

    import manager.license as module

    original = module.httpx.post
    module.httpx.post = post
    try:
        installer.settings = dataclasses.replace(
            installer.settings, license_record_url="https://record.example/v1/acceptances"
        )
        installer.accept_license(lic.LICENSE_VERSION, "browser session")
        expected = hashlib.sha256(
            f"artisanhub-install:{installer.load().install_id}:ABCD:EFGH".encode()
        ).hexdigest()
        url, payload = sent[0]
        assert url == "https://record.example/v1/acceptances"
        # Exactly what the agreement and the screen say, and nothing typed or personal.
        assert payload == {
            "install": expected,
            "license_version": lic.LICENSE_VERSION,
            "license_sha256": lic.fingerprint(),
            "accepted_at": payload["accepted_at"],
            "installer_version": payload["installer_version"],
        }
        record = installer.license_view()["accepted"]
        assert record["sent"]["status"] == "pending"
        # The record service comes back: the next look sends it again, after the wait.
        up["ok"] = True
        installer._license_retry = 0.0  # noqa: SLF001
        assert installer.license_view()["accepted"]["sent"] == {
            "status": "recorded",
            "at": installer.license_view()["accepted"]["sent"]["at"],
            "receipt": "r-1",
        }
        count = len(sent)
        installer.license_view()
        assert len(sent) == count, "a recorded acceptance is not sent again"
    finally:
        module.httpx.post = original


@pytest.mark.req("V2-LIC-04")
def test_the_record_service_keeps_exactly_an_acceptance(tmp_path):
    good = {
        "install": "a" * 64,
        "license_version": "2",
        "license_sha256": "b" * 64,
        "accepted_at": "2026-11-11T18:00:00+00:00",
        "installer_version": "0.0.1",
    }
    assert rec.check(good) == good
    assert rec.check({**good, "email": "x@example.com"}) is None
    assert rec.check({**good, "install": "not-a-hash"}) is None

    server = ThreadingHTTPServer(("127.0.0.1", 0), rec.handler(rec.Recorder(tmp_path)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        request = urllib.request.Request(
            base + "/v1/acceptances",
            data=json.dumps(good).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as answer:
            assert answer.status == 201
            receipt = json.load(answer)["receipt"]
        line = json.loads((tmp_path / "acceptances.jsonl").read_text().splitlines()[0])
        assert line == {**good, "receipt": receipt, "received_at": line["received_at"]}
        bad = urllib.request.Request(base + "/v1/acceptances", data=b'{"install": "x"}')
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(bad)
        assert refused.value.code == 400
    finally:
        server.shutdown()

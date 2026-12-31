"""The license agreement's terms (B12 to B19): published on GitHub, a new version asked again, and every
acceptance recorded with a signed receipt against the install fingerprint (V2-LIC). Fakes only; no network."""

import dataclasses
import hashlib
import json

import httpx
import pytest

from manager import license as lic
from manager.main import create_app
from tests.support.api import signed_in
from tests.support.records import FakeRecordService, attach
from tests.support.v1 import make_installer

URL = "https://raw.githubusercontent.com/norjms/openprinthq-legal/main/installer-license.md"


def newer(version: str = "7") -> str:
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
    assert lic.LICENSE_VERSION == "6"
    owner = "James Norman develops and owns the Installer, the OpenPrintHQ hub and OpenPrintHQ Farm"
    assert owner in body
    assert "owning them does not limit what that license lets you do" in body
    assert "A new version binds you only once you accept it" in body
    assert "or 1 US dollar if you paid\nnothing" in body and "50 US dollars" not in body
    assert "fingerprint of this installation" in body
    assert "in a private repository on GitHub" in body
    assert "You can accept only\nwhile the Installer can reach us to record it" in body
    # Version 6 (decision 257): free for your own installation and to help a friend; no paid work, no service.
    flat = " ".join(body.split())
    assert "to help someone set up OpenPrintHQ on hardware they own, if you do it for free" in flat
    assert "Only we may use the Installer for payment or anything else of value" in flat
    assert "or as part of any service for others, paid or free" in flat
    assert "Anyone may still install the OpenPrintHQ hub and OpenPrintHQ Farm by hand" in flat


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
    for answer in ("<html>Not Found</html>", "# OpenPrintHQ Installer License Agreement\nno version line\n"):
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
    assert view["version"] == "7" and view["accepted"] is None and view["updated"] is True
    assert view["source"] == "published"
    refused = client.post("/api/v1/install/preflight", json={})
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "LICENSE_NOT_ACCEPTED"
    assert client.get("/api/v1/install/state").json()["license"] == {"accepted": False, "version": "7"}

    # Accepting the old version is refused; the new one is taken, and both acceptances are kept.
    stale = client.post("/api/v1/install/license/accept", json={"version": lic.LICENSE_VERSION})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "LICENSE_VERSION_CHANGED"
    accepted = client.post("/api/v1/install/license/accept", json={"version": "7"}).json()
    assert accepted["accepted"]["sha256"] == lic.fingerprint(newer())
    kept = json.loads((installer.settings.data_dir / "license.json").read_text())["acceptances"]
    assert [r["version"] for r in kept] == [lic.LICENSE_VERSION, "7"]
    assert client.post("/api/v1/install/preflight", json={}).status_code == 200


@pytest.mark.req("V2-LIC-04")
def test_each_acceptance_goes_to_the_record_service_with_the_installations_fingerprint(tmp_path):
    installer, driver, *_ = make_installer(tmp_path, license_accepted=False)
    driver.host = dataclasses.replace(driver.host, engine_id="ABCD:EFGH")
    service = attach(installer)
    view = installer.accept_license(lic.LICENSE_VERSION, "browser session")
    expected = hashlib.sha256(
        f"artisanhub-install:{installer.load().install_id}:ABCD:EFGH".encode()
    ).hexdigest()
    # Exactly what the agreement and the screen say, and nothing typed or personal.
    assert service.received == [
        {
            "install": expected,
            "license_version": lic.LICENSE_VERSION,
            "license_sha256": lic.fingerprint(),
            "accepted_at": view["accepted"]["accepted_at"],
            "installer_version": view["accepted"]["installer_version"],
        }
    ]
    sent = view["accepted"]["sent"]
    assert sent["status"] == "recorded" and sent["receipt"] and sent["signature"]
    # Accepting the same text again sends nothing more.
    installer.accept_license(lic.LICENSE_VERSION, "browser session")
    assert len(service.received) == 1


@pytest.mark.req("V2-LIC-05")
def test_without_a_signed_receipt_nothing_is_accepted_so_an_offline_install_cannot_go_on(tmp_path):
    installer, *_ = make_installer(tmp_path, license_accepted=False)
    client = signed_in(create_app(installer.settings, installer))

    attach(installer, FakeRecordService(up=False))
    refused = client.post("/api/v1/install/license/accept", json={"version": lic.LICENSE_VERSION})
    assert refused.status_code == 503 and refused.json()["error"]["code"] == "LICENSE_NOT_RECORDED"
    assert not installer.license_accepted()
    assert client.post("/api/v1/install/preflight", json={}).status_code == 403

    # A receipt that does not check (a stand-in answering in the service's place) is no better.
    forged = FakeRecordService()
    forged.bad_signature = True
    attach(installer, forged)
    assert (
        client.post("/api/v1/install/license/accept", json={"version": lic.LICENSE_VERSION}).status_code
        == 503
    )
    # Nor is one signed with any key but ours.
    other = FakeRecordService()
    installer.license_post = other.post
    assert (
        client.post("/api/v1/install/license/accept", json={"version": lic.LICENSE_VERSION}).status_code
        == 503
    )
    # With no record service at all, nothing can be accepted either.
    installer.settings = dataclasses.replace(installer.settings, license_record_url="")
    assert (
        client.post("/api/v1/install/license/accept", json={"version": lic.LICENSE_VERSION}).status_code
        == 503
    )
    assert not (installer.settings.data_dir / "license.json").exists()

    # Reaching the service, it is accepted, and an acceptance edited afterwards stops counting.
    attach(installer)
    assert (
        client.post("/api/v1/install/license/accept", json={"version": lic.LICENSE_VERSION}).status_code
        == 200
    )
    assert client.post("/api/v1/install/preflight", json={}).status_code == 200
    path = installer.settings.data_dir / "license.json"
    saved = json.loads(path.read_text())
    saved["acceptances"][-1]["install"] = "f" * 64
    path.write_text(json.dumps(saved))
    assert not installer.license_accepted()


def test_the_shipped_key_is_the_record_services_and_its_address_comes_from_the_build():
    # The public half of the Worker's signing key; its private half is only in the Worker's secrets.
    import base64

    from manager.config import Settings

    assert len(base64.b64decode(lic.RECORD_PUBLIC_KEY)) == 32
    assert Settings.from_env({}).license_record_url == ""
    assert Settings.from_env({"AHI_LICENSE_RECORD_URL": " https://record.test/v1 "}).license_record_url == (
        "https://record.test/v1"
    )


@pytest.mark.req("V1-LIC-01")
def test_a_text_under_the_title_before_the_rename_is_still_the_agreement():
    """Version 3 and earlier had the earlier title; a copy cached or published under it still counts."""
    earlier = lic.bundled().replace(f"# {lic.LICENSE_TITLE}\n", f"# {lic.EARLIER_TITLES[0]}\n", 1)
    assert earlier != lic.bundled()
    assert lic.valid(earlier) and lic.valid(lic.bundled())
    assert not lic.valid("# Some Other Agreement\nVersion 9, 1 January 2027.\n")


@pytest.mark.req("V2-LIC-06")
def test_an_installation_keeps_its_nightly_backup_while_a_new_version_waits(tmp_path):
    """The agreement holds back what a person asks the installer for, never the installation's own upkeep."""
    from datetime import UTC, datetime

    from tests.test_v1_backup import _install, _set_up_backups

    installer, *_ = _install(tmp_path)
    _set_up_backups(installer)
    installer.terms = lic.Terms(installer.settings.data_dir, URL, fetch=lambda u: newer(), clock=Clock())
    assert installer.license_view()["accepted"] is None and not installer.license_accepted()
    client = signed_in(create_app(installer.settings, installer))
    assert client.post("/api/v1/install/backups", json={"tier": "full"}).status_code == 403
    assert installer.run_schedule_once(datetime(2027, 1, 1, 3, 1, tzinfo=UTC)) is True
    assert installer.backup_view()["last"]["state"] == "done"
    assert not installer.license_accepted()

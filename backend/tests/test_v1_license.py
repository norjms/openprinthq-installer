"""The installer's license agreement, its first step once signed in (beta change request B9, V1-LIC-01 to
V1-LIC-03). Fakes only; the screens are in frontend/tests/license.spec.js and the compiled image in
tests/test_build.py."""

import json

import pytest

from manager import license as lic
from manager.main import create_app
from tests.support.api import signed_in
from tests.support.v1 import make_installer


def _client(tmp_path):
    installer, *_ = make_installer(tmp_path, license_accepted=False)
    return installer, signed_in(create_app(installer.settings, installer))


@pytest.mark.req("V1-LIC-01")
def test_the_agreement_and_the_open_source_parts_are_readable_before_anything_is_accepted(tmp_path):
    installer, client = _client(tmp_path)
    answer = client.get("/api/v1/install/license")
    assert answer.status_code == 200
    body = answer.json()
    assert body["version"] == lic.LICENSE_VERSION
    assert body["title"] == "OpenPrintHQ Installer License Agreement"
    assert body["text"].startswith("# OpenPrintHQ Installer License Agreement")
    assert "GNU Affero General Public License" in body["text"]
    assert body["sha256"] == lic.fingerprint()
    assert body["accepted"] is None and body["updated"] is False
    assert "fingerprint of this installation" in body["notice"]
    names = {c["name"] for c in body["components"]}
    assert {
        "OpenPrintHQ",
        "OpenPrintHQ Farm",
        "Authelia",
        "LLDAP",
        "Spoolman",
        "Caddy",
        "rclone",
        "restic",
        "PostgreSQL",
    } <= names
    assert all(c["license"] and c["url"].startswith("https://") for c in body["components"])
    # The state can be read too, and says the agreement is not accepted yet.
    state = client.get("/api/v1/install/state").json()
    assert state["license"] == {"accepted": False, "version": lic.LICENSE_VERSION}


# The line of the software list each pinned image is under, by the last part of the image's name.
LISTED = {
    "openprinthq": "OpenPrintHQ",
    "openprinthq-postgres": "PostgreSQL",
    "openprinthq-auth-portal": "Authelia",
    "valkey": "Valkey",
    "openprinthq-lldap": "LLDAP",
    "openprinthq-caddy": "Caddy",
    "openprinthq-restic": "restic",
    "rclone": "rclone",
    "openprinthq-spoolman": "Spoolman",
    "openprinthq-farm-control-plane": "OpenPrintHQ Farm",
    "openprinthq-farm-web": "OpenPrintHQ Farm",
    "openprinthq-farm-router": "OpenPrintHQ Farm",
    "openprinthq-engine": "OpenPrintHQ engine",
    "openprinthq-farm-slicer": "Orca Slicer API",
    "gyroidhub": "gyroidhub (GyroidVault)",
    "openprinthq-link-server": "OpenPrintHQ Link",
    "openprinthq-link": "OpenPrintHQ Link",
    "openprinthq-laser": "OpenPrintHQ Laser",
    "openprinthq-openscad": "OpenSCAD",
    "openprinthq-orcaslicer": "OrcaSlicer",
    "openprinthq-bambustudio": "Bambu Studio",
    "openprinthq-prusaslicer": "PrusaSlicer",
    "openprinthq-crealityprint": "Creality Print",
    "openprinthq-bambusuite": "Bambu Suite",
    "openprinthq-xtoolstudio": "xTool Studio",
    "openprinthq-eufymakestudio": "eufyMake Studio",
    "openprinthq-mariadb": "MariaDB",
    "wordpress": "WordPress",
    "cloudflared": "cloudflared",
    "go2rtc": "go2rtc",
    "busybox": "BusyBox",
}


@pytest.mark.req("V1-LIC-01")
def test_the_software_list_names_every_image_the_build_pins():
    from manager import components as comp
    from manager import preflight

    pinned = {v for k, v in vars(comp).items() if k.endswith("_IMAGE") and isinstance(v, str)}
    pinned.add(preflight.PROBE_IMAGE)
    names = {c.name for c in lic.COMPONENTS}
    for image in sorted(pinned):
        name = image.split("@", 1)[0].rsplit("/", 1)[-1].split(":", 1)[0]
        assert name in LISTED, f"{name}: add it to manager.license.COMPONENTS and here"
        assert LISTED[name] in names, name
    assert len(names) == len(lic.COMPONENTS)


@pytest.mark.req("V1-LIC-02")
@pytest.mark.parametrize(
    "path, body",
    [
        ("preflight", {}),
        ("access", {"away_from_home": False, "hub_hostname": "hub.example.test", "shop_name": "Shop"}),
        ("apply", {}),
        ("backups", {}),
        ("restore/check", {"folder": "/srv/b", "name": "x", "passphrase": "p"}),
    ],
)
def test_nothing_changes_until_the_agreement_is_accepted(tmp_path, path, body):
    installer, client = _client(tmp_path)
    refused = client.post(f"/api/v1/install/{path}", json=body)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "LICENSE_NOT_ACCEPTED"
    assert not (installer.settings.data_dir / "interview.json").exists()


@pytest.mark.req("V1-LIC-02")
def test_accepting_records_which_text_when_and_how_and_then_the_installer_works(tmp_path):
    installer, client = _client(tmp_path)
    wrong = client.post("/api/v1/install/license/accept", json={"version": "0"})
    assert wrong.status_code == 409 and wrong.json()["error"]["code"] == "LICENSE_VERSION_CHANGED"
    assert not installer.license_accepted()

    accepted = client.post("/api/v1/install/license/accept", json={"version": lic.LICENSE_VERSION})
    assert accepted.status_code == 200
    record = accepted.json()["accepted"]
    assert record["version"] == lic.LICENSE_VERSION
    assert record["sha256"] == lic.fingerprint()
    assert record["by"] == "api token"
    assert record["accepted_at"].endswith("+00:00")
    assert len(record["install"]) == 64 and record["installer_version"]
    on_disk = json.loads((installer.settings.data_dir / "license.json").read_text())
    assert on_disk == {"acceptances": [record]}

    assert client.post("/api/v1/install/preflight", json={}).status_code == 200
    assert client.get("/api/v1/install/state").json()["license"]["accepted"] is True


@pytest.mark.req("V1-LIC-03")
def test_it_is_asked_once_per_text_and_a_record_without_a_receipt_does_not_count(tmp_path):
    installer, client = _client(tmp_path)
    first = client.post("/api/v1/install/license/accept", json={"version": lic.LICENSE_VERSION}).json()
    again = client.post("/api/v1/install/license/accept", json={"version": lic.LICENSE_VERSION}).json()
    assert again["accepted"] == first["accepted"]  # the first record stands
    assert len(json.loads((installer.settings.data_dir / "license.json").read_text())["acceptances"]) == 1

    # A record from before B19, with no signed receipt, does not count: the text is asked again.
    old = {k: first["accepted"][k] for k in ("version", "sha256", "accepted_at", "by")}
    (installer.settings.data_dir / "license.json").write_text(json.dumps(old))
    assert not installer.license_accepted()
    assert client.post("/api/v1/install/preflight", json={}).status_code == 403


@pytest.mark.req("V2-LIC-04")
def test_only_a_source_build_may_trust_another_record_key(monkeypatch):
    import manager

    assert lic.trusted_record_key("") == lic.RECORD_PUBLIC_KEY
    monkeypatch.setattr(manager, "build_kind", lambda: "source")
    assert lic.trusted_record_key("dGVzdA==") == "dGVzdA=="
    # The published (compiled) build trusts only the key it ships with, whatever it is told.
    monkeypatch.setattr(manager, "build_kind", lambda: "compiled")
    assert lic.trusted_record_key("dGVzdA==") == lic.RECORD_PUBLIC_KEY

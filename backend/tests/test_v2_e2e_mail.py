"""v2 end to end with the real Resend (V2-MAIL-02 to V2-MAIL-05).

Runs only with a Resend API key (``AHI_RESEND_KEY``) and a domain already verified in that account
(``AHI_RESEND_DOMAIN``); the domain-adding test also needs the Cloudflare token and zone of
tests/test_v2_e2e_cloudflare.py. Test messages go to Resend's own test inbox, delivered@resend.dev, so no one
receives them. Everything made, at Resend, at Cloudflare and in Docker, is removed afterwards.
"""

import json
import os
import socket
import time

import httpx
import pytest

from manager import cloudflare as cf
from manager import components as comp
from manager import license as lic
from manager import mail, store
from manager.apply.engine import teardown
from manager.config import Settings
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.plan import Farm
from tests.support.records import attach
from tests.support.v1 import with_login

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
KEY = os.environ.get("AHI_RESEND_KEY", "")
DOMAIN = os.environ.get("AHI_RESEND_DOMAIN", "")
CF_TOKEN = os.environ.get("AHI_CF_TOKEN", "")
CF_ZONE = os.environ.get("AHI_CF_ZONE", "")
INBOX = "delivered@resend.dev"
NEED = ComponentChoice(choice="need")

needs_resend = pytest.mark.skipif(not KEY or not DOMAIN, reason="needs AHI_RESEND_KEY and AHI_RESEND_DOMAIN")


def _installer(docker_driver, e2e_install_id, tmp_path) -> Installer:
    data = tmp_path / "data"
    data.mkdir()
    installer = Installer(
        Settings(bind="127.0.0.1", port=18367, data_dir=data, self_container=ME, resume_apply=False),
        driver_factory=lambda: docker_driver,
        name_taken=lambda name: False,
        apply_overrides={"wait_seconds": 420},
    )
    state = installer.load()
    state.install_id = e2e_install_id
    installer.save(state)
    attach(installer)  # a stand-in record service (B19)
    installer.accept_license(lic.LICENSE_VERSION, "test")
    return installer


def _answer(installer, e2e_install_id, mail_choice, store_choice=None, away=False, hub=None):
    with_login(installer)
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.OPENPRINTHQ)
    installer.answer_access(away, hub or f"hub.{e2e_install_id}.example.test", "Test workshop")
    answers = {
        "database": NEED,
        "spoolman": ComponentChoice(choice="need"),
        "proxy": NEED,
        "mail": mail_choice,
    }
    if store_choice is not None:
        answers["store"] = store_choice
    return installer.answer_components(answers)


def _result(installer, step_id):
    return next(s for s in installer.view()["steps"] if s["id"] == step_id)


@needs_resend
@pytest.mark.req("V2-MAIL-02", "V2-MAIL-03")
def test_resend_sends_the_test_from_a_verified_domain_and_its_relay_takes_the_hub_s_sign_in(
    docker_driver, e2e_install_id, tmp_path
):
    installer = _installer(docker_driver, e2e_install_id, tmp_path)
    _answer(installer, e2e_install_id, NEED)
    sender = f"ArtisanHub installer test <installer-test@{DOMAIN}>"
    installer.verify_step("mail.resend", {"api_key": KEY, "sender": sender, "test_to": INBOX})
    step = _result(installer, "mail.resend")
    assert step["result"]["status"] == "passed", step["result"]
    assert KEY not in json.dumps(installer.view())

    # The same SMTP relay the hub and the store use: STARTTLS, user "resend", the key as password. The
    # message carries a code, so the step waits for it; reaching that point proves the relay took it.
    smtp_dir = tmp_path / "smtp"
    smtp_dir.mkdir()
    other = _installer(docker_driver, f"{e2e_install_id}-smtp", smtp_dir)
    _answer(other, e2e_install_id, ComponentChoice(choice="have"))
    values = {
        "host": mail.RESEND_SMTP_HOST,
        "port": str(mail.RESEND_SMTP_PORT),
        "user": mail.RESEND_SMTP_USER,
        "password": KEY,
        "sender": sender,
        "test_to": INBOX,
        "code": "",
    }
    other.verify_step("mail.smtp", values)
    step = _result(other, "mail.smtp")
    assert step["result"]["error"]["code"] == "MAIL_CONFIRM_CODE", step["result"]


@needs_resend
@pytest.mark.skipif(not CF_TOKEN or not CF_ZONE, reason="needs AHI_CF_TOKEN and AHI_CF_ZONE")
@pytest.mark.req("V2-MAIL-02", "V2-MAIL-05")
def test_a_new_sending_domain_gets_its_records_at_cloudflare_and_resend_verifies_it(
    docker_driver, e2e_install_id, tmp_path
):
    installer = _installer(docker_driver, e2e_install_id, tmp_path)
    hub = f"ahi-{e2e_install_id}.{CF_ZONE}"
    domain = f"mail-{e2e_install_id}.{CF_ZONE}"
    api = cf.Cloudflare(CF_TOKEN, lambda: httpx.Client(timeout=30))
    resend = mail.Resend(KEY)
    zone_id, _ = api.zone_for(hub)
    try:
        _answer(installer, e2e_install_id, NEED, away=True, hub=hub)
        installer.verify_step("dns.cloudflare", {"token": CF_TOKEN})
        assert _result(installer, "dns.cloudflare")["result"]["status"] == "passed"
        values = {"api_key": KEY, "sender": f"Shop <orders@{domain}>", "test_to": INBOX}
        installer.verify_step("mail.resend", values)
        step = _result(installer, "mail.resend")
        if step["result"]["error"]["code"] == "MAIL_RESEND_REFUSED" and "limit" in json.dumps(step["result"]):
            pytest.skip("this Resend plan cannot add another domain")
        assert step["result"]["error"]["code"] == "MAIL_DOMAIN_NOT_VERIFIED", step["result"]
        assert "made them at Cloudflare" in json.dumps(step["result"])
        made = {(r["type"], r["name"]) for r in api.records(zone_id, f"resend._domainkey.{domain}")}
        assert made == {("TXT", f"resend._domainkey.{domain}")}
        assert api.records(zone_id, f"_dmarc.{domain}", "TXT")[0]["content"].strip('"') == mail.DMARC
        # Resend checks on its own schedule after the verify request: give it a few minutes.
        deadline = time.monotonic() + 420
        while time.monotonic() < deadline:
            time.sleep(30)
            installer.verify_step("mail.resend", values)
            step = _result(installer, "mail.resend")
            if step["result"]["status"] == "passed":
                break
        assert step["result"]["status"] == "passed", step["result"]
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))
        with httpx.Client(timeout=30) as http:
            listed = http.get(f"{mail.RESEND_API}/domains", headers={"Authorization": f"Bearer {KEY}"}).json()
            for d in listed.get("data", []):
                if d["name"] == domain:
                    http.delete(
                        f"{mail.RESEND_API}/domains/{d['id']}", headers={"Authorization": f"Bearer {KEY}"}
                    )
        del resend
        listed = api._call("GET", f"/zones/{zone_id}/dns_records", params={"per_page": 500}) or []  # noqa: SLF001
        for record in listed:
            if record["name"] == hub or record["name"].endswith(f".{domain}") or record["name"] == domain:
                api.delete(zone_id, record["id"])


@needs_resend
@pytest.mark.req("V2-MAIL-04")
def test_the_store_and_the_hub_send_through_resend(docker_driver, e2e_install_id, tmp_path):
    installer = _installer(docker_driver, e2e_install_id, tmp_path)
    shop = f"shop.{e2e_install_id}.example.test"
    sender = f"E2E prints <installer-test@{DOMAIN}>"
    try:
        _answer(
            installer,
            e2e_install_id,
            NEED,
            ComponentChoice(
                choice="need",
                hostname=shop,
                store_title="E2E prints",
                store_email="owner@example.test",
                store_country="US:IA",
                store_currency="USD",
                store_public=False,
            ),
        )
        installer.verify_step("mail.resend", {"api_key": KEY, "sender": sender, "test_to": INBOX})
        assert _result(installer, "mail.resend")["result"]["status"] == "passed"
        view = installer.start_apply(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
        plan = installer.load().plan
        # The hub and WordPress run with the relay; the key only as a secret in their environment.
        for service in ("hub-hub", "store-store-wordpress"):
            env = docker_driver.inspect(f"ahi-{e2e_install_id}-{service}")
            assert env is not None, service
        # WordPress sends through the mu-plugin, with the same settings its container has.
        secrets = installer.store.load_secrets()
        env = {
            "WORDPRESS_DB_PASSWORD": secrets.get(comp.STORE_DB_PASSWORD),
            **comp._store_mail_env(plan),  # noqa: SLF001
            "AHI_SMTP_PASSWORD": secrets.get(comp.MAIL_RESEND_KEY),
        }
        result = store.wp_cli(plan, docker_driver)(
            "cd /var/www/html && wp eval '"
            'echo wp_mail("delivered@resend.dev", "ArtisanHub store test", "From the store.")'
            ' ? "SENT" : "NOT";'
            "'",
            env,
        )
        assert result.code == 0 and "SENT" in result.output, result.output[-600:]
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))

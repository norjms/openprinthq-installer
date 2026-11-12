"""v2 end to end with the real Cloudflare: the records made, and the proxy's certificate proven by a DNS
record (V2-CF-01 to V2-CF-03).

Runs only with a Cloudflare API token that may edit DNS on a zone (``AHI_CF_TOKEN`` and ``AHI_CF_ZONE``), and
asks Let's Encrypt's staging server, so it never counts against the real one's limits. The hub's name is a
throwaway label in that zone, and its record is removed afterwards with everything else.
"""

import json
import os
import socket

import httpx
import pytest
from cryptography import x509

from manager import cloudflare as cf
from manager import components as comp
from manager import license as lic
from manager.apply.engine import teardown
from manager.config import Settings
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.plan import Farm
from tests.support.records import attach
from tests.support.v1 import with_login
from tests.test_v1_e2e_proxy import _served_certificate

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
TOKEN = os.environ.get("AHI_CF_TOKEN", "")
ZONE = os.environ.get("AHI_CF_ZONE", "")
STAGING = "https://acme-staging-v02.api.letsencrypt.org/directory"


@pytest.mark.skipif(not TOKEN or not ZONE, reason="needs AHI_CF_TOKEN and AHI_CF_ZONE")
@pytest.mark.req("V2-CF-01", "V2-CF-02", "V2-CF-03")
def test_cloudflare_makes_the_hubs_record_and_proves_its_certificate_by_dns(
    docker_driver, e2e_install_id, tmp_path
):
    data = tmp_path / "data"
    data.mkdir()
    installer = Installer(
        Settings(
            bind="127.0.0.1",
            port=18367,
            data_dir=data,
            self_container=ME,
            resume_apply=False,
            acme_server=STAGING,
        ),
        driver_factory=lambda: docker_driver,
        name_taken=lambda name: False,
        apply_overrides={"wait_seconds": 420},
    )
    state = installer.load()
    state.install_id = e2e_install_id
    installer.save(state)
    attach(installer)  # a stand-in record service (B19)
    installer.accept_license(lic.LICENSE_VERSION, "test")
    hub = f"ahi-{e2e_install_id}.{ZONE}"
    api = cf.Cloudflare(TOKEN, lambda: httpx.Client(timeout=30))
    try:
        with_login(installer)
        installer.preflight(None)
        installer.continue_preflight()
        installer.answer_farm(Farm.LEGACY_FARM, "Cloudflare workshop")
        installer.answer_access(True, hub)
        installer.answer_components(
            {
                "database": ComponentChoice(choice="need"),
                "spoolman": ComponentChoice(choice="need"),
                "proxy": ComponentChoice(choice="need"),
            }
        )
        view = installer.verify_step("dns.cloudflare", {"token": TOKEN})
        result = next(s for s in view["steps"] if s["id"] == "dns.cloudflare")["result"]
        assert result["status"] == "passed", result
        view = installer.start_apply(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))

        # The hub's record points at this network's public address, not proxied by Cloudflare.
        zone_id, _ = api.zone_for(hub)
        (record,) = api.records(zone_id, hub, "A")
        assert record["content"] == cf.public_ip() and record["proxied"] is False
        # The proxy serves a certificate from Let's Encrypt's staging server, proven by a DNS record: nothing
        # here reaches this machine on port 80.
        # Asked of the managed proxy itself: the public address leads to this network's router.
        cert = _served_certificate(hub, comp.CADDY_HOST)
        # Staging's issuers say so in their common name; the organisation may read just "Let's Encrypt".
        issuer = cert.issuer.rfc4514_string()
        assert "(STAGING)" in issuer, issuer
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        assert san.get_values_for_type(x509.DNSName) == [hub]
        # The challenge records are gone; only the hub's own record is left.
        assert api.records(zone_id, f"_acme-challenge.{hub}") == []
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))
        zone_id, _ = api.zone_for(hub)
        for record in api.records(zone_id, hub) + api.records(zone_id, f"_acme-challenge.{hub}"):
            api.delete(zone_id, record["id"])

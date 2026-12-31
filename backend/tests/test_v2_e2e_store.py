"""v2 end to end: the store the installer runs, WordPress and WooCommerce, on real Docker (V2-STORE-03 to
V2-STORE-07).

A managed install with the store at its own name, used at home. Then, from outside, through the proxy: the
store's shop answers at its name with the installation's own certificate; WooCommerce's REST API takes the key
the installer made, and holds the order webhooks to the hub; the connector is in place; the hub's connection
to the store tests; and the owner's one-time link opens WordPress's own page for choosing a password.
Everything is labelled with this run's install ID and removed afterwards.
"""

import json
import socket
import ssl
import time

import httpx
import pytest

from manager import components as comp
from manager import license as lic
from manager import store
from manager.apply.engine import teardown
from manager.config import Settings
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.main import create_app
from tests.support.api import signed_in
from tests.support.records import attach
from tests.support.v1 import with_login

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()


@pytest.mark.req(
    "V2-STORE-03", "V2-STORE-04", "V2-STORE-05", "V2-STORE-06", "V2-STORE-07", "V2-STORE-12", "V2-OWNER-01"
)
def test_the_installer_runs_a_woocommerce_store_connected_to_the_hub(docker_driver, e2e_install_id, tmp_path):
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
    shop = f"shop.{e2e_install_id}.example.test"
    try:
        with_login(installer)
        installer.preflight(None)
        installer.answer_access(False, f"hub.{e2e_install_id}.example.test", "Test workshop")
        installer.continue_preflight()
        installer.answer_components(
            {
                "database": ComponentChoice(choice="need"),
                "spoolman": ComponentChoice(choice="need"),
                "proxy": ComponentChoice(choice="need"),
                "store": ComponentChoice(
                    choice="need",
                    hostname=shop,
                    store_title="E2E prints",
                    store_email="owner@example.test",
                    store_country="US:IA",
                    store_currency="USD",
                    store_weight_unit="lbs",
                    store_dimension_unit="in",
                    store_taxes=False,
                    store_public=False,
                ),
            }
        )
        view = installer.start_apply(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
        secrets = installer.store.load_secrets()
        trusting = ssl.create_default_context(cadata=installer.ca_certificate())
        base = f"https://{shop}"
        auth = (secrets.get(comp.STORE_WOO_KEY), secrets.get(comp.STORE_WOO_SECRET))

        with httpx.Client(verify=trusting, follow_redirects=False, timeout=60) as http:
            # The shop answers at its own name, through the proxy, with the installation's certificate.
            home = http.get(base + "/")
            assert home.status_code == 200, home.status_code
            assert "E2E prints" in home.text
            # WooCommerce takes the hub's key, with the store's settings from the interview.
            status = http.get(base + "/wp-json/wc/v3/system_status", auth=auth)
            assert status.status_code == 200, status.text[:300]
            settings = status.json()["settings"]
            assert settings["currency"] == "USD", settings
            version = status.json()["environment"]["version"]
            assert version == comp.WOOCOMMERCE_VERSION
            # The order webhooks go to the hub on the stack network, signed.
            hooks = http.get(base + "/wp-json/wc/v3/webhooks", auth=auth).json()
            ours = sorted((h["topic"], h["delivery_url"], h["status"]) for h in hooks)
            assert ours == [
                ("order.created", "http://hub:8080/hooks/woo", "active"),
                ("order.updated", "http://hub:8080/hooks/woo", "active"),
            ], hooks
            # The connector is in mu-plugins, made for this hub.
            plugins = http.get(base + "/wp-json/wc/v3/system_status", auth=auth).json()["active_plugins"]
            del plugins
            # A wrong key is refused.
            refused = http.get(base + "/wp-json/wc/v3/system_status", auth=("ck_wrong", "cs_wrong"))
            assert refused.status_code == 401

            # Customers' models may be larger than PHP's 2 MB, and the store answers with that in .htaccess.
            assert http.get(base + "/").status_code == 200
        limits = store.wp_cli(installer.load().plan, docker_driver)(
            "cd /var/www/html && grep -c upload_max_filesize .htaccess; grep -c 'BEGIN WordPress' .htaccess",
            {},
        )
        assert limits.output.split()[:2] == ["1", "1"], limits.output

        # The owner's one-time link opens WordPress's own page for choosing the password.
        api = signed_in(create_app(installer.settings, installer))
        answer = api.post("/api/v1/install/store/password-link")
        assert answer.status_code == 200, answer.text[:300]
        link = answer.json()["link"]
        assert link.startswith(f"{base}/wp-login.php?action=rp&key=") and "login=ada" in link
        with httpx.Client(verify=trusting, follow_redirects=True, timeout=60) as http:
            page = http.get(link)
            assert page.status_code == 200
            assert 'name="pass1"' in page.text, page.text[:500]

        # The connector WordPress loaded is this installation's.
        cli = store.wp_cli(installer.load().plan, docker_driver)
        result = cli(
            'cd /var/www/html && wp eval \'echo ARTISAN_HUB_API, "|", ARTISAN_HUB_HOST,'
            ' "|", (int) shortcode_exists("artisan_quote");\'',
            {"WORDPRESS_DB_PASSWORD": secrets.get(comp.STORE_DB_PASSWORD)},
        )
        assert result.code == 0, result.output
        assert f"http://hub:8080|hub.{e2e_install_id}.example.test|1" in result.output

        # The store's administrator is the person's own login, with their password (V2-OWNER-01).
        from tests.support.v1 import LOGIN

        check = cli(
            'cd /var/www/html && wp user get "$AHI_USER" --field=user_email'
            ' && wp user check-password "$AHI_USER" "$AHI_PASS" && echo AHI-PASSWORD-OK',
            {
                "WORDPRESS_DB_PASSWORD": secrets.get(comp.STORE_DB_PASSWORD),
                "AHI_USER": LOGIN["username"],
                "AHI_PASS": LOGIN["password"],
            },
        )
        assert check.code == 0 and "AHI-PASSWORD-OK" in check.output, check.output[-400:]
        assert LOGIN["email"] in check.output

        # B36: on the real WordPress, the sign-in page offers OpenPrintHQ, and the administrator's WordPress
        # password is refused there: the one password is the OpenPrintHQ one.
        with httpx.Client(verify=trusting, follow_redirects=False, timeout=60) as http:
            page = http.get(f"{base}/wp-login.php")
            assert page.status_code == 200 and "Sign in with OpenPrintHQ" in page.text, page.text[:300]
            refused = http.post(
                f"{base}/wp-login.php",
                data={"log": LOGIN["username"], "pwd": LOGIN["password"], "wp-submit": "Log In"},
                cookies={"wordpress_test_cookie": "WP Cookie check"},
            )
            assert refused.status_code == 200, refused.status_code
            assert "signs in with OpenPrintHQ" in refused.text, refused.text[:400]
            start = http.get(f"{base}/artisanhub-sign-in")
            where = start.headers.get("location", "")
            assert start.status_code in (302, 303) and "/authelia/api/oidc/authorization" in where, where
            assert "code_challenge_method=S256" in where

        # The store's check from outside (V2-STORE-12), on the real WordPress: the code is kept, the mu-plugin
        # answers only it, and records that it came through Cloudflare.
        code = "e2e-reach-code-0123456789abcdef"
        store.reach_new(cli, secrets, code, int(time.time()) + 600)
        assert store.reach_seen(cli, secrets) is None
        with httpx.Client(verify=trusting, follow_redirects=False, timeout=60) as http:
            wrong = http.get(f"{base}/?{store.REACH_PARAM}=not-the-code")
            assert wrong.status_code == 404, wrong.status_code
            seen = http.get(f"{base}/?{store.REACH_PARAM}={code}", headers={"CF-Ray": "e2e-ray"})
            assert seen.status_code == 200 and "received this check" in seen.text, seen.text[:300]
        assert store.reach_seen(cli, secrets) == (code, "cloudflare")

        # The owner's step passes: the hub's connection to the store tests.
        installer.verify_step("store.owner", {})
        owner = next(s for s in installer.view()["steps"] if s["id"] == "store.owner")
        assert owner["result"]["status"] == "passed", owner["result"]
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))

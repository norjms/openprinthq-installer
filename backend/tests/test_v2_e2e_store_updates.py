"""v2 end to end: the store's updates on real Docker, with real WordPress and WooCommerce (V2-UPD-01,
V2-UPD-02).

The store is installed, then WooCommerce is put back one patch release so there is a minor update to make.
The manager snapshots the store, updates it, and the owner's rollback puts the older release back from the
snapshot. Everything is labelled with this run's install ID and removed afterwards.
"""

import json
import socket

import pytest

from manager import components as comp
from manager import license as lic
from manager import store
from manager.apply.engine import teardown
from manager.config import Settings
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.plan import Farm
from tests.support.records import attach
from tests.support.v1 import with_login

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()


def _woo_version(cli, env) -> str:
    result = cli("cd /var/www/html && wp plugin get woocommerce --field=version", env)
    assert result.code == 0, result.output[-400:]
    return result.output.strip().splitlines()[-1]


@pytest.mark.req("V2-UPD-01", "V2-UPD-02")
def test_the_store_is_snapshotted_updated_and_rolled_back(docker_driver, e2e_install_id, tmp_path):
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
        installer.continue_preflight()
        installer.answer_farm(Farm.LEGACY_FARM, "Update workshop")
        installer.answer_access(False, f"hub.{e2e_install_id}.example.test")
        need = ComponentChoice(choice="need")
        installer.answer_components(
            {
                "database": need,
                "spoolman": ComponentChoice(choice="need"),
                "proxy": need,
                "store": ComponentChoice(
                    choice="need",
                    hostname=shop,
                    store_title="Update prints",
                    store_email="owner@example.test",
                    store_country="US",
                    store_currency="USD",
                    store_public=False,
                ),
            }
        )
        view = installer.start_apply(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
        plan = installer.load().plan
        secrets = installer.store.load_secrets()
        env = {"WORDPRESS_DB_PASSWORD": secrets.get(comp.STORE_DB_PASSWORD)}
        cli = store.wp_cli(plan, docker_driver, snapshots=True)
        current = _woo_version(cli, env)
        major, minor, patch = (current.split(".") + ["0", "0"])[:3]
        if patch == "0":
            pytest.skip(f"WooCommerce {current} has no earlier patch release in its branch")
        older = f"{major}.{minor}.{int(patch) - 1}"
        result = cli(f"cd /var/www/html && wp plugin install woocommerce --version={older} --force", env)
        assert result.code == 0, result.output[-600:]
        assert _woo_version(cli, env) == older

        journal = installer.store_update()
        last = journal["last"]
        assert last["state"] == "updated", json.dumps(last)
        woo = [u for u in last["applied"] if u["what"] == "woocommerce"]
        assert woo and woo[0]["current"] == older and not woo[0]["major"], last
        assert _woo_version(cli, env) == woo[0]["to"]
        assert journal["snapshot"]["name"] == last["snapshot"]

        journal = installer.store_rollback()
        assert journal["last"]["state"] == "rolled_back_by_owner"
        assert _woo_version(cli, env) == older
        # The shop still answers after the rollback.
        home = cli(
            'cd /var/www/html && wp eval \'echo wp_remote_retrieve_response_code(wp_remote_get(home_url("/"),'
            ' array("sslverify" => false)));\'',
            env,
        )
        assert home.output.strip().endswith("200"), home.output[-400:]
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))

"""The store: WordPress and WooCommerce (V2-STORE). Fakes only: WP-CLI, the hub and the proxy are the unit
tests' fakes; tests/test_v2_e2e_store.py runs the real containers."""

import httpx
import pytest

from manager import components as comp
from manager import store
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from manager.main import create_app
from manager.plan import Mode
from tests.support.api import signed_in
from tests.support.v1 import make_installer, seeded

NEED = ComponentChoice(choice="need")
SHOP = "shop.workshop.example"


def shop(**overrides) -> ComponentChoice:
    values = {
        "choice": "need",
        "hostname": SHOP,
        "store_title": "Workshop prints",
        "store_email": "owner@workshop.example",
        "store_country": "US:IA",
        "store_currency": "USD",
        "store_weight_unit": "lbs",
        "store_dimension_unit": "in",
        "store_taxes": True,
        "store_public": False,
    }
    values.update(overrides)
    return ComponentChoice(**values)


class FakeWpCli:
    """WP-CLI as the store sees it: each script is recorded with its environment, and answers as WP-CLI
    does."""

    def __init__(self, ready_after: int = 0, fail_setup: bool = False) -> None:
        self.runs: list[tuple[str, dict[str, str]]] = []
        self.ready_after = ready_after
        self.fail_setup = fail_setup
        # The store's check from outside (V2-STORE-12): the code it keeps, and the one it last received.
        self.reach_token = ""
        self.reach_seen = ""

    def visit(self, token: str, via: str = "cloudflare") -> None:
        """A request from outside, with ``token`` in its address, as the store's mu-plugin records it."""
        if token == self.reach_token:
            self.reach_seen = f"{token} {via}"

    def __call__(self, plan, driver):
        def run(script: str, env: dict[str, str]) -> store.CliResult:
            self.runs.append((script, dict(env)))
            if script == store.READY_SCRIPT:
                if self.ready_after > 0:
                    self.ready_after -= 1
                    return store.CliResult(1, "Error establishing a database connection")
                return store.CliResult(0, "")
            if script == store.SETUP_SCRIPT:
                if self.fail_setup:
                    return store.CliResult(1, "Warning: something\nError: Could not reach wordpress.org")
                return store.CliResult(0, "AHI-KEYS-OK\nAHI-PLUGINS akismet,woocommerce,\nAHI-SETUP-DONE\n")
            if script == store.REACH_SCRIPT:
                if env["AHI_DO"] == "new":
                    assert "artisanhub-reach" in env["AHI_REACH_PLUGIN"]
                    self.reach_token, self.reach_seen = env["AHI_TOKEN"], ""
                    return store.CliResult(0, "AHI-REACH-NEW\n")
                return store.CliResult(0, f"AHI-REACH-SEEN {self.reach_seen}\n")
            if "AHI_PHP" in env:
                return store.CliResult(
                    0, f"AHI-LINK https://{SHOP}/wp-login.php?action=rp&key=abc123&login=store-admin\n"
                )
            return store.CliResult(1, "unknown script")

        return run

    def setups(self) -> list[dict[str, str]]:
        return [env for script, env in self.runs if script == store.SETUP_SCRIPT]


def _answer(installer, store_choice, proxy=NEED, away=False):
    installer.preflight(None)
    installer.answer_access(away, "hub.workshop.example" if away else "hub.workshop.lan", "Test workshop")
    installer.continue_preflight()
    return installer.answer_components(
        {
            "database": NEED,
            "proxy": proxy,
            "spoolman": ComponentChoice(choice="need"),
            "store": store_choice,
        }
    )


def _installer(tmp_path, cli=None):
    installer, driver, hub, pg = make_installer(tmp_path)
    installer._apply_overrides["wp_cli"] = cli or FakeWpCli()  # noqa: SLF001
    hub.reachable.add(f"https://{SHOP}")
    return installer, driver, hub


# Interview (V2-STORE-01, V2-STORE-02)


@pytest.mark.req("V2-STORE-01")
def test_the_store_is_asked_with_three_answers_and_left_unanswered_there_is_none(tmp_path):
    installer, *_ = _installer(tmp_path)
    installer.preflight(None)
    installer.answer_access(False, "hub.workshop.lan", "Test workshop")
    installer.continue_preflight()
    view = installer.view()
    question = next(q for q in view["components"]["questions"] if q["name"] == "store")
    assert question["choices"] == ["have", "need", "skip"]
    assert "Shopify or Etsy shop, as a preview" in question["skip_consequence"]
    # Answered as v1 did, without the store: no store.
    view = installer.answer_components(
        {"database": NEED, "proxy": NEED, "spoolman": ComponentChoice(choice="need")}
    )
    assert view["components"]["answers"]["store"]["choice"] == "skip"


@pytest.mark.req("V2-STORE-02")
def test_the_store_has_its_own_name_its_settings_and_needs_the_proxy_the_installer_runs(tmp_path):
    installer, *_ = _installer(tmp_path)
    with pytest.raises(InstallerError) as refused:
        _answer(installer, shop(), proxy=ComponentChoice(choice="have"))
    assert refused.value.code == "STORE_NEEDS_MANAGED_PROXY"
    for bad, code in (
        ({"hostname": "hub.workshop.lan"}, "INTERVIEW_ANSWER_INVALID"),
        ({"hostname": "shop"}, "INTERVIEW_ANSWER_INVALID"),
        ({"store_public": True, "hostname": "shop.lan"}, "HOSTNAME_NOT_PUBLIC"),
        ({"store_title": None}, "INTERVIEW_ANSWER_INVALID"),
    ):
        with pytest.raises(InstallerError) as refused:
            installer.answer_components(
                {
                    "database": NEED,
                    "proxy": NEED,
                    "spoolman": ComponentChoice(choice="need"),
                    "store": shop(**bad),
                }
            )
        assert refused.value.code == code, bad
    view = installer.answer_components(
        {
            "database": NEED,
            "proxy": NEED,
            "spoolman": ComponentChoice(choice="need"),
            "store": shop(),
        }
    )
    assert "store.owner" in [s["id"] for s in view["steps"]]
    plan = installer.start_apply(background=False)["plan"]
    assert plan["hostnames"] == {"hub": "hub.workshop.lan", "store": SHOP}
    assert plan["components"]["store"] == {
        "mode": "managed",
        "url": None,
        "options": {
            "title": "Workshop prints",
            "email": "owner@workshop.example",
            "country": "US:IA",
            "currency": "USD",
            "weight_unit": "lbs",
            "dimension_unit": "in",
            "taxes": "true",
            "public": "false",
            "tunnel": "false",
        },
        "secret_refs": {},
    }


# Apply (V2-STORE-03 to V2-STORE-06)


@pytest.mark.req("V2-STORE-03", "V2-STORE-04", "V2-STORE-05", "V2-STORE-10")
def test_the_installer_runs_and_sets_up_the_store_and_gives_the_hub_its_connection(tmp_path):
    cli = FakeWpCli(ready_after=2)
    installer, driver, hub = _installer(tmp_path, cli)
    _answer(installer, shop())
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"].get("error")
    assert "store" in [p["id"] for p in view["apply"]["phases"]]

    # MariaDB and WordPress, on the stack network, nothing published.
    plan = installer.load().plan
    containers = {c.spec.name: c.spec for c in driver.containers.values()}
    db = next(s for n, s in containers.items() if n.endswith("store-store-db"))
    wp = next(s for n, s in containers.items() if n.endswith("store-store-wordpress"))
    assert db.image == comp.STORE_DB_IMAGE and wp.image == comp.WORDPRESS_IMAGE
    assert db.ports == () and wp.ports == ()
    secrets = installer.store.load_secrets()
    assert db.env_dict()["MARIADB_PASSWORD"] == wp.env_dict()["WORDPRESS_DB_PASSWORD"]
    assert wp.env_dict()["WORDPRESS_DB_PASSWORD"] == secrets.get(comp.STORE_DB_PASSWORD)
    assert secrets.get(comp.STORE_WOO_KEY).startswith("ck_")
    assert secrets.get(comp.STORE_WOO_SECRET).startswith("cs_")

    # WP-CLI set it up with the interview's settings and this installation's connector.
    (env,) = cli.setups()
    assert env["AHI_URL"] == f"https://{SHOP}"
    assert (env["AHI_COUNTRY"], env["AHI_CURRENCY"], env["AHI_WEIGHT_UNIT"], env["AHI_DIMENSION_UNIT"]) == (
        "US:IA",
        "USD",
        "lbs",
        "in",
    )
    assert env["AHI_TAXES"] == "yes"
    assert env["AHI_WOO_VERSION"] == comp.WOOCOMMERCE_VERSION
    assert env["AHI_CK"] == secrets.get(comp.STORE_WOO_KEY)
    assert env["AHI_HOOK_URL"] == "http://hub:8080/hooks/woo"
    assert "define('ARTISAN_HUB_API', 'http://hub:8080');" in env["AHI_CONNECTOR"]
    assert "define('ARTISAN_HUB_HOST', 'hub.workshop.lan');" in env["AHI_CONNECTOR"]
    # The quote form, from the hub's own repository; its name sorts after the connector's, which it builds on.
    assert "add_shortcode('artisan_quote'" in env["AHI_QUOTES_PLUGIN"]
    assert f"wp-content/mu-plugins/{store.QUOTES_FILE}" in store.SETUP_SCRIPT
    assert store.QUOTES_FILE > store.CONNECTOR_FILE
    assert "php_value upload_max_filesize 52M" in env["AHI_UPLOADS"]
    assert "BEGIN CERTIFICATE" in env["AHI_CA"]  # a hub used at home: WordPress trusts its authority
    assert env["AHI_HUB_KEY"] == secrets.get(comp.STORE_HUB_KEY)
    # The setup never deactivates or removes a plugin the owner added (V2-STORE-10).
    assert "deactivate" not in store.SETUP_SCRIPT and "plugin delete" not in store.SETUP_SCRIPT

    # The hub has the store, at its name on the stack network, with keys it never showed anyone.
    assert hub.connections["woo"] == {"url": f"https://{SHOP}", "verify_tls": False}
    assert hub.connection_secrets["woo"] == {
        "key": secrets.get(comp.STORE_WOO_KEY),
        "secret": secrets.get(comp.STORE_WOO_SECRET),
        "webhook_secret": secrets.get(comp.STORE_WEBHOOK_SECRET),
    }
    assert hub.keys_made == [("WooCommerce store", ["read"])]
    assert plan.hostnames["store"] == SHOP

    # Applying again, as a resumed or repeated apply does, makes no second key and gives the same setup.
    from manager.apply.runner import run_apply

    assert run_apply(plan, installer.apply_env(), None)["state"] == "done"
    assert hub.keys_made == [("WooCommerce store", ["read"])]
    # The person's password went into the first setup only: the install deleted it once done (V2-OWNER-01).
    assert env["AHI_ADMIN_USER"] == "ada" and env["AHI_ADMIN_EMAIL"] == "ada@workshop.example"
    assert env["AHI_OWNER_PASSWORD"] == "a-long-test-password"
    assert cli.setups()[-1] == {**env, "AHI_OWNER_PASSWORD": ""}


@pytest.mark.req("V2-STORE-07")
def test_the_store_administrator_signs_in_with_their_openprinthq_login(tmp_path):
    # B36: one identity. WordPress gets the sign-in plugin, the account that uses it, and Authelia a client
    # for it.
    import yaml

    from manager import authelia

    cli = FakeWpCli()
    installer, driver, hub = _installer(tmp_path, cli)
    _answer(installer, shop())
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    plan = installer.load().plan
    secrets = installer.store.load_secrets()
    env = cli.setups()[0]
    assert "Plugin Name: OpenPrintHQ sign-in" in env["AHI_SSO_PLUGIN"]
    assert f"wp-content/mu-plugins/{store.SSO_FILE}" in store.SETUP_SCRIPT
    assert 'wp option update artisanhub_sso_admin "$AHI_ADMIN_USER"' in store.SETUP_SCRIPT
    wp = next(c.spec for c in driver.containers.values() if c.spec.name.endswith("store-store-wordpress"))
    wp_env = wp.env_dict()
    assert wp_env["AHI_SSO_ISSUER"] == f"https://{plan.hostnames['hub']}/authelia"
    assert wp_env["AHI_SSO_CLIENT_ID"] == comp.STORE_OIDC_CLIENT_ID
    assert wp_env["AHI_SSO_CLIENT_SECRET"] == secrets.get(comp.STORE_CLIENT_SECRET)
    clients = yaml.safe_load(authelia.configuration(plan, secrets))["identity_providers"]["oidc"]["clients"]
    ours = next(c for c in clients if c["client_id"] == comp.STORE_OIDC_CLIENT_ID)
    assert ours["redirect_uris"] == [f"https://{SHOP}/artisanhub-sign-in/callback"]
    assert ours["require_pkce"] is True and ours["public"] is False
    # Authelia keeps only a digest of the secret.
    assert secrets.get(comp.STORE_CLIENT_SECRET) not in authelia.configuration(plan, secrets)
    # The plugin refuses the administrator's WordPress password and offers the button.
    assert "This account signs in with OpenPrintHQ" in store.SSO_PLUGIN
    assert "Sign in with OpenPrintHQ" in store.SSO_PLUGIN


@pytest.mark.req("V2-STORE-06", "V2-STORE-11")
def test_the_proxy_serves_the_store_at_its_name_with_a_certificate_for_how_it_is_reached(tmp_path):
    from manager import tls

    installer, driver, *_ = _installer(tmp_path)
    _answer(installer, shop())
    installer.start_apply(background=False)
    text = seeded(driver, "proxy-config")["Caddyfile"]
    store_site = text.split(f"https://{SHOP} {{\n")[1]
    assert store_site.startswith(
        "\ttls /etc/caddy/lan.crt /etc/caddy/lan.key\n\treverse_proxy store-wordpress:80\n"
    )
    # At home only: the installation's own certificate, which covers the store's name too.
    secrets = installer.store.load_secrets()
    assert SHOP in tls.describe(secrets.get(tls.HUB_CERT)).names
    plan = installer.load().plan
    assert not comp.needs_acme(plan)

    # Reached from the internet while the hub stays at home: Let's Encrypt for the store only, after its DNS.
    installer, driver, hub = _installer(tmp_path / "public")
    installer._apply_overrides["name_resolves"] = lambda name: name == SHOP  # noqa: SLF001
    _answer(installer, shop(store_public=True))
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    # The hub reaches the public store through the proxy on the stack network, where the proxy answers with
    # the installation's own certificate: it does not check it, or the connection could never pass (B22).
    assert hub.connections["woo"] == {"url": f"https://{SHOP}", "verify_tls": False}
    plan = installer.load().plan
    assert comp.needs_acme(plan) and comp.acme_names(plan) == [SHOP]
    text = seeded(driver, "proxy-config")["Caddyfile"]
    assert f"https://{SHOP} {{\n\treverse_proxy store-wordpress:80\n}}" in text
    assert "https://hub.workshop.lan {\n\ttls /etc/caddy/lan.crt" in text and "auto_https" not in text


@pytest.mark.req("V2-STORE-04")
def test_a_failed_setup_says_what_wp_cli_said_last_and_carries_on_when_run_again(tmp_path):
    cli = FakeWpCli(fail_setup=True)
    installer, *_ = _installer(tmp_path, cli)
    _answer(installer, shop())
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "failed"
    failed = next(p for p in view["apply"]["phases"] if p["status"] == "failed")
    assert failed["id"] == "store" and failed["error"]["code"] == "STORE_SETUP_FAILED"
    assert failed["error"]["detail"] == "Warning: something / Error: Could not reach wordpress.org"
    cli.fail_setup = False
    assert installer.start_apply(background=False)["apply"]["state"] == "done"


# The owner (V2-STORE-07)


@pytest.mark.req("V2-STORE-07")
def test_the_owner_gets_a_one_time_link_to_choose_the_store_administrators_password(tmp_path):
    installer, *_ = _installer(tmp_path)
    client = signed_in(create_app(installer.settings, installer))
    _answer(installer, shop())
    early = client.post("/api/v1/install/store/password-link")
    assert early.status_code == 400 and early.json()["error"]["code"] == "STORE_LINK_NOT_YET"
    installer.start_apply(background=False)
    answer = client.post("/api/v1/install/store/password-link").json()
    assert answer["link"].startswith(f"https://{SHOP}/wp-login.php?action=rp&key=")
    # The store's administrator is the person's own login (V2-OWNER-01).
    assert answer["user"] == "ada"
    assert "abc123" not in client.get("/api/v1/install/state").text
    step = next(s for s in installer.view()["steps"] if s["id"] == "store.owner")
    # B36: the administrator signs in with OpenPrintHQ, so the step offers no WordPress password.
    assert not step.get("action")
    assert "Sign in with OpenPrintHQ" in step["explain"] and "same password as the hub" in step["explain"]
    assert step["act"]["link"] == f"https://{SHOP}/wp-admin/"
    assert installer.verify_step("store.owner", {})["steps"]  # verified against the hub's connection
    result = next(s for s in installer.view()["steps"] if s["id"] == "store.owner")["result"]
    assert result["status"] == "passed", result


# An existing WooCommerce (V2-STORE-08)


class FakeWoo:
    def __init__(self) -> None:
        self.webhooks: list[tuple[str, str]] = []

    def __call__(self, url, key, secret):
        assert (url, key, secret) == ("https://shop.example.com", "ck_given", "cs_given")
        return self

    def ensure_webhooks(self, delivery_url: str, secret: str) -> None:
        self.webhooks.append((delivery_url, secret))


def _woo_transport(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/wp-json/wc/v3/system_status":
        if request.headers.get("authorization") != "Basic Y2tfZ2l2ZW46Y3NfZ2l2ZW4=":
            return httpx.Response(401, json={"code": "woocommerce_rest_cannot_view"})
        return httpx.Response(200, json={"environment": {"version": "11.2.2"}})
    return httpx.Response(404)


@pytest.mark.req("V2-STORE-08", "V2-STORE-11")
def test_an_existing_woocommerce_is_connected_by_its_key_and_given_the_hubs_webhook(tmp_path):
    installer, _, hub = _installer(tmp_path)
    woo = FakeWoo()
    installer._apply_overrides["woo_client"] = woo  # noqa: SLF001
    plain = installer._step_context  # noqa: SLF001

    def ctx(inst):
        base = plain(inst)
        base.http = lambda: httpx.Client(transport=httpx.MockTransport(_woo_transport))
        return base

    installer._step_context = ctx  # noqa: SLF001
    view = _answer(installer, ComponentChoice(choice="have"))
    assert "store.connect" in [s["id"] for s in view["steps"]]
    connect = next(s for s in view["steps"] if s["id"] == "store.connect")
    assert connect["act"]["download"] == "store-connector"

    bad = installer.verify_step(
        "store.connect", {"url": "https://shop.example.com", "key": "ck_given", "secret": "cs_wrong"}
    )
    assert next(s for s in bad["steps"] if s["id"] == "store.connect")["result"]["error"]["code"] == (
        "STORE_KEY_REFUSED"
    )
    good = installer.verify_step(
        "store.connect", {"url": "https://shop.example.com/", "key": "ck_given", "secret": "cs_given"}
    )
    result = next(s for s in good["steps"] if s["id"] == "store.connect")["result"]
    assert result["status"] == "passed" and "WooCommerce 11.2.2" in result["detail"]

    hub.reachable.add("https://shop.example.com")
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"].get("error")
    secrets = installer.store.load_secrets()
    assert woo.webhooks == [("https://hub.workshop.lan/hooks/woo", secrets.get(comp.STORE_WEBHOOK_SECRET))]
    assert hub.connections["woo"] == {"url": "https://shop.example.com", "verify_tls": True}
    assert hub.connection_secrets["woo"]["key"] == "ck_given"
    assert installer.load().plan.components["store"].mode is Mode.CONNECT

    # The connector for that store calls the hub at its own name.
    client = signed_in(create_app(installer.settings, installer))
    php = client.get("/api/v1/install/store-connector")
    assert php.status_code == 200
    assert php.headers["content-disposition"] == 'attachment; filename="artisanhub-connector.php"'
    assert "define('ARTISAN_HUB_API', 'https://hub.workshop.lan');" in php.text
    assert php.text.startswith("<?php")


# Backups (V2-STORE-09)


@pytest.mark.req("V2-STORE-09")
def test_a_backup_holds_the_store_and_a_restore_onto_a_new_name_brings_it_back_first(tmp_path):
    from tests.support.backup import put_files
    from tests.support.v1 import FakeHub, all_images_present

    passphrase, folder = "correct horse battery staple", "/srv/artisanhub-backups"
    installer, driver, hub, pg = make_installer(tmp_path / "one")
    installer._apply_overrides["wp_cli"] = FakeWpCli()  # noqa: SLF001
    hub.reachable.add(f"https://{SHOP}")
    _answer(installer, shop())
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    plan = installer.load().plan
    prefix = f"ahi-{plan.install_id}"
    pg.store_tables = {"wp_posts": ["Benchy", "Planter"]}
    put_files(driver, f"{prefix}-store-html", {"wp-content/uploads/benchy.jpg": b"jpeg"}, uid=33)
    installer.verify_step(
        "backup.setup", {"folder": folder, "passphrase": passphrase, "passphrase_again": passphrase}
    )
    installer.start_backup("databases", False, background=False)
    assert installer.backup_view()["last"]["state"] == "done"
    installer.start_backup("full", False, background=False)
    last = installer.backup_view()["last"]
    assert last["state"] == "done", last

    target_driver = all_images_present()
    target_driver.host_files[folder] = dict(driver.host_files[folder])
    target, d2, hub2, pg2 = make_installer(
        tmp_path / "two",
        driver=target_driver,
        hub=FakeHub(complete=True, farm="openprinthq", key=hub.key),
    )
    cli = FakeWpCli()
    target._apply_overrides["wp_cli"] = cli  # noqa: SLF001
    hub2.reachable.add("https://shop.newshop.example")
    check = target.restore_check(folder, last["name"], passphrase)
    assert check["hostnames"] == {"hub": "hub.workshop.lan", "store": SHOP}
    view = target.restore(
        folder,
        last["name"],
        passphrase,
        {"hub": "hub.newshop.lan", "store": "shop.newshop.example"},
        background=False,
    )
    assert view["apply"]["state"] == "done", view["apply"]
    # The store's database is back, loaded before WordPress first started, and its files with their owner.
    assert pg2.store_tables == {"wp_posts": ["Benchy", "Planter"]}
    starts = [n for op, n in d2.calls if op == "start"]
    loads = [i for i, n in enumerate(starts) if n.endswith("-restore-db")]
    assert loads and max(loads) < starts.index(f"{prefix}-store-store-wordpress")
    upload = d2.volume_files[f"{prefix}-store-html"]["wp-content/uploads/benchy.jpg"]
    assert (upload.data, upload.uid) == (b"jpeg", 33)
    # WordPress is set up again at the store's new name, and the hub reaches it there.
    assert cli.setups()[-1]["AHI_URL"] == "https://shop.newshop.example"
    assert hub2.connections["woo"]["url"] == "https://shop.newshop.example"

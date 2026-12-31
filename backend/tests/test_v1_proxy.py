"""The hub's front door: away from home or not (V1-PROXY-01), an existing proxy (V1-PROXY-02), the managed
Caddy (V1-PROXY-03), its certificates (V1-PROXY-04, V1-PROXY-05), uploads (V1-PROXY-06) and the check from
outside (V1-PROXY-07). Unit level, against fakes; the e2e suite runs the real proxies."""

import json
from datetime import timedelta

import httpx
import pytest
from cryptography import x509

from manager import caddy, proxyconf, tls
from manager import components as comp
from manager.errors import InstallerError
from manager.interview import ComponentChoice, Stage
from manager.main import create_app
from manager.plan import Farm, Mode
from tests.support.api import signed_in
from tests.support.samples import check_golden
from tests.support.v1 import make_installer, seeded

NEED = ComponentChoice(choice="need")


def _answer(installer, away=False, host="hub.example.lan", proxy=NEED, spoolman="need"):
    installer.preflight(None)
    installer.answer_access(away, host, "Test workshop")
    installer.continue_preflight()
    installer.answer_components(
        {"database": NEED, "proxy": proxy, "spoolman": ComponentChoice(choice=spoolman)}
    )


def _steps(view):
    return [s["id"] for s in view["steps"]]


def _step(view, step_id):
    return next(s for s in view["steps"] if s["id"] == step_id)


# V1-PROXY-01


@pytest.mark.req("V1-PROXY-01")
def test_a_hub_used_only_at_home_has_no_public_steps_and_uses_its_own_authority(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _answer(installer, away=False)
    view = installer.view()
    assert "reach.outside" not in _steps(view)
    plan = installer.start_apply(background=False)["plan"]
    assert plan["features"] == {"away_from_home": False}
    assert plan["components"]["proxy"]["options"] == {"tls": "lan"}


@pytest.mark.req("V1-PROXY-01")
def test_a_hub_used_away_from_home_needs_a_public_name_and_checks_it_from_outside(tmp_path):
    installer, *_ = make_installer(tmp_path)
    installer.preflight(None)
    for local in ("hub.lan", "hub.local", "artisan.home.arpa", "hub.internal"):
        with pytest.raises(InstallerError) as excinfo:
            installer.answer_access(True, local, "Test workshop")
        assert excinfo.value.code == "HOSTNAME_NOT_PUBLIC"
    installer.answer_access(True, "hub.example.org", "Test workshop")
    installer.continue_preflight()
    view = installer.answer_components(
        {"database": NEED, "proxy": NEED, "spoolman": ComponentChoice(choice="need")}
    )
    # Cloudflare is offered for the public name (V2-CF-01), and being optional it is not pending.
    assert _steps(view) == ["owner.account", "auth.signin", "dns.cloudflare", "reach.outside", "backup.setup"]
    # The login and backups are asked before the install (V2-OWNER-01, V2-OWNER-03); Cloudflare is not.
    assert view["pending"] == {
        "blocking": ["owner.account", "backup.setup"],
        "later": ["auth.signin", "reach.outside"],
    }


@pytest.mark.req("V1-PROXY-01", "V1-PROXY-04")
def test_the_public_certificate_comes_by_acme_from_the_server_the_manager_is_set_to(tmp_path):
    installer, *_ = make_installer(tmp_path)
    object.__setattr__(installer.settings, "acme_server", "https://acme.test:14000/dir")
    object.__setattr__(installer.settings, "acme_server_tls_verify", False)
    _answer(installer, away=True, host="hub.example.org")
    plan = installer.start_apply(background=False)["plan"]
    assert plan["components"]["proxy"]["options"] == {
        "tls": "acme",
        "acme_server": "https://acme.test:14000/dir",
        "acme_server_tls_verify": "false",
    }


# V1-PROXY-02


def _adopt_plan(public: bool, **options):
    from manager.plan import Component, Plan

    return Plan(
        install_id="golden-proxy",
        farm=Farm.OPENPRINTHQ,
        hostnames={"hub": "hub.example.org" if public else "hub.example.lan"},
        components={
            "hub": Component(mode=Mode.MANAGED),
            "proxy": Component(
                mode=Mode.CONNECT,
                url="https://hub.example.org" if public else "https://hub.example.lan",
                options={"hub_port": "8080", **options},
            ),
        },
        features={"away_from_home": public},
    )


@pytest.mark.req("V1-PROXY-02", "V1-PROXY-06")
@pytest.mark.parametrize("public", [True, False], ids=["public", "lan"])
@pytest.mark.parametrize("kind", sorted(proxyconf.KINDS))
def test_configuration_for_an_existing_proxy_matches_the_golden_files(kind, public):
    plan = _adopt_plan(public)
    check_golden(f"proxy/{kind}-{'public' if public else 'lan'}.txt", proxyconf.render(kind, plan))


@pytest.mark.req("V1-PROXY-02", "V1-AUTH-04")
@pytest.mark.parametrize("kind", sorted(proxyconf.KINDS))
def test_an_existing_proxy_also_serves_authelia(kind):
    from manager.plan import Component

    plan = _adopt_plan(False, auth_port="9091")
    plan = plan.model_copy(update={"components": {**plan.components, "auth": Component(mode=Mode.MANAGED)}})
    text = proxyconf.render(kind, plan)
    check_golden(f"proxy/{kind}-lan-auth.txt", text)
    # A path of the hub's name, not a name of its own (decision 133).
    assert "/authelia" in text and "9091" in text and "auth.example.lan" not in text


@pytest.mark.req("V1-PROXY-06")
def test_no_generated_configuration_limits_upload_size():
    plan = _adopt_plan(False)
    assert "client_max_body_size 0;" in proxyconf.nginx(plan)
    assert "client_max_body_size 0;" in proxyconf.npm(plan)
    for kind in ("caddy", "traefik"):
        text = proxyconf.render(kind, plan)
        assert "max_size" not in text and "maxRequestBodyBytes" not in text and "middlewares" not in text


@pytest.mark.req("V1-PROXY-02")
def test_an_existing_proxy_reaches_the_hub_on_its_published_port_or_the_upstream_given(tmp_path):
    installer, driver, *_ = make_installer(tmp_path)
    _answer(installer, proxy=ComponentChoice(choice="have", hub_port=18080))
    view = installer.start_apply(background=False)
    assert _steps(view) == ["owner.account", "proxy.adopt", "auth.signin", "backup.setup"]
    assert view["stage"] == "summary" and view["pending"]["later"] == [
        "proxy.adopt",
        "auth.signin",
        "backup.setup",
    ]
    hub = next(c.spec for c in driver.containers.values() if c.spec.aliases[0] == "hub")
    assert hub.ports == ((18080, 8080),)
    assert not any("-proxy-" in name for name in driver.containers)
    assert proxyconf.upstream(installer.load().plan) == "http://127.0.0.1:18080"
    client = signed_in(create_app(installer.settings, installer))
    text = client.get("/api/v1/install/proxy-config/caddy").text
    assert "reverse_proxy http://127.0.0.1:18080" in text and "tls internal" in text
    assert client.get("/api/v1/install/proxy-config/apache").json()["error"]["code"] == "PROXY_CONFIG_UNKNOWN"
    downloads = view["steps"][1]["downloads"]
    assert {d["path"] for d in downloads} == {f"proxy-config/{k}" for k in proxyconf.KINDS}


def _https(handler):
    return lambda verify: httpx.Client(transport=httpx.MockTransport(handler), verify=verify)


def _adopted(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _answer(installer, proxy=ComponentChoice(choice="have"))
    installer.start_apply(background=False)
    return installer, hub


@pytest.mark.req("V1-PROXY-02", "V2-MANAGE-04")
@pytest.mark.parametrize("manage", [True, False])
def test_the_adopted_proxy_is_verified_by_a_one_time_token_reaching_this_hub(tmp_path, monkeypatch, manage):
    installer, hub = _adopted(tmp_path)

    def through_proxy(request):
        if request.url.path == "/authelia/api/health":
            assert request.url.host == "hub.example.lan"
            return httpx.Response(200)
        if request.url.path == "/manage/health":
            there = {"service": "artisanhub-manager"}
            return httpx.Response(200, json=there) if manage else httpx.Response(404)
        assert request.url.host == "hub.example.lan"
        hub.hit(request.url.path.rsplit("/", 1)[-1], via_proxy=True)
        return httpx.Response(200, json={"ok": True})

    _patch_https(installer, monkeypatch, _https(through_proxy))
    view = installer.verify_step("proxy.adopt", {})
    result = view["steps"][1]["result"]
    assert result["status"] == "passed", result
    assert view["pending"]["later"] == ["auth.signin", "backup.setup"]
    # A setup from before /manage was part of it passes, and says what is missing (V2-MANAGE-04).
    assert (result.get("warning") or {}).get("code") == (None if manage else "PROXY_MANAGE_MISSING")


@pytest.mark.req("V1-PROXY-02")
@pytest.mark.parametrize(
    "behaviour, code",
    [
        ("other-site", "PROXY_WRONG_TARGET"),
        ("direct", "PROXY_NOT_FORWARDING"),
        ("refused", "PROXY_NOT_REACHED"),
    ],
)
def test_the_adopted_proxy_check_says_what_is_wrong(tmp_path, monkeypatch, behaviour, code):
    installer, hub = _adopted(tmp_path)

    def handler(request):
        token = request.url.path.rsplit("/", 1)[-1]
        if behaviour == "refused":
            raise httpx.ConnectError("Connection refused")
        if behaviour == "direct":
            hub.hit(token, via_proxy=False)
        return httpx.Response(200, text="some other site")

    _patch_https(installer, monkeypatch, _https(handler))
    view = installer.verify_step("proxy.adopt", {})
    assert view["steps"][1]["result"]["error"]["code"] == code


@pytest.mark.req("V1-PROXY-02")
def test_an_untrusted_certificate_passes_with_a_warning(tmp_path, monkeypatch):
    installer, hub = _adopted(tmp_path)

    def handler(request):
        hub.hit(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, json={"service": "artisanhub-manager"})

    def https(verify):
        if verify:

            def refuse(request):
                raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate")

            return httpx.Client(transport=httpx.MockTransport(refuse))
        return httpx.Client(transport=httpx.MockTransport(handler))

    _patch_https(installer, monkeypatch, https)
    result = _step(installer.verify_step("proxy.adopt", {}), "proxy.adopt")["result"]
    assert result["status"] == "passed" and result["warning"]["code"] == "PROXY_TLS_UNTRUSTED"


def _patch_https(installer, monkeypatch, https):
    original = installer._ctx

    def ctx(state=None, step_id=None):
        made = original(state, step_id)
        made.https = https
        return made

    monkeypatch.setattr(installer, "_ctx", ctx)


@pytest.mark.req("V1-PROXY-10")
@pytest.mark.parametrize("own", [True, False])
def test_behind_the_users_own_proxy_the_apps_ask_authelia_inside(tmp_path, own):
    """Only the user's devices may know its certificate, and then no sign-in through it worked."""
    installer, driver, *_ = make_installer(tmp_path)
    _answer(installer, proxy=ComponentChoice(choice="have" if own else "need"))
    installer.start_apply(background=False)
    specs = {c.spec.aliases[0]: c.spec.env_dict() for c in driver.containers.values() if c.spec.aliases}
    inside = "http://authelia:9091/authelia" if own else None
    assert specs["hub"].get("HUB_OIDC_INTERNAL_URL") == inside
    assert specs["hub"]["HUB_OIDC_ISSUER"] == "https://hub.example.lan/authelia"
    if "models" in specs:
        assert specs["models"].get("AHI_OIDC_INTERNAL_URL") == inside


@pytest.mark.req("V1-PROXY-02")
def test_proxy_checks_wait_for_the_hub(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _answer(installer, proxy=ComponentChoice(choice="have"))
    with pytest.raises(InstallerError) as excinfo:
        installer.verify_step("proxy.adopt", {})
    assert excinfo.value.code == "INTERVIEW_WRONG_STAGE"


# V1-PROXY-03 to 05


def _caddy(driver):
    return next(c.spec for c in driver.containers.values() if c.spec.aliases[0] == comp.CADDY_HOST)


@pytest.mark.req("V1-PROXY-03", "V1-PROXY-06")
def test_the_managed_proxy_publishes_only_web_ports_and_reads_a_configuration_the_installer_writes(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _answer(installer)
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    spec = _caddy(driver)
    assert spec.image == comp.CADDY_IMAGE and "@sha256:" in spec.image
    assert spec.ports == ((80, 80), (443, 443))
    assert "hub.example.lan" in spec.aliases
    assert all("docker.sock" not in m.target for m in spec.mounts)
    files = seeded(driver, "proxy-config")
    text = files["Caddyfile"]
    assert "admin off" in text and "auto_https disable_certs" in text
    assert "https://hub.example.lan {" in text
    # One site, the hub's name; Authelia and the farm are paths of it (decision 133).
    assert "reverse_proxy authelia:9091" in text and "openprinthq" not in text
    # Authelia's sign-in may show in a frame of the hub's own pages, for a desktop whose session ended, and
    # in no other site's.
    assert "header_down X-Frame-Options SAMEORIGIN" in text
    assert "header_down Content-Security-Policy \"frame-ancestors 'none'\" \"frame-ancestors 'self'\"" in text
    # The hub last, then the hub's own pages for when it does not answer (V2-LOOK-02).
    hub_last = "reverse_proxy hub:8080 {\n\t\t\tflush_interval -1\n\t\t}\n\t}\n\thandle_errors 502 503 504 {"
    assert hub_last in text and text.count("handle {") == 2
    # No upload limit (V1-PROXY-06): Caddy has none unless told.
    assert "max_size" not in text and "request_body" not in text
    assert spec.env_dict()["AHI_CADDY_CONF"] == caddy.digest(
        installer.load().plan, installer.store.load_secrets()
    )


@pytest.mark.req("V1-PROXY-03")
def test_applying_again_leaves_the_proxy_as_it_was(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _answer(installer)
    installer.start_apply(background=False)
    before = _caddy(driver)
    journal = installer.store.load_apply()
    journal["phases"][-2]["status"] = journal["phases"][-1]["status"] = "pending"
    installer.store.save_apply(journal)
    state = installer.load()
    state.stage = Stage.APPLY
    installer.save(state)
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    assert _caddy(driver) == before


@pytest.mark.req("V1-PROXY-01", "V1-PROXY-04")
def test_a_public_name_gets_its_certificate_by_acme_from_the_server_the_manager_is_set_to(tmp_path):
    installer, driver, *_ = make_installer(tmp_path)
    object.__setattr__(installer.settings, "acme_server", "https://acme.test:14000/dir")
    object.__setattr__(installer.settings, "acme_server_tls_verify", False)
    _answer(installer, away=True, host="hub.example.org")
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    files = seeded(driver, "proxy-config")
    text = files["Caddyfile"]
    assert "acme_ca https://acme.test:14000/dir" in text and "acme_ca_root /etc/caddy/acme-ca.pem" in text
    assert "auto_https" not in text and "tls /etc/caddy" not in text
    assert files["acme-ca.pem"].startswith("-----BEGIN CERTIFICATE-----")
    assert "lan.key" not in files


@pytest.mark.req("V1-PROXY-04")
def test_a_failed_public_certificate_stops_apply_with_what_to_check_and_resumes_there(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    refused = json.dumps(
        {"level": "error", "msg": "could not get certificate from issuer", "error": "challenge failed: 403"}
    )
    status = {"code": 502, "log": refused}
    installer._apply_overrides["https_get"] = lambda url: status["code"]  # noqa: SLF001
    installer._apply_overrides["logs"] = lambda name: status["log"]  # noqa: SLF001
    _answer(installer, away=True, host="hub.example.org")
    view = installer.start_apply(background=False)
    assert view["apply"]["error"]["code"] == "PROXY_ACME_FAILED", view["apply"]
    assert "challenge failed" in view["apply"]["error"]["detail"]
    assert any("port 80" in line for line in view["apply"]["error"]["check"])
    status.update(code=200, log="")
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done"


@pytest.mark.req("V1-PROXY-04")
def test_lets_encrypts_weekly_limit_says_when_to_try_again_and_not_to_fix_dns(tmp_path):
    # B44: the limit is the authority's, so DNS and port 80 are not the advice.
    installer, driver, hub, pg = make_installer(tmp_path)
    limited = json.dumps(
        {"level": "error", "msg": "could not get certificate from issuer", "error": "HTTP 429 "
         "urn:ietf:params:acme:error:rateLimited - too many certificates (5) already issued for this "
         "exact set of identifiers in the last 168h0m0s, retry after 2026-11-15 04:51:35 UTC: see the "
         "rate limits"}
    )  # fmt: skip
    status = {"code": 502, "log": limited}
    installer._apply_overrides["https_get"] = lambda url: status["code"]  # noqa: SLF001
    installer._apply_overrides["logs"] = lambda name: status["log"]  # noqa: SLF001
    _answer(installer, away=True, host="hub.example.org")
    view = installer.start_apply(background=False)
    assert view["apply"]["error"]["code"] == "PROXY_ACME_RATE_LIMITED", view["apply"]
    assert view["apply"]["error"]["detail"] == "it may be asked again after 2026-11-15 04:51:35 UTC"
    assert not any("port 80" in line for line in view["apply"]["error"]["check"])
    status.update(code=200, log="")
    assert installer.start_apply(background=False)["apply"]["state"] == "done"


@pytest.mark.req("V1-BACK-02")
def test_a_full_backup_keeps_the_proxys_certificates(tmp_path):
    from manager import backups
    from manager import interview as iv

    installer, *_ = make_installer(tmp_path)
    _answer(installer, away=True, host="hub.example.org")
    plan = iv.build_plan(installer.load())
    assert "data/proxy-data.tar" in [i.name for i in backups.items(plan, "full")]
    assert "data/proxy-data.tar" not in [i.name for i in backups.items(plan, "databases")]


@pytest.mark.req("V1-PROXY-05")
def test_a_hub_used_at_home_gets_a_certificate_from_the_installs_own_authority(tmp_path):
    installer, driver, *_ = make_installer(tmp_path)
    _answer(installer)
    installer.start_apply(background=False)
    secrets = installer.store.load_secrets()
    ca = x509.load_pem_x509_certificate(secrets.get(tls.CA_CERT).encode())
    leaf = x509.load_pem_x509_certificate(secrets.get(tls.HUB_CERT).encode())
    assert leaf.issuer == ca.subject
    leaf.verify_directly_issued_by(ca)
    san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["hub.example.lan"]
    constraints = ca.extensions.get_extension_for_class(x509.NameConstraints)
    assert constraints.critical
    assert [n.value for n in constraints.value.permitted_subtrees] == ["example.lan"]
    assert (leaf.not_valid_after_utc - leaf.not_valid_before_utc).days <= 398
    files = seeded(driver, "proxy-config")
    assert files["lan.key"] == secrets.get(tls.HUB_KEY)
    assert files["lan.crt"] == secrets.get(tls.HUB_CERT) + secrets.get(tls.CA_CERT)
    assert "\ttls /etc/caddy/lan.crt /etc/caddy/lan.key\n" in files["Caddyfile"]


@pytest.mark.req("V1-PROXY-05")
def test_the_authority_is_offered_for_download_with_instructions_and_its_key_never_is(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _answer(installer)
    client = signed_in(create_app(installer.settings, installer))
    assert client.get("/api/v1/install/ca.crt").json()["error"]["code"] == "TLS_NO_AUTHORITY"
    installer.start_apply(background=False)
    response = client.get("/api/v1/install/ca.crt")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-x509-ca-cert")
    assert response.text.startswith("-----BEGIN CERTIFICATE-----")
    assert "PRIVATE KEY" not in response.text
    view = client.get("/api/v1/install/state").json()
    assert view["tls"]["mode"] == "lan" and view["tls"]["authority_ready"] is True
    assert set(view["tls"]["trust_instructions"]) == {"windows", "macos", "linux", "ios", "android"}
    key = installer.store.load_secrets().get(tls.CA_KEY)
    assert key not in json.dumps(view) and key not in (tmp_path / "data" / "interview.json").read_text()


@pytest.mark.req("V1-PROXY-05")
def test_the_hub_certificate_is_reissued_only_when_its_names_change(tmp_path):
    from manager.plan import Component, Plan
    from manager.secrets import SecretStore

    def plan(host):
        return Plan(
            install_id="tls-1",
            farm=Farm.OPENPRINTHQ,
            hostnames={"hub": host},
            components={"proxy": Component(mode=Mode.MANAGED)},
        )

    store = SecretStore()
    assert tls.ensure_lan_certificates(plan("hub.workshop.lan"), store) is True
    first_ca, first_leaf = store.get(tls.CA_CERT), store.get(tls.HUB_CERT)
    assert tls.ensure_lan_certificates(plan("hub.workshop.lan"), store) is False
    assert tls.ensure_lan_certificates(plan("hub2.workshop.lan"), store) is True
    assert store.get(tls.CA_CERT) == first_ca and store.get(tls.HUB_CERT) != first_leaf
    assert tls.describe(store.get(tls.HUB_CERT)).names == ("hub2.workshop.lan",)


@pytest.mark.req("V1-PROXY-05")
@pytest.mark.parametrize(
    "host, root",
    [("hub.lan", "lan"), ("hub.workshop.lan", "workshop.lan"), ("openprinthq.com", "openprinthq.com")],
)
def test_the_authority_covers_only_this_installs_names(host, root):
    assert tls._domain_root(host) == root


@pytest.mark.req("V1-PROXY-09")
def test_the_home_certificate_renews_itself_at_night_in_its_last_30_days(tmp_path):
    installer, driver, *_ = make_installer(tmp_path)
    _answer(installer)
    installer.start_apply(background=False)
    before = installer.store.load_secrets()
    ends = tls.describe(before.get(tls.HUB_CERT)).not_after
    night = ends.replace(hour=3, minute=10)
    assert installer.renew_certificate_once(night - timedelta(days=40)) is False
    assert installer.renew_certificate_once((night - timedelta(days=20)).replace(hour=14)) is False  # by day
    real, tls._now = tls._now, lambda: night - timedelta(days=20)
    try:
        assert installer.renew_certificate_once(night - timedelta(days=20)) is True
    finally:
        tls._now = real
    after = installer.store.load_secrets()
    assert after.get(tls.CA_CERT) == before.get(tls.CA_CERT)  # every device still trusts it
    renewed = tls.describe(after.get(tls.HUB_CERT))
    assert renewed.not_after > ends + timedelta(days=300) and renewed.names == ("hub.example.lan",)
    assert seeded(driver, "proxy-config")["lan.crt"].startswith(after.get(tls.HUB_CERT))
    assert installer.renew_certificate_once(night - timedelta(days=19)) is False  # a fresh one is left alone


@pytest.mark.req("V1-PROXY-09")
def test_a_home_certificate_about_to_end_does_not_wait_for_the_night(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _answer(installer)
    installer.start_apply(background=False)
    ends = tls.describe(installer.store.load_secrets().get(tls.HUB_CERT)).not_after
    noon = (ends - timedelta(days=2)).replace(hour=12)
    assert installer.certificate_due(noon) and not installer.certificate_due(noon - timedelta(days=5))
    # A public certificate is the proxy's own to renew.
    other, *_ = make_installer(tmp_path / "public")
    _answer(other, away=True, host="hub.example.org")
    other.start_apply(background=False)
    assert not other.certificate_due(noon)


# V1-PROXY-07


@pytest.mark.req("V1-PROXY-07")
def test_the_check_from_outside_shows_a_command_and_passes_when_the_hub_sees_it(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _answer(installer, away=True, host="hub.example.org")
    installer.start_apply(background=False)
    view = installer.verify_step("reach.outside", {})
    step = _step(view, "reach.outside")
    assert step["result"]["error"]["code"] == "REACH_NOT_SEEN"
    command = step["show"]["command"]
    assert command.startswith("curl -fsS https://hub.example.org/api/setup/v1/reach/")
    token = command.rsplit("/", 1)[-1]
    # Checking again before it arrives keeps the same command.
    view = installer.verify_step("reach.outside", {})
    assert _step(view, "reach.outside")["show"]["command"] == command
    hub.hit(token)
    view = installer.verify_step("reach.outside", {})
    assert _step(view, "reach.outside")["result"]["status"] == "passed"
    assert view["pending"]["later"] == ["auth.signin", "backup.setup"]


@pytest.mark.req("V1-PROXY-07")
def test_an_expired_check_is_replaced_with_a_new_command(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _answer(installer, away=True, host="hub.example.org")
    installer.start_apply(background=False)
    first = _step(installer.verify_step("reach.outside", {}), "reach.outside")["show"]["command"]
    hub.reach.clear()  # the hub forgot it: expired
    second = _step(installer.verify_step("reach.outside", {}), "reach.outside")["show"]["command"]
    assert second != first


# B11: the hub's name and public DNS, before Let's Encrypt is asked


@pytest.mark.req("V1-PROXY-08")
def test_a_name_with_no_dns_record_is_said_at_the_access_step_and_not_for_use_at_home(tmp_path):
    installer, *_ = make_installer(tmp_path)  # no DNS in unit tests: no name resolves
    _answer(installer, away=True, host="hub.example.org")
    warning = installer.view()["access"]["name_warning"]
    assert warning.startswith("hub.example.org has no DNS record yet.")
    assert "port 80" in warning

    installer.go_back(Stage.ACCESS)
    installer.answer_access(False, "hub.example.lan", "Test workshop")
    assert installer.view()["access"]["name_warning"] is None

    installer._name_taken = lambda name: True  # noqa: SLF001
    installer.answer_access(True, "hub.example.org", "Test workshop")
    assert installer.view()["access"]["name_warning"] is None


@pytest.mark.req("V1-PROXY-04", "V1-PROXY-08")
def test_lets_encrypt_is_not_asked_for_a_name_with_no_dns_record(tmp_path):
    installer, driver, *_ = make_installer(tmp_path)
    installer._apply_overrides["name_resolves"] = lambda name: False  # noqa: SLF001
    _answer(installer, away=True, host="hub.example.org")
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "failed"
    failed = next(p for p in view["apply"]["phases"] if p["status"] == "failed")
    assert failed["id"] == "proxy"
    assert failed["error"]["code"] == "PROXY_NAME_NOT_FOUND"
    assert failed["error"]["detail"] == "hub.example.org: no DNS record (A or AAAA)"
    assert not [n for n in driver.containers if n.endswith("-proxy-caddy")], "Caddy was started anyway"

    # Once the record exists, trying again carries on and gets the certificate.
    installer._apply_overrides["name_resolves"] = lambda name: True  # noqa: SLF001
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    assert [n for n in driver.containers if n.endswith("-proxy-caddy")]

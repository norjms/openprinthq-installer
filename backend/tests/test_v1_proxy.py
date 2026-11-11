"""The hub's front door: away from home or not (V1-PROXY-01), an existing proxy (V1-PROXY-02), the managed
NPMplus (V1-PROXY-03), its certificates (V1-PROXY-04, V1-PROXY-05), uploads (V1-PROXY-06) and the check from
outside (V1-PROXY-07). Unit level, against fakes; the e2e suite runs the real proxies."""

import json

import httpx
import pytest
from cryptography import x509

from manager import components as comp
from manager import proxyconf, tls
from manager.errors import InstallerError
from manager.interview import ComponentChoice, Stage
from manager.main import create_app
from manager.npmplus import NPMplus
from manager.plan import Farm, Mode
from tests.support.api import signed_in
from tests.support.samples import check_golden
from tests.support.v1 import FakeNPMplus, make_installer

NEED = ComponentChoice(choice="need")


def _answer(installer, away=False, host="hub.example.lan", proxy=NEED, spoolman="skip"):
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.OPENPRINTHQ, "Proxy workshop")
    installer.answer_access(away, host)
    installer.answer_components(
        {"database": NEED, "auth": NEED, "proxy": proxy, "spoolman": ComponentChoice(choice=spoolman)}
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
    installer.continue_preflight()
    installer.answer_farm(Farm.LEGACY_FARM, "Away")
    for local in ("hub.lan", "hub.local", "artisan.home.arpa", "hub.internal"):
        with pytest.raises(InstallerError) as excinfo:
            installer.answer_access(True, local)
        assert excinfo.value.code == "HOSTNAME_NOT_PUBLIC"
    installer.answer_access(True, "hub.example.org")
    view = installer.answer_components(
        {"database": NEED, "auth": NEED, "proxy": NEED, "spoolman": ComponentChoice(choice="skip")}
    )
    # Cloudflare is offered for the public name (V2-CF-01), and being optional it is not pending.
    assert _steps(view) == ["auth.signin", "dns.cloudflare", "reach.outside", "backup.setup"]
    assert view["pending"] == {"blocking": [], "later": ["auth.signin", "reach.outside", "backup.setup"]}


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
def test_an_existing_proxy_also_serves_the_managed_authentik(kind):
    from manager.plan import Component

    plan = _adopt_plan(False, auth_port="9000")
    plan = plan.model_copy(update={"components": {**plan.components, "auth": Component(mode=Mode.MANAGED)}})
    text = proxyconf.render(kind, plan)
    check_golden(f"proxy/{kind}-lan-auth.txt", text)
    # A path of the hub's name, not a name of its own (decision 133).
    assert "/apps/auth" in text and "9000" in text and "auth.example.lan" not in text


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
    assert _steps(view) == ["proxy.adopt", "auth.signin", "backup.setup"]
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
    downloads = view["steps"][0]["downloads"]
    assert {d["path"] for d in downloads} == {f"proxy-config/{k}" for k in proxyconf.KINDS}


def _https(handler):
    return lambda verify: httpx.Client(transport=httpx.MockTransport(handler), verify=verify)


def _adopted(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _answer(installer, proxy=ComponentChoice(choice="have"))
    installer.start_apply(background=False)
    return installer, hub


@pytest.mark.req("V1-PROXY-02")
def test_the_adopted_proxy_is_verified_by_a_one_time_token_reaching_this_hub(tmp_path, monkeypatch):
    installer, hub = _adopted(tmp_path)

    def through_proxy(request):
        if request.url.path == "/apps/auth/-/health/live/":
            assert request.url.host == "hub.example.lan"
            return httpx.Response(200)
        assert request.url.host == "hub.example.lan"
        hub.hit(request.url.path.rsplit("/", 1)[-1], via_proxy=True)
        return httpx.Response(200, json={"ok": True})

    _patch_https(installer, monkeypatch, _https(through_proxy))
    view = installer.verify_step("proxy.adopt", {})
    result = view["steps"][0]["result"]
    assert result["status"] == "passed", result
    assert view["pending"]["later"] == ["auth.signin", "backup.setup"]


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
    assert view["steps"][0]["result"]["error"]["code"] == code


@pytest.mark.req("V1-PROXY-02")
def test_an_untrusted_certificate_passes_with_a_warning(tmp_path, monkeypatch):
    installer, hub = _adopted(tmp_path)

    def handler(request):
        hub.hit(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200)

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


@pytest.mark.req("V1-PROXY-02")
def test_proxy_checks_wait_for_the_hub(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _answer(installer, proxy=ComponentChoice(choice="have"))
    with pytest.raises(InstallerError) as excinfo:
        installer.verify_step("proxy.adopt", {})
    assert excinfo.value.code == "INTERVIEW_WRONG_STAGE"


# V1-PROXY-03 to 05


@pytest.mark.req("V1-PROXY-03")
def test_the_managed_proxy_publishes_only_web_ports_and_is_set_up_through_its_own_api(tmp_path):
    proxy = FakeNPMplus(up_after=2)
    installer, driver, hub, pg = make_installer(tmp_path, proxy=proxy)
    _answer(installer)
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    spec = next(c.spec for c in driver.containers.values() if c.spec.aliases[0] == comp.NPMPLUS_HOST)
    assert spec.image == comp.NPMPLUS_IMAGE and "@sha256:" in spec.image
    assert spec.ports == ((80, 80), (443, 443))  # never 81, the admin interface
    assert "hub.example.lan" in spec.aliases
    env = spec.env_dict()
    password = installer.store.load_secrets().get(comp.PROXY_ADMIN_PASSWORD)
    assert env["INITIAL_ADMIN_PASSWORD"] == password and len(password) >= 32
    assert proxy.credentials == (env["INITIAL_ADMIN_EMAIL"], password)
    # One proxy host, the hub's name; Authentik is a location of it (decision 133).
    (host,) = proxy.hosts.values()
    assert host["body"]["forward"] == (comp.HUB_HOST, comp.HUB_PORT)
    assert host["body"]["locations"] == [("/apps/auth", comp.AUTHENTIK_HOST, comp.AUTHENTIK_PORT)]
    assert password not in json.dumps(view)


@pytest.mark.req("V1-PROXY-03")
def test_applying_again_changes_nothing_in_the_proxy(tmp_path):
    proxy = FakeNPMplus()
    installer, driver, hub, pg = make_installer(tmp_path, proxy=proxy)
    _answer(installer)
    installer.start_apply(background=False)
    before = list(proxy.changes)
    journal = installer.store.load_apply()
    journal["phases"][-2]["status"] = journal["phases"][-1]["status"] = "pending"
    installer.store.save_apply(journal)
    state = installer.load()
    state.stage = Stage.APPLY
    installer.save(state)
    installer.start_apply(background=False)
    assert proxy.changes == before


@pytest.mark.req("V1-PROXY-04")
def test_a_failed_public_certificate_stops_apply_with_what_to_check_and_resumes_there(tmp_path):
    proxy = FakeNPMplus(acme_fails=True)
    installer, driver, hub, pg = make_installer(tmp_path, proxy=proxy)
    _answer(installer, away=True, host="hub.example.org")
    view = installer.start_apply(background=False)
    assert view["apply"]["error"]["code"] == "PROXY_ACME_FAILED"
    assert any("port 80" in line for line in view["apply"]["error"]["check"])
    proxy.acme_fails = False
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done"
    assert [c["provider"] for c in proxy.certificates.values()] == ["letsencrypt"]


@pytest.mark.req("V1-PROXY-05")
def test_a_hub_used_at_home_gets_a_certificate_from_the_installs_own_authority(tmp_path):
    proxy = FakeNPMplus()
    installer, *_ = make_installer(tmp_path, proxy=proxy)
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
    uploaded = next(iter(proxy.certificates.values()))
    assert uploaded["provider"] == "other" and uploaded["key"] == secrets.get(tls.HUB_KEY)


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
            farm=Farm.LEGACY_FARM,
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
    [("hub.lan", "lan"), ("hub.workshop.lan", "workshop.lan"), ("artisanhub.com", "artisanhub.com")],
)
def test_the_authority_covers_only_this_installs_names(host, root):
    assert tls._domain_root(host) == root


# NPMplus's own API, as the client speaks it


def _npm_server():
    state = {"hosts": [], "puts": 0, "posts": [], "cookie": False}

    def handler(request):
        path = request.url.path
        if path == "/api/tokens" and request.method == "POST":
            assert json.loads(request.content) == {"identity": "admin@hub.example.lan", "secret": "pw"}
            return httpx.Response(
                200,
                json={"expires": "2026-11-10T00:00:00Z"},
                headers={"set-cookie": "__Host-Http-token=s%3Aabc; Path=/; Secure; HttpOnly"},
            )
        if path == "/api/nginx/proxy-hosts" and request.method == "GET":
            return httpx.Response(200, json=state["hosts"])
        if path == "/api/nginx/proxy-hosts" and request.method == "POST":
            body = json.loads(request.content)
            state["posts"].append(body)
            state["hosts"].append({"id": 7, **body})
            return httpx.Response(201, json={"id": 7, **body})
        if path.startswith("/api/nginx/proxy-hosts/") and request.method == "PUT":
            state["puts"] += 1
            return httpx.Response(200, json={"id": 7})
        return httpx.Response(404, json={"error": {"message": "Not Found"}})

    return state, lambda base: httpx.Client(base_url=base, transport=httpx.MockTransport(handler))


@pytest.mark.req("V1-PROXY-03", "V1-PROXY-06")
def test_the_npmplus_client_signs_in_and_creates_the_proxy_host_once(tmp_path):
    state, client = _npm_server()
    with NPMplus("npmplus", "admin@hub.example.lan", "pw", client=client) as npm:
        assert npm.proxy_host(["hub.example.lan"], "hub", 8080, 3) == 7
        assert npm.proxy_host(["hub.example.lan"], "hub", 8080, 3) == 7
    assert len(state["posts"]) == 1 and state["puts"] == 0
    body = state["posts"][0]
    assert body["forward_host"] == "hub" and body["forward_port"] == 8080 and body["ssl_forced"] is True
    assert body["advanced_config"] == "client_max_body_size 0;"


@pytest.mark.req("V1-OPHQ-06")
def test_the_npmplus_client_sends_paths_of_a_name_elsewhere_with_what_npmplus_requires(tmp_path):
    state, client = _npm_server()
    with NPMplus("npmplus", "admin@hub.example.lan", "pw", client=client) as npm:
        npm.proxy_host(["hub.example.lan"], "hub", 8080, 3, [("/farm", "openprinthq-router", 80)])
    (location,) = state["posts"][0]["locations"]
    assert location["path"] == "/farm" and location["location_type"] == "^~ "
    assert (location["forward_host"], location["forward_port"]) == ("openprinthq-router", 80)
    # NPMplus refuses a location without these (found by the end-to-end install).
    assert location["npmplus_access_list_ids"] == [] and location["npmplus_access_list_type"] == "global"


@pytest.mark.req("V1-PROXY-03")
def test_the_npmplus_client_turns_refusals_into_catalogue_codes():
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "Invalid email or password"}})

    with NPMplus(
        "npmplus",
        "a@b.test",
        "x",
        client=lambda b: httpx.Client(base_url=b, transport=httpx.MockTransport(handler)),
    ) as npm:
        with pytest.raises(InstallerError) as excinfo:
            npm.sign_in()
    assert excinfo.value.code == "PROXY_API_REFUSED" and "Invalid email or password" in excinfo.value.detail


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
    installer.answer_access(False, "hub.example.lan")
    assert installer.view()["access"]["name_warning"] is None

    installer._name_taken = lambda name: True  # noqa: SLF001
    installer.answer_access(True, "hub.example.org")
    assert installer.view()["access"]["name_warning"] is None


@pytest.mark.req("V1-PROXY-04", "V1-PROXY-08")
def test_lets_encrypt_is_not_asked_for_a_name_with_no_dns_record(tmp_path):
    proxy = FakeNPMplus()
    installer, *_ = make_installer(tmp_path, proxy=proxy)
    installer._apply_overrides["name_resolves"] = lambda name: False  # noqa: SLF001
    _answer(installer, away=True, host="hub.example.org")
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "failed"
    failed = next(p for p in view["apply"]["phases"] if p["status"] == "failed")
    assert failed["id"] == "proxy_host"
    assert failed["error"]["code"] == "PROXY_NAME_NOT_FOUND"
    assert failed["error"]["detail"] == "hub.example.org: no DNS record (A or AAAA)"
    assert not proxy.certificates, "a certificate was requested anyway"

    # Once the record exists, trying again carries on and gets the certificate.
    installer._apply_overrides["name_resolves"] = lambda name: True  # noqa: SLF001
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    assert proxy.certificates

"""Authentik for the hub's sign-in: not skippable (V1-AUTH-05), set up through its API idempotently
(V1-AUTH-01), from a blueprint (V1-AUTH-03), run by the installer (V1-AUTH-04), and checked by a person
signing in (V1-AUTH-02). Unit level; the e2e suite signs in for real."""

import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from manager import authentik as ak
from manager import components as comp
from manager import tls
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from manager.main import create_app
from manager.plan import Farm
from tests.support.api import signed_in
from tests.support.samples import check_golden
from tests.support.v1 import FakeAuthentik, make_installer

NEED = ComponentChoice(choice="need")


def _answer(installer, auth=NEED, away=False, host="hub.workshop.lan"):
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.OPENPRINTHQ, "Sign-in workshop")
    installer.answer_access(away, host)
    return installer.answer_components(
        {"database": NEED, "proxy": NEED, "spoolman": ComponentChoice(choice="skip"), "auth": auth}
    )


def _step(view, step_id):
    return next(s for s in view["steps"] if s["id"] == step_id)


@pytest.mark.req("V1-AUTH-05")
def test_authentik_cannot_be_skipped(tmp_path):
    installer, *_ = make_installer(tmp_path)
    question = next(q for q in installer.view()["components"]["questions"] if q["name"] == "auth")
    assert question["choices"] == ["have", "need"]
    with pytest.raises(InstallerError) as excinfo:
        _answer(installer, auth=ComponentChoice(choice="skip"))
    assert excinfo.value.code == "COMPONENT_NOT_SKIPPABLE"
    with pytest.raises(InstallerError) as excinfo:
        _answer(installer, auth=ComponentChoice(choice="have"))
    assert "token or blueprint" in excinfo.value.detail


# V1-AUTH-04: the Authentik the installer runs


@pytest.mark.req("V1-AUTH-04")
def test_the_managed_authentik_runs_with_its_own_database_and_no_docker_socket(tmp_path):
    fake = FakeAuthentik(up_after=3)
    installer, driver, hub, pg = make_installer(tmp_path, auth=fake)
    _answer(installer)
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    specs = {
        c.spec.aliases[0]: c.spec
        for c in driver.containers.values()
        if c.spec.label_dict()["artisanhub.component"] == "auth"
    }
    assert set(specs) == {"authentik-db", "authentik-server", "authentik-worker"}
    assert specs["authentik-server"].image == comp.AUTHENTIK_IMAGE and "@sha256:" in comp.AUTHENTIK_IMAGE
    assert specs["authentik-server"].command == ("server",) and specs["authentik-worker"].command == (
        "worker",
    )
    for spec in specs.values():
        assert spec.ports == ()
        assert all("docker.sock" not in m.target for m in spec.mounts)
    secrets = installer.store.load_secrets()
    env = specs["authentik-server"].env_dict()
    assert env["AUTHENTIK_BOOTSTRAP_TOKEN"] == secrets.get(comp.AUTH_BOOTSTRAP_TOKEN)
    assert env["AUTHENTIK_POSTGRESQL__HOST"] == "authentik-db"
    # The administrator's password is the owner's to choose on Authentik's own page (V1-AUTH-06).
    assert "AUTHENTIK_BOOTSTRAP_PASSWORD" not in env
    assert fake.token == secrets.get(comp.AUTH_BOOTSTRAP_TOKEN)
    assert fake.provider == {
        "callback": "https://hub.workshop.lan/auth/callback",
        "client_id": "artisanhub",
        "secret": secrets.get(comp.AUTH_CLIENT_SECRET),
    }
    assert "akadmin" in fake.groups["hub-admins"]


@pytest.mark.req("V1-AUTH-04")
def test_the_hub_is_told_where_to_sign_in_and_to_trust_the_installs_authority(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _answer(installer)
    view = installer.start_apply(background=False)
    plan = view["plan"]
    assert plan["hostnames"] == {"hub": "hub.workshop.lan", "auth": "auth.workshop.lan"}
    hub_spec = next(c.spec for c in driver.containers.values() if c.spec.aliases[0] == "hub")
    env = hub_spec.env_dict()
    secrets = installer.store.load_secrets()
    assert env["HUB_OIDC_ISSUER"] == "https://auth.workshop.lan/application/o/artisanhub/"
    assert env["HUB_OIDC_CLIENT_ID"] == "artisanhub"
    assert env["HUB_OIDC_CLIENT_SECRET"] == secrets.get(comp.AUTH_CLIENT_SECRET)
    assert env["HUB_OIDC_CA_PEM"] == secrets.get(tls.CA_CERT)
    assert (env["HUB_ADMIN_GROUP"], env["HUB_USER_GROUPS"]) == ("hub-admins", "hub-users")
    proxy = next(c.spec for c in driver.containers.values() if c.spec.aliases[0] == comp.NPMPLUS_HOST)
    assert "auth.workshop.lan" in proxy.aliases


@pytest.mark.req("V1-AUTH-04")
def test_the_authentik_name_defaults_beside_the_hub_and_must_differ_from_it(tmp_path):
    from manager.interview import default_auth_hostname

    assert default_auth_hostname("hub.example.org") == "auth.example.org"
    assert default_auth_hostname("hub.lan") == "auth.hub.lan"
    installer, *_ = make_installer(tmp_path)
    with pytest.raises(InstallerError) as excinfo:
        _answer(installer, auth=ComponentChoice(choice="need", hostname="hub.workshop.lan"))
    assert excinfo.value.code == "INTERVIEW_ANSWER_INVALID"


@pytest.mark.req("V1-AUTH-04")
def test_a_suggested_authentik_name_already_in_use_is_replaced_by_one_paired_with_the_hub(tmp_path):
    """B1: on the beta, the auth. name beside the hub was already taken. The suggestion avoids a name that
    resolves, and the name suggested is the one kept."""
    from manager.interview import default_auth_hostname

    taken = {"auth.example.org"}.__contains__
    assert default_auth_hostname("beta-hub.example.org", taken) == "auth-beta-hub.example.org"
    assert default_auth_hostname("beta-hub.example.net", taken) == "auth.example.net"
    assert (
        default_auth_hostname("example.org", taken) == "auth.example.org"
    )  # nothing beside it to collide with

    installer, *_ = make_installer(tmp_path)
    installer._name_taken = taken
    view = _answer(installer, away=True, host="beta-hub.example.org")
    assert view["access"]["auth_default_hostname"] == "auth-beta-hub.example.org"
    assert view["access"]["hostnames"] == {"hub": "beta-hub.example.org", "auth": "auth-beta-hub.example.org"}
    assert view["components"]["answers"]["auth"]["hostname"] == "auth-beta-hub.example.org"

    # A name typed in is kept as typed, whether or not it resolves.
    installer2, *_ = make_installer(tmp_path / "typed")
    installer2._name_taken = taken
    view = _answer(
        installer2,
        auth=ComponentChoice(choice="need", hostname="beta-auth.example.org"),
        away=True,
        host="beta-hub.example.org",
    )
    assert view["access"]["hostnames"]["auth"] == "beta-auth.example.org"


@pytest.mark.req("V1-AUTH-04")
def test_a_name_lookup_that_fails_or_hangs_counts_as_free():
    from manager.installer import name_exists

    assert name_exists("name-that-does-not-exist.invalid") is False


# V1-AUTH-01: an existing Authentik, set up through its API


def _authentik_server():
    """Enough of Authentik's API for configure(): lists by query, create, change, add to group."""
    db = {
        "flows": [
            {"pk": "flow-authz", "slug": ak.AUTHORIZATION_FLOW},
            {"pk": "flow-inval", "slug": ak.INVALIDATION_FLOW},
        ],
        "keys": [{"pk": "key-1", "name": ak.SIGNING_KEY}],
        "scopes": [
            {"pk": f"map-{s}", "managed": f"goauthentik.io/providers/oauth2/scope-{s}"}
            for s in (*ak.SCOPES, "entitlements")
        ],
        "groups": [],
        "providers": [],
        "apps": [],
        "users": [{"pk": 7, "username": "akadmin", "groups": []}],
        "policies": [{"pk": "pol-default", "name": ak.PASSWORD_POLICY}],
        "prompts": [],
        "prompt_stages": [],
        "write_stages": [],
        "login_stages": [],
        "bindings": [],
        "brands": [{"brand_uuid": "brand-1", "domain": "authentik-default", "default": True}],
        "recoveries": [],
        "writes": [],
    }

    def match(items, params):
        return [
            i for i in items if all(str(i.get(k)).lower() == v.lower() for k, v in params.items() if k in i)
        ]

    def handler(request):
        assert request.headers["Authorization"] == "Bearer good-token"
        path = request.url.path.removeprefix("/api/v3")
        params = {k: v[0] for k, v in parse_qs(urlsplit(str(request.url)).query).items()}
        body = json.loads(request.content) if request.content else None
        table = {
            "/flows/instances/": "flows",
            "/crypto/certificatekeypairs/": "keys",
            "/propertymappings/provider/scope/": "scopes",
            "/core/groups/": "groups",
            "/providers/oauth2/": "providers",
            "/core/applications/": "apps",
            "/core/users/": "users",
            "/policies/password/": "policies",
            "/stages/prompt/prompts/": "prompts",
            "/stages/prompt/stages/": "prompt_stages",
            "/stages/user_write/": "write_stages",
            "/stages/user_login/": "login_stages",
            "/flows/bindings/": "bindings",
            "/core/brands/": "brands",
        }
        if request.method == "POST" and path.endswith("/recovery/"):
            # Authentik builds the link from the address the request came to: an internal one here.
            db["recoveries"].append(body)
            brand = next(b for b in db["brands"] if b["default"])
            flow = next((f for f in db["flows"] if f["pk"] == brand.get("flow_recovery")), None)
            if flow is None:
                return httpx.Response(400, json={"non_field_errors": ["No recovery flow set."]})
            return httpx.Response(
                200, json={"link": f"http://authentik:9000/if/flow/{flow['slug']}/?flow_token=one-time-abc"}
            )
        if request.method == "GET" and path in table:
            return httpx.Response(200, json={"results": match(db[table[path]], params)})
        if request.method == "POST" and path in table:
            item = {"pk": f"{table[path]}-{len(db[table[path]]) + 1}", **body}
            if path == "/providers/oauth2/":
                item["redirect_uris"] = [
                    {**u, "redirect_uri_type": "authorization"} for u in body["redirect_uris"]
                ]
            db[table[path]].append(item)
            db["writes"].append(f"POST {path}")
            return httpx.Response(201, json=item)
        if request.method == "PATCH":
            db["writes"].append(f"PATCH {path}")
            base, key = path.rstrip("/").rsplit("/", 1)
            for item in db.get(table.get(base + "/", ""), []):
                if key in (str(item.get("pk")), item.get("slug"), item.get("brand_uuid")):
                    item.update(body)
                    return httpx.Response(200, json=item)
            return httpx.Response(200, json={"pk": key, **body})
        if request.method == "POST" and path.endswith("/add_user/"):
            db["writes"].append(f"add {body['pk']}")
            return httpx.Response(204)
        return httpx.Response(404)

    return db, lambda base, verify: httpx.Client(base_url=base, transport=httpx.MockTransport(handler))


@pytest.mark.req("V1-AUTH-01")
def test_configuring_an_existing_authentik_makes_the_hubs_sign_in_and_running_it_again_changes_nothing():
    db, client = _authentik_server()
    with ak.Authentik("https://auth.example.org", "good-token", client=client) as api:
        first = api.configure("hub.example.org", "artisanhub", "client-secret")
        assert first == ["group hub-admins", "group hub-users", "create provider", "create application"]
        writes = len(db["writes"])
        assert api.configure("hub.example.org", "artisanhub", "client-secret") == []
        assert len(db["writes"]) == writes
        assert api.configure("hub.other.example.org", "artisanhub", "client-secret") == [
            "update provider: redirect_uris"
        ]
    provider = db["providers"][0]
    assert provider["authorization_flow"] == "flow-authz" and provider["invalidation_flow"] == "flow-inval"
    assert provider["client_type"] == "confidential" and provider["signing_key"] == "key-1"
    assert sorted(provider["property_mappings"]) == sorted(f"map-{s}" for s in ak.SCOPES)
    assert provider["grant_types"] == ["authorization_code", "refresh_token"]
    assert db["apps"][0]["slug"] == "artisanhub" and db["apps"][0]["provider"] == provider["pk"]


@pytest.mark.req("V1-AUTH-01")
def test_a_refused_token_is_a_catalogue_error():
    def refuse(request):
        return httpx.Response(403, json={"detail": "You do not have permission"})

    client = lambda base, verify: httpx.Client(base_url=base, transport=httpx.MockTransport(refuse))  # noqa: E731
    with ak.Authentik("https://auth.example.org", "weak", client=client) as api:
        with pytest.raises(InstallerError) as excinfo:
            api.configure("hub.example.org", "artisanhub", "s")
    assert excinfo.value.code == "AUTH_TOKEN_REFUSED"


def _discovery(issuer_url, status=200):
    def handler(request):
        assert request.url.path.endswith("/.well-known/openid-configuration")
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(
            200, json={"issuer": issuer_url, "authorization_endpoint": issuer_url + "authorize/"}
        )

    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


@pytest.mark.req("V1-AUTH-01")
def test_the_connect_step_configures_authentik_and_checks_its_discovery_document(tmp_path, monkeypatch):
    installer, *_ = make_installer(tmp_path)
    view = _answer(installer, auth=ComponentChoice(choice="have", method="token"))
    assert [s["id"] for s in view["steps"]] == ["auth.connect", "auth.signin", "backup.setup"]
    db, client = _authentik_server()
    original = installer._ctx

    def ctx(state=None, step_id=None):
        made = original(state, step_id)
        made.authentik = lambda base, token: ak.Authentik(base, token, client=client)
        made.http = _discovery("https://auth.example.org/application/o/artisanhub/")
        return made

    monkeypatch.setattr(installer, "_ctx", ctx)
    values = {"url": "https://auth.example.org/", "token": "good-token"}
    result = _step(installer.verify_step("auth.connect", values), "auth.connect")["result"]
    assert result["status"] == "passed", result
    secret = installer.store.load_secrets().get(comp.AUTH_CLIENT_SECRET)
    assert db["providers"][0]["client_secret"] == secret
    assert "good-token" not in json.dumps(installer.store.load_secrets().to_dict())
    # Again: same secret, nothing changed in Authentik.
    writes = list(db["writes"])
    installer.verify_step("auth.connect", values)
    assert installer.store.load_secrets().get(comp.AUTH_CLIENT_SECRET) == secret and db["writes"] == writes
    plan = installer.start_apply(background=False)["plan"]
    assert plan["components"]["auth"] == {
        "mode": "connect",
        "url": "https://auth.example.org",
        "secret_refs": {"client_secret": comp.AUTH_CLIENT_SECRET},
        "options": {"issuer": "https://auth.example.org/application/o/artisanhub/"},
    }
    assert "auth" not in plan["hostnames"]


# V1-AUTH-03: the blueprint


@pytest.mark.req("V1-AUTH-03")
def test_the_blueprint_matches_the_golden_file():
    from manager import blueprint

    check_golden(
        "auth/blueprint.yaml", blueprint.render("golden-ak", "hub.example.org", "artisanhub", "SECRET")
    )


@pytest.mark.req("V1-AUTH-03")
def test_the_blueprint_is_a_download_carrying_the_hubs_one_client_secret(tmp_path, monkeypatch):
    installer, *_ = make_installer(tmp_path)
    view = _answer(installer, auth=ComponentChoice(choice="have", method="blueprint"))
    step = _step(view, "auth.blueprint")
    assert step["act"]["download"] == "auth-blueprint"
    client = signed_in(create_app(installer.settings, installer))
    first = client.get("/api/v1/install/auth-blueprint")
    assert first.status_code == 200 and "attachment" in first.headers["content-disposition"]
    secret = installer.store.load_secrets().get(comp.AUTH_CLIENT_SECRET)
    assert f"client_secret: {secret}" in first.text
    assert client.get("/api/v1/install/auth-blueprint").text == first.text
    assert secret not in json.dumps(client.get("/api/v1/install/state").json())

    original = installer._ctx
    issuer_url = "https://auth.example.org/application/o/artisanhub/"

    def ctx(state=None, step_id=None, status=200):
        made = original(state, step_id)
        made.http = _discovery(issuer_url, ctx.status)
        return made

    ctx.status = 404
    monkeypatch.setattr(installer, "_ctx", ctx)
    result = _step(
        installer.verify_step("auth.blueprint", {"url": "https://auth.example.org"}), "auth.blueprint"
    )
    assert result["result"]["error"]["code"] == "AUTH_NOT_SET_UP"
    ctx.status = 200
    result = _step(
        installer.verify_step("auth.blueprint", {"url": "https://auth.example.org"}), "auth.blueprint"
    )
    assert result["result"]["status"] == "passed"


# V1-AUTH-02: someone signs in


@pytest.mark.req("V1-AUTH-02")
def test_the_sign_in_check_passes_once_the_hub_has_an_owner_who_signed_in(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _answer(installer)
    view = installer.start_apply(background=False)
    assert view["pending"]["later"] == ["auth.signin", "backup.setup"]
    result = _step(installer.verify_step("auth.signin", {}), "auth.signin")["result"]
    assert result["error"]["code"] == "AUTH_NOT_SIGNED_IN"
    hub.members = [{"name": "Test Owner", "role": "owner"}]
    view = installer.verify_step("auth.signin", {})
    assert _step(view, "auth.signin")["result"]["detail"] == "Test Owner signed in as the hub's owner"
    assert view["pending"]["later"] == ["backup.setup"]


# V1-AUTH-06: the owner chooses akadmin's password on Authentik's own page


@pytest.mark.req("V1-AUTH-06")
def test_the_password_flow_is_made_once_and_the_default_brand_recovers_with_it():
    db, client = _authentik_server()
    with ak.Authentik("http://authentik:9000", "good-token", client=client) as api:
        first = api.ensure_password_flow()
        assert first == [
            "create prompt password",
            "create prompt password_repeat",
            "create prompt stage",
            "create user write stage",
            "create user login stage",
            "create password flow",
            "create password flow binding 0",
            "create password flow binding 1",
            "create password flow binding 2",
            "update brand: flow_recovery",
        ]
        writes = list(db["writes"])
        assert api.ensure_password_flow() == []
        assert db["writes"] == writes
    flow = next(f for f in db["flows"] if f["slug"] == ak.PASSWORD_FLOW)
    assert flow["designation"] == "recovery" and flow["authentication"] == "none"
    prompt = db["prompt_stages"][0]
    assert prompt["validation_policies"] == ["pol-default"]
    assert [p["field_key"] for p in db["prompts"]] == ["password", "password_repeat"]
    assert prompt["fields"] == [p["pk"] for p in db["prompts"]]
    assert db["write_stages"][0]["user_creation_mode"] == "never_create"
    bound = sorted((b["order"], b["stage"], b["target"]) for b in db["bindings"])
    assert bound == [
        (0, prompt["pk"], flow["pk"]),
        (1, db["write_stages"][0]["pk"], flow["pk"]),
        (2, db["login_stages"][0]["pk"], flow["pk"]),
    ]
    assert db["brands"][0]["flow_recovery"] == flow["pk"]


@pytest.mark.req("V1-AUTH-06")
def test_without_authentiks_default_password_policy_the_flow_brings_an_equivalent_one():
    db, client = _authentik_server()
    db["policies"] = []
    with ak.Authentik("http://authentik:9000", "good-token", client=client) as api:
        assert api.ensure_password_flow()[0] == "create password policy"
        assert api.ensure_password_flow() == []
    policy = db["policies"][0]
    assert policy["name"] == ak.OWN_PASSWORD_POLICY and policy["length_min"] == 8 and policy["check_zxcvbn"]
    assert db["prompt_stages"][0]["validation_policies"] == [policy["pk"]]


@pytest.mark.req("V1-AUTH-06")
def test_the_password_link_is_on_authentiks_public_name_and_short_lived():
    db, client = _authentik_server()
    with ak.Authentik("http://authentik:9000", "good-token", client=client) as api:
        api.ensure_password_flow()
        link = api.password_link("akadmin", "https://auth.workshop.lan")
    assert link == f"https://auth.workshop.lan/if/flow/{ak.PASSWORD_FLOW}/?flow_token=one-time-abc"
    assert db["recoveries"] == [{"token_duration": "minutes=30"}]


def _all_files(root):
    return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.req("V1-AUTH-06")
def test_a_managed_authentik_gets_the_password_flow_and_the_owner_a_link_the_installer_keeps_nowhere(
    tmp_path, caplog
):
    fake = FakeAuthentik()
    installer, *_ = make_installer(tmp_path, auth=fake)
    _answer(installer)
    client = signed_in(create_app(installer.settings, installer))
    refused = client.post("/api/v1/install/auth/password-link")
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "AUTH_LINK_NOT_YET"
    view = installer.start_apply(background=False)
    assert fake.password_flow
    step = _step(view, "auth.signin")
    assert "initial setup" not in step["explain"]
    assert step["explain"].startswith("First choose the administrator's password.")
    assert step["act"]["link"] == "https://auth.workshop.lan/"
    assert step["action"] == {
        "id": "auth-password-link",
        "label": "Choose the administrator's password",
        "path": "auth/password-link",
        "note": "Forgot the password later? Use the same button again.",
    }
    caplog.set_level("DEBUG")
    for n in (1, 2):
        answer = client.post("/api/v1/install/auth/password-link")
        assert answer.status_code == 200
        body = answer.json()
        assert body == {
            "link": f"https://auth.workshop.lan/if/flow/artisanhub-set-password/?flow_token=fake-one-time-{n}-akadmin",
            "expires_in_minutes": 30,
        }
        token = f"fake-one-time-{n}"
        assert not [
            p for p, data in _all_files(installer.settings.data_dir).items() if token.encode() in data
        ]
        assert token not in caplog.text
    assert "fake-one-time" not in json.dumps(client.get("/api/v1/install/state").json())
    # Running the apply again changes nothing in Authentik.
    assert fake.ensure_password_flow() == []


@pytest.mark.req("V1-AUTH-06")
def test_an_adopted_authentik_gets_no_password_flow_and_no_link(tmp_path, monkeypatch):
    fake = FakeAuthentik()
    installer, *_ = make_installer(tmp_path, auth=fake)
    _answer(installer, auth=ComponentChoice(choice="have", method="token"))
    db, client = _authentik_server()
    original = installer._ctx

    def ctx(state=None, step_id=None):
        made = original(state, step_id)
        made.authentik = lambda base, token: ak.Authentik(base, token, client=client)
        made.http = _discovery("https://auth.example.org/application/o/artisanhub/")
        return made

    monkeypatch.setattr(installer, "_ctx", ctx)
    values = {"url": "https://auth.example.org/", "token": "good-token"}
    assert (
        _step(installer.verify_step("auth.connect", values), "auth.connect")["result"]["status"] == "passed"
    )
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done"
    assert not fake.password_flow and db["flows"][-1]["slug"] != ak.PASSWORD_FLOW
    step = _step(view, "auth.signin")
    assert step["action"] is None and step["act"]["link"] is None
    assert step["explain"] == (
        "Open the hub and sign in with an Authentik account in the hub-admins group. The first such person "
        "to sign in becomes the hub's owner."
    )
    answer = signed_in(create_app(installer.settings, installer)).post("/api/v1/install/auth/password-link")
    assert answer.status_code == 400
    assert answer.json()["error"]["code"] == "AUTH_LINK_NOT_MANAGED"
    assert fake.links == 0

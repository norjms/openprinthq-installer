"""Authentik for the hub's sign-in: not skippable (V1-AUTH-05), set up through its API idempotently
(V1-AUTH-01), from a blueprint (V1-AUTH-03), run by the installer (V1-AUTH-04), and checked by a person
signing in (V1-AUTH-02). Unit level; the e2e suite signs in for real."""

import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from manager import authentik as ak
from manager import components as comp
from manager import tls
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from manager.main import create_app
from manager.plan import Farm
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
    # The administrator's password is the owner's to choose in Authentik's initial setup.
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
        "writes": [],
    }

    def match(items, params):
        return [i for i in items if all(str(i.get(k)) == v for k, v in params.items() if k in i)]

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
        }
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
            return httpx.Response(200, json={"pk": path.rstrip("/").rsplit("/", 1)[-1], **body})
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
    client = TestClient(create_app(installer.settings, installer))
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

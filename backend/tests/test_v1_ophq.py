"""OpenPrintHQ, installed as the farm (decisions 121 to 127, beta change request B6)."""

import re

import httpx
import pytest

from manager import backups, ophq, proxyconf
from manager import components as comp
from manager import interview as iv
from manager.apply.runner import run_apply
from manager.driver.base import COMPONENT_LABEL
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from manager.plan import Farm, Mode
from manager.steps.base import StepContext, evaluate_step
from tests.support.v1 import FakeAuthentik, FakeNPMplus, make_installer


class FakeControlPlane:
    """OpenPrintHQ's control-plane as the manager uses it: ready, the owner's claim, the instance, a key."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.owner: str | None = None
        self.keys = 0

    def client(self, base_url: str, gateway: str, email: str) -> "FakeControlPlane":
        self.calls.append((base_url, gateway, email))
        return self

    def ready(self) -> None:
        pass

    def claim_owner(self) -> bool:
        if self.owner is None:
            self.owner = self.calls[-1][2]
            return True
        return False

    def instance(self) -> dict:
        return {"status": "running"}

    def mint_key(self) -> str:
        self.keys += 1
        return f"ophqk_fake_key_{self.keys}"


def _answers(ophq_choice="need", auth="need", proxy="need", hostname=None):
    return {
        "database": ComponentChoice(choice="need"),
        "auth": ComponentChoice(choice=auth, method="token" if auth == "have" else None),
        "proxy": ComponentChoice(choice=proxy),
        "spoolman": ComponentChoice(choice="need"),
        "openprinthq": ComponentChoice(choice=ophq_choice, hostname=hostname),
    }


def _ready(installer, answers=None, farm=Farm.OPENPRINTHQ, away=False, hub="beta-hub.example.test"):
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(farm, "Farm workshop")
    installer.answer_access(away, hub)
    return installer.answer_components(answers if answers is not None else _answers())


def _install(tmp_path, **kw):
    control = FakeControlPlane()
    auth = FakeAuthentik()
    proxy = FakeNPMplus()
    installer, driver, hub, pg = make_installer(tmp_path, auth=auth, proxy=proxy)
    installer._apply_overrides["ophq_client"] = control.client
    _ready(installer, **kw)
    view = installer.start_apply(background=False)
    return installer, driver, hub, control, auth, proxy, view


# The interview


@pytest.mark.req("V1-OPHQ-01")
def test_openprinthq_is_a_question_only_when_it_is_the_farm(tmp_path):
    installer, *_ = make_installer(tmp_path)
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.LEGACY_FARM, "Shop")
    installer.answer_access(False, "hub.example.test")
    view = installer.view()
    assert "openprinthq" not in [q["name"] for q in view["components"]["questions"]]
    assert view["access"]["farm_url"] is None
    with pytest.raises(InstallerError) as raised:
        installer.answer_components(_answers())
    assert raised.value.code == "INTERVIEW_ANSWER_INVALID"

    installer.go_back(iv.Stage.FARM)
    installer.answer_farm(Farm.OPENPRINTHQ, "Shop")
    installer.answer_access(False, "hub.example.test")
    questions = {q["name"]: q for q in installer.view()["components"]["questions"]}
    assert questions["openprinthq"]["choices"] == ["have", "need"], "the farm is never skipped"
    assert "can install ArtisanHub Farm" in installer.view()["farm"]["descriptions"]["openprinthq"]
    assert installer.view()["access"]["farm_url"] == "https://hub.example.test/apps/farm"


@pytest.mark.req("V1-OPHQ-01")
def test_left_unanswered_openprinthq_is_one_the_user_runs_and_is_not_installed(tmp_path):
    installer, *_ = make_installer(tmp_path)
    answers = _answers()
    del answers["openprinthq"]
    view = _ready(installer, answers)
    assert view["components"]["answers"]["openprinthq"]["choice"] == "have"
    assert "openprinthq" not in view["access"]["hostnames"]
    assert "openprinthq.printers" not in [s["id"] for s in view["steps"]]


@pytest.mark.req("V1-OPHQ-01")
def test_the_farm_is_served_at_apps_farm_of_the_hubs_name_with_no_name_of_its_own(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = _ready(installer)
    assert view["access"]["farm_url"] == "https://beta-hub.example.test/apps/farm"
    assert view["access"]["hostnames"] == {"hub": "beta-hub.example.test"}
    assert "hostname" not in (view["components"]["answers"]["openprinthq"] or {}) or not view["components"][
        "answers"
    ]["openprinthq"].get("hostname")


@pytest.mark.req("V1-OPHQ-01")
def test_installing_openprinthq_needs_the_authentik_the_installer_runs(tmp_path):
    installer, *_ = make_installer(tmp_path)
    with pytest.raises(InstallerError) as raised:
        _ready(installer, _answers(auth="have"))
    assert raised.value.code == "OPHQ_NEEDS_MANAGED_AUTH"
    installer2, *_ = make_installer(tmp_path / "two")
    with pytest.raises(InstallerError) as raised:
        _ready(installer2, _answers(hostname="farm.example.test"))
    assert raised.value.code == "INTERVIEW_ANSWER_INVALID", "the farm has no name of its own"


@pytest.mark.req("V1-OPHQ-01")
def test_changing_the_farm_drops_the_openprinthq_answer(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _ready(installer)
    installer.go_back(iv.Stage.FARM)
    view = installer.answer_farm(Farm.LEGACY_FARM, "Shop")
    assert "openprinthq" not in view["components"]["answers"]


# Apply


@pytest.mark.req("V1-OPHQ-02")
def test_installed_openprinthq_is_pinned_runs_without_the_socket_and_publishes_nothing(tmp_path):
    installer, driver, hub, control, auth, proxy, view = _install(tmp_path)
    assert view["apply"]["state"] == "done", view["apply"]
    ours = [
        c.spec
        for c in driver.containers.values()
        if c.spec.label_dict().get(COMPONENT_LABEL) == "openprinthq"
    ]
    names = sorted(s.aliases[0] for s in ours)
    assert names == sorted(
        [
            "openprinthq-db",
            "openprinthq-slicer",
            "openprinthq-engine",
            "openprinthq-go2rtc",
            "openprinthq-control-plane",
            "openprinthq-web",
            "openprinthq-router",
        ]
    )
    for spec in ours:
        assert not spec.ports, f"{spec.name} publishes {spec.ports}"
        assert all("docker.sock" not in m.target for m in spec.mounts), spec.name
        assert "/var/run/docker.sock" not in str(spec.mounts)
    by = {s.aliases[0]: s for s in ours}
    for third_party in ("openprinthq-engine", "openprinthq-slicer", "openprinthq-go2rtc", "openprinthq-db"):
        assert "@sha256:" in by[third_party].image, third_party
    cp = by["openprinthq-control-plane"].env_dict()
    assert cp["OPHQ_ENGINE_URL"] == "http://openprinthq-engine:8000", "single-tenant mode"
    assert cp["OPHQ_SPOOLMAN_URL"] == "http://spoolman:8000", "one Spoolman for the hub and the farm"
    assert cp["OPHQ_PUBLIC_URL"] == "https://beta-hub.example.test/apps/farm"
    assert cp["OPHQ_GATEWAY_SECRET"] == by["openprinthq-router"].env_dict()["OPHQ_GATEWAY_SECRET"]
    assert by["openprinthq-engine"].env_dict()["DATABASE_URL"].endswith("@openprinthq-db:5432/ophq_engine")
    # The router's configuration and the engine's database script were put in place first.
    assert any(v.endswith("-openprinthq-router") for v in driver.volumes)
    assert any(v.endswith("-openprinthq-db-init") for v in driver.volumes)
    assert not any(n.endswith("-seed") for n in driver.containers), "seed containers are removed"


@pytest.mark.req("V1-OPHQ-02")
def test_a_skipped_spoolman_leaves_openprinthq_on_its_own_inventory(tmp_path):
    answers = _answers()
    answers["spoolman"] = ComponentChoice(choice="skip")
    installer, driver, *_ = _install(tmp_path, answers=answers)
    cp = next(
        c.spec for c in driver.containers.values() if c.spec.name.endswith("-openprinthq-control-plane")
    )
    assert "OPHQ_SPOOLMAN_URL" not in cp.env_dict()


@pytest.mark.req("V1-OPHQ-03")
def test_authentik_gets_openprinthqs_forward_auth_and_akadmin_owns_it(tmp_path):
    *_, auth, _, view = _install(tmp_path)
    assert view["apply"]["state"] == "done"
    assert auth.forward_auth["artisanhub-farm"] == {
        "name": "ArtisanHub Farm",
        "slug": "artisanhub-farm",
        "external_host": "https://beta-hub.example.test",
        "authentik_host": "https://beta-hub.example.test/apps/auth",
        "launch_url": "https://beta-hub.example.test/apps/farm/",
    }
    assert "akadmin" in auth.groups["openprinthq-owners"]
    assert "openprinthq-users" in auth.groups


@pytest.mark.req("V1-OPHQ-03")
def test_the_router_sends_people_through_forward_auth_and_judges_keys_alone(tmp_path):
    installer, *_ = _install(tmp_path)
    text = ophq.router_template(installer.load().plan)
    # The gateway secret is the only thing nginx fills in, from the router's environment.
    assert set(re.findall(r"\$\{[^}]*\}", text)) == {"${OPHQ_GATEWAY_SECRET}"}
    assert "auth_request /outpost.goauthentik.io/auth/nginx;" in text
    outpost_block = text.split("    location /outpost.goauthentik.io {")[1].split("\n    }\n")[0]
    assert "internal;" in outpost_block, "the proxy sends people's outpost requests to Authentik"
    assert "return 302 /outpost.goauthentik.io/start?rd=https://$host$request_uri;" in text
    ping = text.split("    location = /apps/farm/__outpost_ping {")[1].split("\n    }\n")[0]
    assert "rewrite ^ /outpost.goauthentik.io/ping break;" in ping
    assert "set $authentik http://authentik-server:9000;" in text
    assert '"~*^Bearer ophqk_" 1;' in text and '"~^ophqk_" 1;' in text
    key_block = text.split("location /__ophq_key/ {")[1].split("\n    }\n")[0]
    assert "internal;" in key_block and "auth_request" not in key_block
    # "break" ends the rewrite directives, so the upstream has to be set before it.
    assert key_block.index("set $ophq_control_key") < key_block.index("rewrite ^/__ophq_key")
    assert 'proxy_set_header X-authentik-email "";' in key_block
    assert 'proxy_set_header X-ophq-gateway "";' in key_block, "no gateway secret beside a key"
    ui_block = text.split("    location /apps/farm/ {")[1].split("\n    }\n")[0]
    assert "auth_request" in ui_block and "proxy_set_header X-authentik-email $ak_email;" in ui_block
    assert "rewrite" not in ui_block, "the web app is built for /apps/farm and gets the path whole"
    assert "location /apps/farm/api/internal/ {\n        return 404;" in text
    # The control-plane gets requests without /apps/farm, set before the rewrite as above.
    api_block = text.split("    location /apps/farm/api/ {")[1].split("\n    }\n")[0]
    assert "rewrite ^/apps/farm(/.*)$ /__ophq_key$1 last;" in api_block
    assert api_block.index("set $ophq_control ") < api_block.index("rewrite ^/apps/farm(/.*)$ $1 break;")
    ph_block = text.split("    location /apps/farm/printhost/ {")[1].split("\n    }\n")[0]
    assert "rewrite ^/apps/farm(/.*)$ $1 break;" in ph_block and "auth_request" not in ph_block
    assert "location = /apps/farm {\n        return 301 /apps/farm/;" in text
    assert text.rstrip().endswith("location / {\n        return 404;\n    }\n}"), "the rest is the hub's"


def test_the_router_template_is_refused_without_the_managed_authentik(tmp_path):
    installer, *_ = _install(tmp_path)
    plan = installer.load().plan
    changed = plan.model_copy(
        update={
            "components": {
                **plan.components,
                "auth": plan.components["auth"].model_copy(
                    update={"mode": Mode.CONNECT, "url": "https://a.example.test"}
                ),
            }
        }
    )
    with pytest.raises(InstallerError) as raised:
        ophq.router_template(changed)
    assert raised.value.code == "OPHQ_NEEDS_MANAGED_AUTH"


@pytest.mark.req("V1-OPHQ-04")
def test_the_owner_is_made_first_and_the_hub_connects_to_openprinthq_as_its_farm(tmp_path):
    installer, driver, hub, control, *_, view = _install(tmp_path)
    assert view["apply"]["state"] == "done"
    base, gateway, email = control.calls[0]
    assert base == "http://openprinthq-control-plane:8080"
    assert email == "admin@beta-hub.example.test", "akadmin's address"
    assert control.owner == email
    assert hub.connections["openprinthq"] == {
        "url": "http://openprinthq-router:80/apps/farm",
        "public_url": "https://beta-hub.example.test/apps/farm",
        "use_as_farm": True,
    }
    assert hub.connection_secrets["openprinthq"] == {"api_key": "ophqk_fake_key_1"}
    secrets = installer.store.load_secrets()
    assert secrets.get(comp.OPHQ_API_KEY) == "ophqk_fake_key_1"
    assert view["secrets"].get(comp.OPHQ_API_KEY) is True, "the view says it is set, never its value"


@pytest.mark.req("V1-OPHQ-04")
def test_applying_again_keeps_the_owner_and_the_key(tmp_path):
    installer, driver, hub, control, *_ = _install(tmp_path)
    journal = run_apply(installer.load().plan, installer.apply_env(), None)
    assert journal["state"] == "done", journal
    assert control.keys == 1, "the hub's key is minted once"
    assert control.owner == "admin@beta-hub.example.test"


# After installing


@pytest.mark.req("V1-OPHQ-05")
def test_the_printers_step_passes_once_openprinthq_reports_a_printer(tmp_path):
    installer, *_rest, view = _install(tmp_path)
    step = next(s for s in view["steps"] if s["id"] == "openprinthq.printers")
    assert step["after_apply"] is True
    assert "https://beta-hub.example.test/apps/farm/app/printers/add" in str(step)
    printers: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/apps/farm/api/engine/api/v1/printers/"
        assert request.headers["authorization"] == "Bearer ophqk_fake_key_1"
        return httpx.Response(200, json=printers)

    state = installer.load()
    ctx = StepContext(
        data_dir=installer.settings.data_dir,
        secrets=installer.store.load_secrets(),
        http=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
        plan=state.plan,
    )
    result = evaluate_step("openprinthq.printers", {}, ctx)
    assert not result.ok and result.error_code == "OPHQ_NO_PRINTERS"
    printers.append({"id": 1, "name": "H2D"})
    result = evaluate_step("openprinthq.printers", {}, ctx)
    assert result.ok and "H2D" in result.detail


# The proxy


@pytest.mark.req("V1-OPHQ-06")
def test_the_managed_proxy_sends_the_farms_paths_of_the_hubs_name_to_its_router(tmp_path):
    *_, proxy, view = _install(tmp_path)
    assert view["apply"]["state"] == "done"
    routed = {tuple(h["names"]): h["body"] for h in proxy.hosts.values()}
    assert set(routed) == {("beta-hub.example.test",)}, "one name for everything (decision 133)"
    assert routed[("beta-hub.example.test",)]["locations"] == [
        ("/apps/auth", "authentik-server", 9000),
        ("/apps/farm", "openprinthq-router", 80),
        # Authentik serves its outpost at the root of the name, whatever its own path.
        ("/outpost.goauthentik.io", "authentik-server", 9000),
    ]


@pytest.mark.req("V1-OPHQ-06")
def test_an_existing_proxy_gets_openprinthq_in_its_configuration(tmp_path):
    installer, *_ = make_installer(tmp_path)
    answers = _answers(proxy="have")
    answers["proxy"] = ComponentChoice(choice="have", ophq_port=9088)
    _ready(installer, answers)
    plan = iv.build_plan(installer.load())
    assert plan.components["proxy"].options["ophq_port"] == "9088"
    assert [(name, path) for name, _, path, _ in proxyconf.apps(plan)] == [
        ("artisanhub-auth", "/apps/auth"),
        ("artisanhub-farm", "/apps/farm"),
        ("artisanhub-outpost", "/outpost.goauthentik.io"),
    ]
    assert proxyconf.farm_upstream(plan) == "http://127.0.0.1:9088"
    npm = proxyconf.render("npm", plan)
    assert "ArtisanHub Farm, the print farm: Location `/apps/farm`" in npm
    assert "Location `/apps/auth`" in npm and "Location `/outpost.goauthentik.io`" in npm
    caddy = proxyconf.render("caddy", plan)
    assert "\treverse_proxy /apps/farm* http://127.0.0.1:9088\n" in caddy
    nginx = proxyconf.render("nginx", plan)
    assert nginx.count("location /apps/farm {") == 1 and nginx.count("location /apps/auth {") == 1
    assert nginx.count("server_name ") == 2, "one name, its http and https servers"
    traefik = proxyconf.render("traefik", plan)
    assert "Host(`beta-hub.example.test`) && PathPrefix(`/apps/farm`)" in traefik
    router = next(s for s in comp.CATALOGUE["openprinthq"].services if s.name == comp.OPHQ_ROUTER_HOST)
    assert router.ports(plan) == ((9088, 80),)


# Backups


@pytest.mark.req("V1-OPHQ-07")
def test_backups_hold_openprinthqs_databases_and_the_full_tier_its_files(tmp_path):
    installer, *_ = _install(tmp_path)
    plan = installer.load().plan
    names = [i.name for i in backups.items(plan, "databases")]
    assert "data/openprinthq.pgdump" in names and "data/openprinthq-engine.pgdump" in names
    assert "data/openprinthq-engine-data.tar" not in names
    full = [i.name for i in backups.items(plan, "full")]
    assert "data/openprinthq-engine-data.tar" in full
    target = backups.pg_target(plan, installer.store.load_secrets(), backups.OPHQ_ENGINE)
    assert (target.host, target.database, target.user) == ("openprinthq-db", "ophq_engine", "ophq")

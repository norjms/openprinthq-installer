"""The model library (round 34): gyroidhub, installed with every installation, under the hub's name at
/apps/models, signed in through Authelia, over the hub's library read-only (V2-MODELS). Fakes only."""

import pytest

from manager import authelia, backups, caddy, proxyconf
from manager import components as comp
from manager import interview as iv
from manager.driver.base import COMPONENT_LABEL
from manager.interview import ComponentChoice
from manager.plan import Farm
from tests.support.v1 import FakeLldap, make_installer

NEED = ComponentChoice(choice="need")
HUB = "hub.workshop.lan"


def _answers(proxy=NEED):
    return {"database": NEED, "proxy": proxy, "spoolman": NEED}


def _ready(installer, answers=None):
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.LEGACY_FARM, "Model workshop")
    installer.answer_access(False, HUB)
    return installer.answer_components(answers or _answers())


def _install(tmp_path, answers=None):
    installer, driver, *_ = make_installer(tmp_path, auth=FakeLldap())
    _ready(installer, answers)
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    return installer, driver


def _spec(driver, component):
    found = [
        c.spec for c in driver.containers.values() if c.spec.label_dict().get(COMPONENT_LABEL) == component
    ]
    assert len(found) == 1, found
    return found[0]


@pytest.mark.req("V2-MODELS-01")
def test_every_installation_has_the_model_library_and_it_is_never_a_question(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = _ready(installer)
    assert "models" not in [q["name"] for q in view["components"]["questions"]]
    plan = iv.build_plan(installer.load())
    assert plan.components["models"].mode.value == "managed"
    assert "models" in comp.ALWAYS_MANAGED
    assert view["access"]["models_url"] == f"https://{HUB}/apps/models/"


@pytest.mark.req("V2-MODELS-02")
def test_it_runs_the_pinned_image_at_its_path_reading_the_hubs_library_without_writing_to_it(tmp_path):
    installer, driver = _install(tmp_path)
    spec = _spec(driver, "models")
    assert spec.image == comp.GYROIDHUB_IMAGE and "@sha256:" in spec.image
    assert spec.image.startswith("ghcr.io/norjms/gyroidhub:")
    assert spec.aliases[0] == comp.MODELS_HOST and spec.ports == ()
    mounts = {m.target: m for m in spec.mounts}
    library = mounts[comp.MODELS_LIBRARY]
    assert library.read_only is True and library.volume.endswith("-hub-library")
    hub_volumes = {
        m.volume
        for c in driver.containers.values()
        if c.spec.label_dict().get(COMPONENT_LABEL) == "hub"
        for m in c.spec.mounts
        if m.target == "/srv/library"
    }
    assert hub_volumes == {library.volume}
    assert mounts["/app/data"].read_only is False and mounts["/app/data"].volume.endswith("-models-data")
    env = spec.env_dict()
    assert env["AHI_BASE_PATH"] == "/apps/models" and env["AHI_SSO"] == "1"
    # The hub links to it, from its menu and from each model.
    hub_env = next(
        c.spec.env_dict() for c in driver.containers.values() if c.spec.aliases[0] == comp.HUB_HOST
    )
    assert hub_env["HUB_MODELS_URL"] == f"https://{HUB}/apps/models/"
    assert env["LIBRARY_PATH"] == comp.MODELS_LIBRARY
    # Started after the hub, which makes the library.
    started = [n for op, n in driver.calls if op == "start" and n in driver.containers]
    labels = [driver.containers[n].spec.label_dict()[COMPONENT_LABEL] for n in started]
    assert labels.index("models") > labels.index("hub")


@pytest.mark.req("V2-MODELS-03")
def test_it_signs_people_in_through_authelia_with_a_client_of_its_own(tmp_path):
    installer, driver = _install(tmp_path)
    env = _spec(driver, "models").env_dict()
    assert env["AHI_SETTING_OIDC_ENABLED"] == "true"
    assert env["AHI_SETTING_OIDC_ISSUER_URL"] == f"https://{HUB}/authelia"
    assert env["AHI_SETTING_OIDC_CLIENT_ID"] == comp.MODELS_OIDC_CLIENT_ID
    assert env["AHI_SETTING_OIDC_REDIRECT_URI"] == f"https://{HUB}/apps/models/api/auth/oidc/callback"
    assert env["AHI_SETTING_OIDC_ADMIN_GROUP"] == authelia.ADMIN_GROUP
    assert env["AHI_SETTING_OIDC_DEFAULT_ROLE"] == "viewer"
    # No accounts of its own: nobody registers there, and nothing shows without signing in.
    assert env["AHI_SETTING_OPEN_REGISTRATION"] == "false"
    assert env["AHI_SETTING_REQUIRE_LOGIN_TO_VIEW"] == "true"
    secret = installer.store.load_secrets().get(comp.MODELS_CLIENT_SECRET)
    assert env["AHI_SETTING_OIDC_CLIENT_SECRET"] == secret and len(secret) >= 32
    assert secret != installer.store.load_secrets().get(comp.AUTH_CLIENT_SECRET)
    # The installation's own authority, trusted for a hub used at home (as the hub does).
    assert env["AHI_CA_PEM"].startswith("-----BEGIN CERTIFICATE-----")
    plan = installer.load().plan
    config = authelia.configuration(plan, installer.store.load_secrets())
    client = f'client_id: "{comp.MODELS_OIDC_CLIENT_ID}"'
    assert client in config
    assert f'redirect_uris: ["https://{HUB}/apps/models/api/auth/oidc/callback"]' in config
    assert secret not in config  # only its digest
    models = config.split(client, 1)[1]
    assert "token_endpoint_auth_method: client_secret_basic" in models


@pytest.mark.req("V2-MODELS-02")
def test_the_proxy_sends_its_path_to_it_whole(tmp_path):
    installer, _ = _install(tmp_path)
    plan = installer.load().plan
    assert (comp.MODELS_PATH, comp.MODELS_HOST, comp.MODELS_PORT) in comp.app_paths(plan)
    assert comp.MODELS_PATH not in comp.guarded_paths(plan)  # it asks Authelia itself, by OIDC
    text = caddy.caddyfile(plan, installer.store.load_secrets())
    assert "@apps_models path /apps/models /apps/models/*" in text
    assert f"reverse_proxy {comp.MODELS_HOST}:{comp.MODELS_PORT}" in text


@pytest.mark.req("V2-MODELS-02")
def test_an_existing_proxy_gets_it_in_its_configuration_on_a_host_port(tmp_path):
    installer, *_ = make_installer(tmp_path)
    answers = _answers(proxy=ComponentChoice(choice="have"))
    _ready(installer, answers)
    plan = iv.build_plan(installer.load())
    assert ("artisanhub-models", "/apps/models") in [(n, p) for n, _, p, _ in proxyconf.apps(plan)]
    assert proxyconf.models_upstream(plan) == f"http://127.0.0.1:{comp.DEFAULT_MODELS_HOST_PORT}"
    for kind in ("caddy", "nginx", "traefik", "npm"):
        assert "/apps/models" in proxyconf.render(kind, plan)


@pytest.mark.req("V2-MODELS-04")
def test_a_full_backup_keeps_its_data_and_the_models_stay_the_hubs(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _ready(installer)
    plan = iv.build_plan(installer.load())
    names = [i.name for i in backups.items(plan, "full")]
    assert "data/models-data.tar" in names
    assert "data/models-data.tar" not in [i.name for i in backups.items(plan, "databases")]
    # The models themselves are the hub's library, kept when the library is asked for.
    assert [i.name for i in backups.items(plan, "full", True)][-1] == "data/hub-library.tar"


@pytest.mark.req("V2-MODELS-02")
def test_apply_waits_for_it_and_says_so_when_it_does_not_answer(tmp_path):
    installer, *_ = make_installer(tmp_path, auth=FakeLldap())
    _ready(installer)
    asked = []

    def http_get(url):
        asked.append(url)
        return 503 if "/apps/models/" in url else 200

    installer._apply_overrides.update(http_get=http_get, wait_seconds=0)  # noqa: SLF001
    view = installer.start_apply(background=False)
    phases = {p["id"]: p for p in view["apply"]["phases"]}
    assert phases["models"]["status"] == "failed"
    assert view["apply"]["error"]["code"] == "SERVICE_NOT_READY"
    assert "MODELS_UNREACHABLE" in view["apply"]["error"]["detail"]
    assert f"http://{comp.MODELS_HOST}:{comp.MODELS_PORT}/apps/models/healthz" in asked

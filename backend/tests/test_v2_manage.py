"""The installer under the hub's name, and its own port closed after the install (B45, V2-MANAGE). Fakes
only."""

import ipaddress
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from manager import authelia, caddy, manage
from manager import components as comp
from manager.main import create_app
from tests.support.v1 import FakeLldap, make_installer
from tests.test_v1_ophq import FakeControlPlane, _ready

AWAY = ("203.0.113.5", 40000)  # a browser elsewhere on the network


def _installed(tmp_path):
    installer, driver, *_ = make_installer(tmp_path, auth=FakeLldap())
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    _ready(installer)
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    return installer, driver


def _hub_admin(secret, groups="hub-admins,hub-users"):
    return {caddy.MANAGE_HEADER: secret, "Remote-User": "norjms", "Remote-Groups": groups}


@pytest.mark.req("V2-MANAGE-01")
def test_the_proxy_sends_manage_to_the_installer_after_authelia_lets_a_hub_admin_in(tmp_path):
    installer, driver = _installed(tmp_path)
    plan, secrets = installer.load().plan, installer.store.load_secrets()
    text = caddy.caddyfile(plan, secrets)
    block = text.split("@manage path /manage /manage/*", 1)[1].split("\n\thandle {", 1)[0]
    assert "forward_auth authelia:" in block
    assert f"reverse_proxy {comp.MANAGER_ALIAS}:{comp.MANAGER_PORT}" in block
    assert "header_up X-Ahi-Manage {env.AHI_MANAGE_SECRET}" in block
    secret = secrets.get(comp.MANAGE_PROXY_SECRET)
    assert len(secret) >= 32 and secret not in text  # the file in Caddy's volume holds no secret
    proxy = next(c.spec for c in driver.containers.values() if c.spec.aliases[0] == comp.CADDY_HOST)
    assert proxy.env_dict()["AHI_MANAGE_SECRET"] == secret
    config = authelia.configuration(plan, secrets)
    rule = config.split("^/manage([/?].*)?$", 1)[1].split("policy:", 1)[0]
    who = [line.strip() for line in rule.split("subject:", 1)[1].strip().splitlines()]
    assert who == ['- "group:hub-admins"', '- ["group:hub-owners", "group:hub-users"]']  # not hub-users alone
    assert installer.view()["manage_url"] == "https://beta-hub.example.test/manage/"


@pytest.mark.req("V2-MANAGE-02")
def test_through_the_hub_a_hub_admin_is_signed_in_and_nobody_else_is(tmp_path):
    installer, _ = _installed(tmp_path)
    secret = installer.store.load_secrets().get(comp.MANAGE_PROXY_SECRET)
    app = create_app(installer.settings, installer)
    away = TestClient(app, client=AWAY)
    ok = away.get("/manage/api/v1/install/state", headers=_hub_admin(secret))
    assert ok.status_code == 200 and ok.json()["stage"] == "summary"
    assert away.get("/manage/api/v1/auth/status", headers=_hub_admin(secret)).json() == {"signed_in": True}
    for headers in (
        _hub_admin("not-the-secret"),
        _hub_admin(secret, groups="hub-users"),
        {caddy.MANAGE_HEADER: secret, "Remote-Groups": "hub-admins"},  # no user
        {"Remote-User": "norjms", "Remote-Groups": "hub-admins"},  # not through the proxy
    ):
        refused = away.get("/manage/api/v1/install/state", headers=headers)
        assert refused.status_code == 403 and refused.json()["error"]["code"] == "INSTALLER_MOVED", headers


@pytest.mark.req("V2-MANAGE-03")
def test_after_the_install_the_own_port_answers_this_machine_only_until_opened(tmp_path):
    installer, _ = _installed(tmp_path)
    app = create_app(installer.settings, installer)
    away = TestClient(app, client=AWAY)
    refused = away.get("/manage/api/v1/install/state")
    assert refused.status_code == 403
    assert refused.json()["error"]["detail"] == "https://beta-hub.example.test/manage/"
    page = away.get("/manage/", follow_redirects=False)
    assert page.status_code == 403 and "https://beta-hub.example.test/manage/" in page.text
    assert away.get("/health").status_code == 200
    # From this machine it still answers (here it asks for a sign-in, as before).
    local = TestClient(app, client=("127.0.0.1", 50000)).get("/manage/api/v1/install/state")
    assert local.status_code == 401 and local.json()["error"]["code"] == "AUTH_REQUIRED"
    # Break-glass: opened from the machine, it answers the network again for a while.
    manage.open_direct(installer.settings.data_dir)
    opened = away.get("/manage/api/v1/install/state")
    assert opened.status_code == 401 and opened.json()["error"]["code"] == "AUTH_REQUIRED"
    manage.open_direct(installer.settings.data_dir, now=0)
    assert away.get("/manage/api/v1/install/state").status_code == 403


@pytest.mark.req("V2-MANAGE-03")
def test_before_the_install_the_own_port_answers_everyone_as_before(tmp_path):
    installer, *_ = make_installer(tmp_path)
    away = TestClient(create_app(installer.settings, installer), client=AWAY)
    answer = away.get("/manage/api/v1/install/state")
    assert answer.status_code == 401 and answer.json()["error"]["code"] == "AUTH_REQUIRED"
    assert away.get("/", follow_redirects=False).headers["location"] == "/manage/"
    assert away.get("/signin", follow_redirects=False).headers["location"] == "/manage/signin"


@pytest.mark.req("V2-MANAGE-01")
def test_the_manager_joins_the_stack_network_under_its_name(tmp_path):
    from manager.apply.engine import network_name
    from manager.apply.runner import join_network

    installer, driver = _installed(tmp_path)
    plan = installer.load().plan
    calls = []
    driver.connect = lambda network, container, aliases=(): calls.append((network, container, aliases))
    driver.inspect = lambda name: type("Seen", (), {"networks": ()})()
    env = installer.apply_env()
    env.self_container = "the-manager"
    join_network(plan, env)
    assert calls == [(network_name(plan), "the-manager", (comp.MANAGER_ALIAS,))]


# Owners added on People (V2-MANAGE-05)


class HubSays:
    """The hub, asked whether someone is an owner now."""

    def __init__(self, *owners):
        self.owners, self.down, self.asked = set(owners), False, []

    def __call__(self, request):
        assert request.url.path == "/api/setup/v1/installer-access"
        assert request.headers["authorization"].startswith("Bearer ")
        if self.down:
            raise httpx.ConnectError("updating")
        self.asked.append(request.url.params["login"])
        return httpx.Response(200, json={"allowed": request.url.params["login"] in self.owners})


def _with_added(tmp_path, monkeypatch, *owners):
    from manager import main

    monkeypatch.setattr(main, "OWNER_SECONDS", 0)
    installer, _ = _installed(tmp_path)
    app = create_app(installer.settings, installer)
    hub = HubSays(*owners)
    app.state.hub_transport = httpx.MockTransport(hub)
    secret = installer.store.load_secrets().get(comp.MANAGE_PROXY_SECRET)

    def as_(login, groups="hub-users,hub-owners"):
        return {caddy.MANAGE_HEADER: secret, "Remote-User": login, "Remote-Groups": groups}

    return TestClient(app, client=AWAY), hub, as_


STATE = "/manage/api/v1/install/state"


@pytest.mark.req("V2-MANAGE-05")
def test_an_owner_added_on_people_gets_in_for_as_long_as_the_hub_says_so(tmp_path, monkeypatch):
    client, hub, as_ = _with_added(tmp_path, monkeypatch, "olga")
    assert client.get(STATE, headers=as_("olga")).status_code == 200
    # Authelia still names the group for a minute after the role changed. The hub's answer counts.
    hub.owners.clear()
    refused = client.get(STATE, headers=as_("olga"))
    assert refused.status_code == 401 and refused.headers["x-installer-signin"] == "hub"
    page = client.get("/manage/", headers=as_("olga"), follow_redirects=False)
    assert page.status_code == 302 and "/authelia/denied?app=" in page.headers["location"]
    # In the middle of an update the hub does not answer, and the owner who started it still sees it through.
    hub.down = True
    assert client.get(STATE, headers=as_("olga")).status_code == 200
    # Neither the group's name from anywhere else nor another group opens it.
    for headers in (as_("adam", "hub-users"), {**as_("olga"), caddy.MANAGE_HEADER: "a guess"}):
        assert client.get(STATE, headers=headers).status_code == 403


@pytest.mark.req("V2-MANAGE-05")
def test_the_first_owner_is_never_asked_about(tmp_path, monkeypatch):
    client, hub, as_ = _with_added(tmp_path, monkeypatch)
    assert client.get(STATE, headers=as_("norjms", "hub-admins,hub-users,hub-owners")).status_code == 200
    assert hub.asked == []


@pytest.mark.req("V2-MANAGE-05")
@pytest.mark.parametrize("path", ["auth/password-link", "store/password-link", "addons/phone/key"])
def test_what_is_the_first_owners_own_stays_theirs(tmp_path, monkeypatch, path):
    client, _, as_ = _with_added(tmp_path, monkeypatch, "olga")
    url, screens = f"/manage/api/v1/install/{path}", {"X-Installer": "1"}
    refused = client.post(url, headers={**as_("olga"), **screens})
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "FIRST_OWNER_ONLY"
    first = client.post(url, headers={**as_("norjms", "hub-admins,hub-users"), **screens})
    assert first.json().get("error", {}).get("code") != "FIRST_OWNER_ONLY"


@pytest.mark.req("V2-MANAGE-05")
def test_a_hub_that_does_not_know_the_question_lets_no_added_owner_in(tmp_path, monkeypatch):
    client, _, as_ = _with_added(tmp_path, monkeypatch, "olga")
    odd = (httpx.Response(404), httpx.Response(200, json=["olga"]), httpx.Response(403), httpx.Response(200))
    for answer in odd:
        client.app.state.hub_transport = httpx.MockTransport(lambda request, a=answer: a)
        assert client.get(STATE, headers=as_("olga")).status_code == 401


# Behind a reverse proxy the user already runs (V2-MANAGE-04)

ADOPTED = "hub.example.lan"


def _behind_own_proxy(tmp_path, answer):
    """An installation whose /manage comes through the user's proxy, from another machine. ``answer`` is
    Authelia's; the questions it got are kept."""
    from manager.interview import ComponentChoice
    from tests.test_v1_proxy import _answer

    installer, *_ = make_installer(tmp_path, auth=FakeLldap())
    _answer(installer, proxy=ComponentChoice(choice="have"))
    installer.start_apply(background=False)
    asked = []

    def authelia_says(request):
        asked.append(request)
        return answer(request)

    app = create_app(installer.settings, installer)
    app.state.authelia_transport = httpx.MockTransport(authelia_says)
    return TestClient(app, client=AWAY, base_url=f"https://{ADOPTED}"), asked


@pytest.mark.req("V2-MANAGE-04")
def test_behind_the_users_own_proxy_a_hub_admin_gets_to_the_settings(tmp_path):
    def answer(request):
        assert request.url.path == "/authelia/api/authz/forward-auth" and request.url.host == "authelia"
        return httpx.Response(200, headers={"Remote-User": "pat", "Remote-Groups": "hub-users,hub-admins"})

    client, asked = _behind_own_proxy(tmp_path, answer)
    ok = client.get("/manage/api/v1/install/state?x=1", headers={"Cookie": "artisanhub_session=abc"})
    assert ok.status_code == 200 and ok.json()["stage"] == "summary"
    question = asked[0].headers
    assert question["cookie"] == "artisanhub_session=abc" and question["x-forwarded-host"] == ADOPTED
    assert question["x-forwarded-uri"] == "/manage/api/v1/install/state?x=1"
    # A change still has to come from the settings' own screens, not from a page of another site.
    refused = client.post("/manage/api/v1/install/update")
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "AUTH_NOT_FROM_SCREENS"


@pytest.mark.req("V2-MANAGE-04")
def test_behind_the_users_own_proxy_nobody_else_does(tmp_path):
    login = f"https://{ADOPTED}/authelia/?rd=x"
    answers = {
        "nobody": httpx.Response(302, headers={"Location": login}),
        "stranger": httpx.Response(401),
        "member": httpx.Response(200, headers={"Remote-User": "sam", "Remote-Groups": "hub-users"}),
        "refused": httpx.Response(403),
    }
    client, asked = _behind_own_proxy(tmp_path, lambda r: answers[r.headers["cookie"]])
    # What a request says about its own user counts for nothing.
    claims = {"Remote-User": "pat", "Remote-Groups": "hub-admins", caddy.MANAGE_HEADER: "guess"}
    for who, where in (
        ("nobody", login),
        ("stranger", "/authelia/?rd="),
        ("member", "/authelia/denied?app="),
        ("refused", "/authelia/denied?app="),
    ):
        page = client.get("/manage/", headers={**claims, "Cookie": who}, follow_redirects=False)
        assert page.status_code == 302 and where in page.headers["location"], who
        call = client.get("/manage/api/v1/install/state", headers={**claims, "Cookie": who})
        assert call.status_code == 401 and call.json()["error"]["code"] == "AUTH_REQUIRED", who
        assert call.headers["x-installer-signin"] == "hub"  # the screens load again and end at the sign-in
    seen = len(asked)
    # At another name, as from the network, the port stays closed and nobody is asked.
    moved = client.get("/manage/api/v1/install/state", headers={**claims, "Host": "203.0.113.9:18367"})
    assert moved.json()["error"]["code"] == "INSTALLER_MOVED" and len(asked) == seen


@pytest.mark.req("V2-MANAGE-05")
def test_behind_the_users_own_proxy_an_added_owner_gets_in_too(tmp_path):
    groups = {"Remote-User": "olga", "Remote-Groups": "hub-owners,hub-users"}
    client, _ = _behind_own_proxy(tmp_path, lambda request: httpx.Response(200, headers=groups))
    client.app.state.hub_transport = httpx.MockTransport(HubSays("olga"))
    assert client.get(STATE).status_code == 200
    client.app.state.hub_transport = httpx.MockTransport(HubSays())
    time.sleep(2.1)  # the hub's yes is used for two seconds
    page = client.get("/manage/", follow_redirects=False)
    assert page.status_code == 302 and "/authelia/denied?app=" in page.headers["location"]


@pytest.mark.req("V2-MANAGE-04")
def test_the_settings_stay_closed_when_authelia_does_not_answer(tmp_path):
    def down(request):
        raise httpx.ConnectError("no answer")

    client, _ = _behind_own_proxy(tmp_path, down)
    refused = client.get("/manage/api/v1/install/state")
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "INSTALLER_MOVED"


# The manager's route table on the OCI beta after the install: on the stack network (eth1, its default route)
# and Docker's default bridge (eth0). Addresses are spelled as numbers: the repository holds no private ones.
OCI_ROUTES = """Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT
eth1\t00000000\t010012AC\t0003\t0\t0\t0\t00000000\t0\t0\t0
eth0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0
eth1\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0
"""
BRIDGE_GATEWAY, STACK_GATEWAY, STACK_OTHER = (
    str(ipaddress.IPv4Address(n)) for n in (0xAC110001, 0xAC120001, 0xAC120005)
)


@pytest.mark.req("V2-MANAGE-03")
def test_this_machine_is_each_network_s_gateway_read_on_every_request(monkeypatch):
    assert manage.gateways(OCI_ROUTES) == {BRIDGE_GATEWAY, STACK_GATEWAY}
    # Read each time: the manager joins the stack network after it starts, and its default route moves there.
    monkeypatch.setattr(manage, "_routes", lambda: OCI_ROUTES)
    assert manage.from_this_machine(STACK_GATEWAY) and manage.from_this_machine(BRIDGE_GATEWAY)
    assert manage.from_this_machine("127.0.0.1")
    assert not manage.from_this_machine(STACK_OTHER)  # another container on the stack network
    assert not manage.from_this_machine(AWAY[0])
    monkeypatch.setattr(manage, "_routes", lambda: "")
    assert not manage.from_this_machine(STACK_GATEWAY)

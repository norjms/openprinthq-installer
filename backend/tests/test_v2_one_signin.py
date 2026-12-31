"""One sign-in for the whole installation (V2-SIGN-05), and new values for what the hub's container held
(V2-SEC-01). Fakes only."""

import re

import pytest

from manager import authelia, caddy, ophq
from manager import components as comp
from manager.apply.runner import _secrets
from tests.support.samples import sample_plan
from tests.test_v2_apps import _install


def _parts(tmp_path):
    installer, driver, _ = _install(tmp_path)
    return installer.load().plan, installer.store.load_secrets(), driver


@pytest.mark.req("V2-SIGN-05")
def test_the_hub_asks_authelia_which_has_one_rule_for_it(tmp_path):
    plan, secrets, driver = _parts(tmp_path)
    hub = next(c for n, c in driver.containers.items() if n.endswith("-hub-hub"))
    assert dict(hub.spec.env)["HUB_SIGNIN_URL"] == "http://authelia:9091/authelia"
    text = authelia.configuration(plan, secrets)
    rules = text.split("  rules:\n")[1].split("session:\n")[0].split("    - domain: ")[1:]
    mine = [r for r in rules if '"^/auth/session$"' in r]
    assert len(mine) == 1 and "subject" not in mine[0] and "policy: one_factor" in mine[0]
    assert "default_policy: deny" in text
    # One idle limit, one total, one "Keep me signed in".
    assert "  expiration: 12h\n  inactivity: 2h\n  remember_me: 30d\n" in text


@pytest.mark.req("V2-SIGN-05")
def test_what_a_request_says_about_itself_is_taken_off_before_anything_else(tmp_path):
    plan, secrets, _ = _parts(tmp_path)
    site = caddy.caddyfile(plan, secrets).split(f"https://{plan.hostnames['hub']} {{\n")[1]
    before = site.split("\thandle")[0]
    names = "Remote-User Remote-Groups Remote-Email Remote-Name Remote-Session-* X-Authentik-* X-Ophq-*"
    for header in [*names.split(), "X-Ahi-Manage"]:
        assert f"\trequest_header -{header}\n" in before, header


@pytest.mark.req("V2-SIGN-05")
def test_a_desktop_on_its_own_opens_in_the_hubs_page(tmp_path):
    plan, secrets, _ = _parts(tmp_path)
    text = caddy.caddyfile(plan, secrets)
    apps = comp.installed_apps(plan)
    assert apps
    for app in apps:
        block = text.split(f"\t@{app.id}_alone {{\n")[1]
        assert block.startswith(
            f"\t\tpath {app.path} {app.path}/\n\t\theader Sec-Fetch-Dest document\n\t}}\n"
            f"\tredir @{app.id}_alone /open/{app.id}?window=1 302\n"
        )


@pytest.mark.req("V2-SIGN-05")
def test_the_farms_router_says_when_the_password_was_typed_and_keeps_nothing(tmp_path):
    plan, _, _ = _parts(tmp_path)
    text = ophq.router_template(plan)
    blocks = re.findall(r"    location ([^{]+) \{\n(.*?)\n    \}\n", text, re.S)
    signed = [b for _, b in blocks if "auth_request /__authelia" in b]
    keyed = [b for _, b in blocks if 'X-ophq-gateway ""' in b]
    assert len(signed) == 2 and len(keyed) == 3
    for block in signed:
        assert "auth_request_set $ah_since $upstream_http_remote_session_since;" in block
        assert "proxy_set_header X-ophq-signin-since $ah_since;" in block
        assert "add_header Cache-Control $ophq_not_kept always;" in block
    for block in keyed:
        assert 'proxy_set_header X-ophq-signin-since "";' in block


@pytest.mark.req("V2-SIGN-06")
def test_every_part_opens_for_the_hubs_people_and_not_for_every_login(tmp_path):
    plan, secrets, _ = _parts(tmp_path)
    rules = authelia.configuration(plan, secrets).split("access_control:")[1].split("\nsession:")[0]
    for path in (comp.OPHQ_PATH, comp.MODELS_PATH):  # Laser: test_v2_crafts
        rule = rules.split(f'"^{path}([/?].*)?$"')[1].split("policy:")[0]
        assert '- "group:hub-users"\n' in rule and '- "group:hub-admins"\n' in rule, path
        assert "openprinthq-users" not in rule, "a group nobody is put in"
    # Only the hub's question about the sign-in itself is answered for any login.
    without = [r for r in rules.split("    - domain:")[1:] if "subject:" not in r]
    assert len(without) == 1 and comp.HUB_SESSION_PATH in without[0]
    manage = rules.split(f'"^{comp.MANAGE_PATH}([/?].*)?$"')[1].split("policy:")[0]
    subjects = [line.strip() for line in manage.split("subject:")[1].strip().splitlines()]
    assert subjects == ['- "group:hub-admins"', '- ["group:hub-owners", "group:hub-users"]']


@pytest.mark.req("V2-SIGN-06", "V2-SIGN-03")
def test_someone_the_farm_does_not_let_in_reads_why(tmp_path):
    plan, _, _ = _parts(tmp_path)
    text = ophq.router_template(plan)
    pages = text.split(f"    location {comp.OPHQ_PATH}/ {{\n")[1].split("\n    }\n")[0]
    assert "error_page 403 = @denied;" in pages
    denied = text.split("    location @denied {\n")[1].split("\n    }\n")[0]
    assert "return 302 https://$host/authelia/denied?app=the%20print%20farm;" in denied
    # A program gets the plain refusal, and what the farm itself refuses is passed on as it is.
    assert text.count("error_page 403") == 1 and "proxy_intercept_errors" not in text


# --- V2-SEC-01


class _Env:
    def __init__(self, secrets):
        self.secrets, self.saved = secrets, 0

    def save_secrets(self, secrets):
        self.saved += 1


EXPOSED = (
    comp.HUB_SESSION_SECRET, comp.HUB_SETUP_TOKEN, comp.AUTH_CLIENT_SECRET, comp.HUB_LLDAP_PASSWORD,
    comp.DATABASE_PASSWORD, comp.AUTH_SESSIONS_PASSWORD, comp.OPHQ_GATEWAY_SECRET,
)  # fmt: skip


@pytest.mark.req("V2-SEC-01")
def test_an_installation_from_before_gets_new_values_once(tmp_path):
    plan, secrets, _ = _parts(tmp_path)
    # Installed since: nothing to do.
    assert secrets.has(comp.ROTATED) and not secrets.has(comp.HUB_CONNECTION_KEY_OLD)
    secrets.discard(comp.ROTATED)
    before = secrets.to_dict()
    env = _Env(secrets)
    _secrets(plan, env)
    after = secrets.to_dict()
    changed = {k for k in before if after[k] != before[k]}
    assert changed == set(EXPOSED)
    assert len({after[k] for k in EXPOSED}) == len(EXPOSED) and env.saved
    # What the hub locked with its old key can still be read, by the hub alone.
    assert after[comp.HUB_CONNECTION_KEY_OLD] == "hub-connections:" + before[comp.HUB_SESSION_SECRET]
    hub_env = comp._hub_secret_env(plan, secrets)
    assert hub_env["HUB_CONNECTION_KEY_OLD"] == after[comp.HUB_CONNECTION_KEY_OLD]
    # Once: the next apply, and every later version, keeps them.
    _secrets(plan, env)
    assert secrets.to_dict() == after


@pytest.mark.req("V2-SEC-01")
def test_the_engine_keeps_running(tmp_path):
    plan, secrets, driver = _parts(tmp_path)
    engine = next(c for n, c in driver.containers.items() if n.endswith("openprinthq-engine"))
    database = next(c for n, c in driver.containers.items() if n.endswith("-postgres"))
    was = {id(c): comp._ophq_engine_secret_env(plan, secrets) for c in (engine,)}
    admin = secrets.get(comp.DATABASE_ADMIN_PASSWORD)
    secrets.discard(comp.ROTATED)
    comp.ensure_generated_secrets(plan, secrets)
    assert comp._ophq_engine_secret_env(plan, secrets) == was[id(engine)]
    assert secrets.get(comp.DATABASE_ADMIN_PASSWORD) == admin and database


@pytest.mark.req("V2-SEC-01")
def test_a_connected_databases_password_is_its_owners(tmp_path):
    from manager.plan import Component, Mode
    from manager.secrets import SecretStore

    plan = sample_plan()
    url, ref = "postgresql://hub@db.example.test:5432/hub", {"password": comp.DATABASE_PASSWORD}
    theirs = Component(mode=Mode.CONNECT, url=url, secret_refs=ref)
    plan = plan.model_copy(update={"components": {**plan.components, "database": theirs}})
    secrets = SecretStore({comp.HUB_SESSION_SECRET: "s", comp.DATABASE_PASSWORD: "theirs"})
    comp.ensure_generated_secrets(plan, secrets)
    assert secrets.get(comp.DATABASE_PASSWORD) == "theirs" and secrets.get(comp.HUB_SESSION_SECRET) != "s"

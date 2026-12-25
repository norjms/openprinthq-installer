"""Signing in to the hub: Authelia, with LLDAP behind it (round 29). Always installed (V1-AUTH-05), run and
set up by the installer (V1-AUTH-04), the owner choosing a password on the hub's own page (V1-AUTH-06), and
checked by a person signing in (V1-AUTH-02). Unit level; the e2e suite signs in for real."""

import json
import re
import subprocess

import pytest

from manager import authelia, ophq, tls
from manager import components as comp
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from manager.main import create_app
from tests.support.api import signed_in
from tests.support.v1 import FakeLldap, make_installer, seeded
from tests.test_v1_ophq import FakeControlPlane

NEED = ComponentChoice(choice="need")


def _answer(installer, away=False, host="hub.workshop.lan", ophq=None):
    installer.preflight(None)
    installer.answer_access(away, host, "Sign-in workshop")
    installer.continue_preflight()
    answers = {"database": NEED, "proxy": NEED, "spoolman": NEED}
    if ophq is not None:
        answers["openprinthq"] = ophq
    return installer.answer_components(answers)


def _step(view, step_id):
    return next(s for s in view["steps"] if s["id"] == step_id)


def _specs(driver, component):
    return {
        c.spec.aliases[0]: c.spec
        for c in driver.containers.values()
        if c.spec.label_dict()["artisanhub.component"] == component
    }


@pytest.mark.req("V1-AUTH-05")
def test_signing_in_is_part_of_every_installation_and_not_a_question(tmp_path):
    installer, *_ = make_installer(tmp_path)
    assert "auth" not in [q["name"] for q in installer.view()["components"]["questions"]]
    _answer(installer)
    plan = installer.start_apply(background=False)["plan"]
    assert plan["components"]["auth"]["mode"] == "managed"
    assert plan["components"]["directory"]["mode"] == "managed"
    installer2, *_ = make_installer(tmp_path / "old")
    installer2.preflight(None)
    installer2.answer_access(False, "hub.workshop.lan", "Test workshop")
    installer2.continue_preflight()
    # An answer from the screens before round 29 is let be when it asks to install it, refused otherwise.
    installer2.answer_components({"database": NEED, "proxy": NEED, "spoolman": NEED, "auth": NEED})
    with pytest.raises(InstallerError) as excinfo:
        installer2.answer_components(
            {"database": NEED, "proxy": NEED, "spoolman": NEED, "auth": ComponentChoice(choice="have")}
        )
    assert excinfo.value.code == "INTERVIEW_ANSWER_INVALID"


@pytest.mark.req("V1-AUTH-04")
def test_lldap_and_authelia_run_with_their_databases_in_the_stacks_postgres_and_no_docker_socket(tmp_path):
    fake = FakeLldap(up_after=2)
    installer, driver, hub, pg = make_installer(tmp_path, auth=fake)
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    _answer(installer, ophq=NEED)
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    lldap = _specs(driver, "directory")[comp.LLDAP_HOST]
    authelia_spec = _specs(driver, "auth")[comp.AUTHELIA_HOST]
    secrets = installer.store.load_secrets()
    for spec in (lldap, authelia_spec):
        assert "@sha256:" in spec.image and spec.ports == ()
        assert all("docker.sock" not in m.target for m in spec.mounts)
    assert lldap.image == comp.LLDAP_IMAGE and authelia_spec.image == comp.AUTHELIA_IMAGE
    env = lldap.env_dict()
    assert env["LLDAP_LDAP_USER_PASS"] == secrets.get(comp.LLDAP_ADMIN_PASSWORD)
    assert env["LLDAP_DATABASE_URL"].endswith(f"@{comp.POSTGRES_HOST}:5432/lldap")
    # One Postgres: a role and a database each for the hub, Authelia, LLDAP and the farm.
    postgres = [c.spec for c in driver.containers.values() if comp.POSTGRES_HOST in c.spec.aliases]
    assert len(postgres) == 1 and postgres[0].env_dict()["POSTGRES_USER"] == "postgres"
    assert {d: pg.databases[d] for d in ("hub", "authelia", "lldap", "ophq_control", "ophq_engine")} == {
        "hub": "hub",
        "authelia": "authelia",
        "lldap": "lldap",
        "ophq_control": "ophq",
        "ophq_engine": "ophq",
    }
    assert not [c for c in driver.containers.values() if "openprinthq-db" in c.spec.aliases]
    # In LLDAP: the groups, the hub's and Authelia's accounts with their passwords, and the person's own login
    # with the password they chose before the install (V2-OWNER-01).
    assert fake.admin == ("admin", secrets.get(comp.LLDAP_ADMIN_PASSWORD))
    assert {"hub-admins", "hub-users", "openprinthq-owners", "openprinthq-users"} <= set(fake.groups)
    assert fake.users["ada"] == "ada@workshop.example"
    assert "hub" in fake.groups["lldap_admin"] and "authelia" in fake.groups["lldap_strict_readonly"]
    assert {g for g, members in fake.groups.items() if "ada" in members} == {
        "hub-admins",
        "hub-users",
        "openprinthq-owners",
    }
    assert fake.passwords == {
        "hub": secrets.get(comp.HUB_LLDAP_PASSWORD),
        "authelia": secrets.get(comp.AUTH_LDAP_PASSWORD),
        "ada": "a-long-test-password",
    }
    # Once the install is done the installer keeps the password nowhere.
    assert not installer.store.load_secrets().has(comp.OWNER_PASSWORD)
    # Applying again changes nothing in LLDAP.
    from manager.apply.runner import run_apply

    fake.changes.clear()
    assert run_apply(installer.load().plan, installer.apply_env(), None)["state"] == "done"
    assert fake.changes == []


@pytest.mark.req("V1-AUTH-04")
def test_authelias_configuration_signs_the_hub_in_with_its_groups_and_guards_the_farm(tmp_path):
    installer, driver, *_ = make_installer(tmp_path)
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    _answer(installer, ophq=NEED)
    installer.start_apply(background=False)
    plan = installer.load().plan
    secrets = installer.store.load_secrets()
    text = authelia.configuration(plan, secrets)
    assert 'address: "tcp://:9091/authelia"' in text
    assert 'authelia_url: "https://hub.workshop.lan/authelia"' in text
    assert 'redirect_uris: ["https://hub.workshop.lan/auth/callback"]' in text
    # The client secret as a PBKDF2 digest Authelia checks the hub's secret against; never in plain text.
    secret = secrets.get(comp.AUTH_CLIENT_SECRET)
    assert secret not in text and "$plaintext$" not in text
    line = next(x for x in text.splitlines() if "client_secret:" in x)
    _, scheme, rounds, salt, key = line.split('"')[1].split("$")
    import base64
    import hashlib

    def raw(ab64):
        value = ab64.replace(".", "+")
        return base64.b64decode(value + "=" * (-len(value) % 4))

    assert scheme == "pbkdf2-sha512"
    assert hashlib.pbkdf2_hmac("sha512", secret.encode(), raw(salt), int(rounds)) == raw(key)
    assert "id_token: [email, email_verified, name, preferred_username, groups]" in text
    assert 'user: "uid=authelia,ou=people,dc=artisanhub,dc=local"' in text
    assert "implementation: lldap" in text and "default_policy: deny" in text
    assert '"group:openprinthq-owners"' in text
    # The file is written to Authelia's volume, and its digest replaces the container when it changes.
    spec = _specs(driver, "auth")[comp.AUTHELIA_HOST]
    assert spec.env_dict()["AHI_AUTHELIA_CONF"] == authelia.digest(text)
    # Sessions live in Valkey, not in Authelia's memory, so a restart signs nobody out; the store has a
    # password of its own and keeps an append-only file in its own volume.
    sessions = _specs(driver, "auth")[comp.AUTH_SESSIONS_HOST]
    password = secrets.get(comp.AUTH_SESSIONS_PASSWORD)
    assert sessions.image == comp.AUTH_SESSIONS_IMAGE and "@sha256:" in sessions.image
    assert sessions.ports == ()
    assert sessions.env_dict()["AHI_SESSIONS_PASSWORD"] == password
    assert "--appendonly yes" in sessions.command[-1] and password not in " ".join(sessions.command)
    assert any(m.target == "/data" for m in sessions.mounts)
    section = f'  redis:\n    host: "{comp.AUTH_SESSIONS_HOST}"\n    port: 6379\n    password: "{password}"\n'
    assert section in text


@pytest.mark.req("V1-AUTH-04")
def test_the_hub_is_told_where_to_sign_in_how_to_make_logins_and_to_trust_the_installs_authority(tmp_path):
    installer, driver, *_ = make_installer(tmp_path)
    _answer(installer)
    view = installer.start_apply(background=False)
    assert view["plan"]["hostnames"] == {"hub": "hub.workshop.lan"}, "one name: Authelia is a path of it"
    env = next(c.spec for c in driver.containers.values() if c.spec.aliases[0] == "hub").env_dict()
    secrets = installer.store.load_secrets()
    assert env["HUB_OIDC_ISSUER"] == "https://hub.workshop.lan/authelia"
    assert env["HUB_OIDC_CLIENT_ID"] == "artisanhub"
    assert env["HUB_OIDC_CLIENT_SECRET"] == secrets.get(comp.AUTH_CLIENT_SECRET)
    assert env["HUB_OIDC_CA_PEM"] == secrets.get(tls.CA_CERT)
    assert (
        env["HUB_OIDC_LOGOUT_URL"] == "https://hub.workshop.lan/authelia/logout?rd=https://hub.workshop.lan/"
    )
    assert (env["HUB_ADMIN_GROUP"], env["HUB_USER_GROUPS"]) == ("hub-admins", "hub-users")
    assert env["HUB_LLDAP_URL"] == "http://lldap:17170" and env["HUB_LDAP_URL"] == "ldap://lldap:3890"
    assert (env["HUB_LLDAP_USER"], env["HUB_LLDAP_PASSWORD"]) == ("hub", secrets.get(comp.HUB_LLDAP_PASSWORD))
    assert view["access"]["auth_url"] == "https://hub.workshop.lan/authelia"


@pytest.mark.req("V1-AUTH-04")
def test_a_name_lookup_that_fails_or_hangs_counts_as_free():
    from manager.installer import name_exists

    assert name_exists("name-that-does-not-exist.invalid") is False


@pytest.mark.req("V1-AUTH-02")
def test_the_sign_in_check_passes_once_the_hub_has_an_owner_who_signed_in(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _answer(installer)
    installer.start_apply(background=False)
    view = installer.verify_step("auth.signin", {})
    assert _step(view, "auth.signin")["result"]["error"]["code"] == "AUTH_NOT_SIGNED_IN"
    hub.members.append({"role": "owner", "name": "Owner", "email": "admin@hub.workshop.lan"})
    view = installer.verify_step("auth.signin", {})
    assert _step(view, "auth.signin")["result"]["status"] == "passed"


@pytest.mark.req("V1-AUTH-06")
def test_the_owner_chooses_the_password_on_the_hubs_page_from_a_link_the_installer_keeps_nowhere(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    _answer(installer)
    client = signed_in(create_app(installer.settings, installer))
    early = client.post("/api/v1/install/auth/password-link")
    assert early.status_code == 400 and early.json()["error"]["code"] == "AUTH_LINK_NOT_YET"
    installer.start_apply(background=False)
    step = _step(installer.view(), "auth.signin")
    assert step["action"]["path"] == "auth/password-link" and "sign in as ada" in step["explain"]
    answer = client.post("/api/v1/install/auth/password-link")
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (
        body["link"].startswith("https://hub.example/account/password/") and body["expires_in_minutes"] == 30
    )
    assert hub.password_links == ["ada@workshop.example"]
    # Handed back only: neither the state nor the secrets keep it.
    data = installer.settings.data_dir
    for path in data.rglob("*"):
        if path.is_file():
            assert body["link"] not in path.read_text(errors="ignore"), path
    assert body["link"] not in json.dumps(installer.view())


@pytest.mark.req("V2-SIGN-01")
def test_authelia_runs_from_openprinthqs_sign_in_image_of_the_same_release():
    assert re.fullmatch(
        r"ghcr\.io/norjms/openprinthq-auth-portal:4\.39\.28@sha256:[0-9a-f]{64}", comp.AUTHELIA_IMAGE
    ), comp.AUTHELIA_IMAGE


@pytest.mark.req("V2-SIGN-02")
def test_the_sign_in_page_is_told_the_installations_name_and_nothing_else(tmp_path):
    installer, driver, *_ = make_installer(tmp_path)
    installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
    _answer(installer, ophq=NEED)
    installer.start_apply(background=False)
    plan = installer.load().plan
    text = authelia.configuration(plan, installer.store.load_secrets())
    assert 'asset_path: "/config/assets"' in text
    assert "  buffers:\n    read: 32768\n    write: 32768\nlog:" in text, "a browser with many cookies gets in"
    files = seeded(driver, "auth-config")
    assert set(files) == {authelia.CONFIG_FILE, authelia.INSTALL_FILE}
    assert files[authelia.CONFIG_FILE] == text
    assert json.loads(files[authelia.INSTALL_FILE]) == {"name": "Sign-in workshop"}
    # Without a team name, the hub's name.
    assert json.loads(authelia.install_info(plan.model_copy(update={"workspace_name": None}))) == {
        "name": "hub.workshop.lan"
    }


@pytest.mark.req("V2-SIGN-02")
def test_seed_files_in_folders_replace_only_their_folder_and_refuse_odd_names(tmp_path):
    (tmp_path / "old.txt").write_text("old")
    (tmp_path / "assets/stale").mkdir(parents=True)
    (tmp_path / "keep").mkdir()
    script = ophq.seed_files({"a.yml": "a: 1\n", "assets/locales/en/install.json": '{"name": "x"}'})[-1]
    for _ in range(2):  # a second seeding finds the folders of the first
        subprocess.run(["sh", "-c", script.replace("/seed", str(tmp_path))], check=True)
    assert (tmp_path / "a.yml").read_text() == "a: 1\n"
    assert (tmp_path / "assets/locales/en/install.json").read_text() == '{"name": "x"}'
    assert not (tmp_path / "old.txt").exists() and not (tmp_path / "assets/stale").exists()
    assert (tmp_path / "keep").is_dir(), "a folder no file names is left alone"
    for bad in ("../x", "assets/../x", ".hidden", "a//b", "/abs", "a b"):
        with pytest.raises(InstallerError):
            ophq.seed_files({bad: ""})


@pytest.mark.req("V2-SIGN-04")
def test_forgot_your_password_opens_the_hubs_reset_page(tmp_path):
    """Authelia's reset is on only as a link: custom_url is the hub's /account/password, so the sign-in page
    shows "Forgot your password?" there and Authelia registers no reset endpoints of its own. Password changes
    stay off."""
    import yaml

    installer, driver, *_ = make_installer(tmp_path)
    _answer(installer)
    installer.start_apply(background=False)
    text = authelia.configuration(installer.load().plan, installer.store.load_secrets())
    backend = yaml.safe_load(text)["authentication_backend"]
    reset = {"disable": False, "custom_url": "https://hub.workshop.lan/account/password"}
    assert backend["password_reset"] == reset
    assert backend["password_change"] == {"disable": True}
    assert "reset_password" in yaml.safe_load(text)["identity_validation"], "Authelia checks its jwt secret"

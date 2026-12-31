"""The hub's side of the installer's contract, checked inside the pinned hub image itself.

scripts/ci/hub.sh runs this file with pytest inside the hub image at the digest the installer pins
(manager.components.HUB_IMAGE), with no network. The code under test is exactly what the installer deploys;
nothing comes from the hub's source tree. The hub's own tests (backend/tests/test_setup_api.py in
artisan-hub) cover the same ground in the hub's CI before the image is published; these are the installer's
independent check of the image it pins.

Each scenario runs the hub in a fresh interpreter with exactly the environment it names and a database of its
own, as a restart of the hub would, so no state or cache carries over between steps.
"""

import ipaddress
import json
import os
import re
import subprocess
import sys
import textwrap

import pytest

SETUP_TOKEN = "contract-setup-token-0123456789"
SESSION_SECRET = "contract-session-secret-0123456789"
PUBLIC_URL = "https://hub.example.test"


def hub(tmp_path, code: str, **extra: str) -> dict:
    """Run code in a new interpreter against the hub at /app. The hub is given only a database, its
    secrets and its public URL, plus anything in extra. The code prints one JSON object last."""
    env = {
        "PATH": os.environ["PATH"],
        "LANG": "C.UTF-8",
        "HOME": str(tmp_path),
        "PYTHONPATH": "/app",
        "PYTHONDONTWRITEBYTECODE": "1",
        "HUB_DATABASE_URL": f"sqlite:///{tmp_path}/hub.db",
        "HUB_SESSION_SECRET": SESSION_SECRET,
        "HUB_PUBLIC_URL": PUBLIC_URL,
        **extra,
    }
    done = subprocess.run(
        [sys.executable, "-c", "import json\n" + textwrap.dedent(code)],
        env=env,
        cwd="/app",
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


# V1-HUB-04: no default is an address of a deployment, and a fresh hub starts cleanly with nothing connected.

SCHEME_HOST = re.compile(r"[a-z][a-z0-9+.-]*://(?:[^@/\s]*@)?([^:/\s]+)")
MAIL_DOMAIN = re.compile(r"<[^@>\s]+@([^>\s]+)>")
DOTTED_QUAD = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")
# Public APIs the hub calls on purpose. Anything else with a dot in it is one deployment's address.
PUBLIC_APIS = {"api.upcitemdb.com"}


def _host_is_neutral(host: str) -> bool:
    if host == "localhost" or host in PUBLIC_APIS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return "." not in host  # a compose service name, such as db


def deployment_addresses(defaults: dict[str, object]) -> dict[str, str]:
    """The string defaults that name a host other than this machine, a compose service or a public API."""
    leaks = {}
    for name, value in defaults.items():
        if not isinstance(value, str):
            continue
        hosts = SCHEME_HOST.findall(value) + MAIL_DOMAIN.findall(value)
        quads = [q for q in DOTTED_QUAD.findall(value) if not ipaddress.ip_address(q).is_loopback]
        if quads or not all(_host_is_neutral(h) for h in hosts):
            leaks[name] = value
    return leaks


def test_the_address_check_catches_a_planted_address():
    private = ".".join(["10", "1", "2", "3"])
    planted = {
        "a": "http://hub.example.test/api",
        "b": f"http://{private}:8080",
        "c": "Hub <alerts@mail.example.test>",
        "d": "postgresql+psycopg://hub:hub@db:5432/hub",
        "e": "http://127.0.0.1:9000",
        "f": "https://api.upcitemdb.com/prod/trial/lookup",
        "g": 5,
    }
    assert set(deployment_addresses(planted)) == {"a", "b", "c"}


@pytest.mark.req("V1-HUB-04")
def test_no_hub_setting_defaults_to_an_address_of_a_deployment():
    sys.path.insert(0, "/app")
    from app.config import Settings

    defaults = {name: field.default for name, field in Settings.model_fields.items()}
    assert len(defaults) > 20  # the real settings, not an empty stand-in
    assert deployment_addresses(defaults) == {}


@pytest.mark.req("V1-HUB-04")
def test_a_fresh_hub_given_only_a_database_its_secrets_and_its_public_url_starts_cleanly(tmp_path):
    out = hub(
        tmp_path,
        """
        from fastapi.testclient import TestClient
        from app.main import app
        from app.db import SessionLocal
        from app.models import Connection
        from app.services import connections
        from app.tenant import unscoped

        with TestClient(app) as client:
            health = client.get("/healthz")
            status = client.get("/api/setup/v1/status").json()
        s = SessionLocal()
        with unscoped():
            kinds = sorted(c.kind for c in s.query(Connection).all())
        s.close()
        print(json.dumps({"code": health.status_code, "health": health.json(), "status": status,
                          "connections": kinds, "seed": sorted(connections.env_seed())}))
        """,
    )
    assert out["code"] == 200
    assert out["health"]["ok"] is True
    assert (out["health"]["database"], out["health"]["migrations"]) == ("ok", "done")
    problems = out["status"].pop("problems")
    assert out["status"] == {
        "api_version": 1,
        "setup_complete": False,
        "farm": None,
        "crafts": ["3d_printing"],
    }
    # Here nothing was given to sign people in with. The hub says so before its setup, and to nobody after it.
    assert [(p["code"], p["stops"]) for p in problems] == [("no_signin", False)]
    # Anything not given is simply not connected.
    assert out["connections"] == [] and out["seed"] == []


# V1-HUB-02: the farm is an installation setting, set explicitly and never inferred. Since hub sha-8737ff4
# the only farm is OpenPrintHQ Farm (OpenPrintHQ): setup refuses any other, an installation set up with
# another one refuses to start without changing anything, and an upgrade records OpenPrintHQ Farm only when
# it was already connected.


@pytest.mark.req("V1-HUB-02")
def test_a_new_hub_has_no_farm_and_refuses_the_farm_connection_until_setup(tmp_path):
    out = hub(
        tmp_path,
        """
        from app.db import init_db
        init_db()
        from app.clients import farm_kind
        from app.services.installation import FarmNotChosen, connect_allowed, state
        try:
            farm_kind()
            kind = "inferred"
        except FarmNotChosen:
            kind = "not chosen"
        try:
            connect_allowed("openprinthq", existing=False)
            refused = None
        except ValueError as e:
            refused = str(e)
        print(json.dumps({"kind": kind, "refused": refused, "state": state()}))
        """,
    )
    assert out["kind"] == "not chosen"
    assert out["state"] == {
        "farm": None, "farm_source": None, "setup_complete": False, "crafts": [], "apps": [],
        "desktop_files": None,
    }  # fmt: skip
    assert out["refused"]


@pytest.mark.req("V1-HUB-02")
def test_setup_sets_openprinthq_farm_explicitly_and_refuses_any_other_farm(tmp_path):
    out = hub(
        tmp_path,
        """
        from fastapi.testclient import TestClient
        from app.main import app
        from app.clients import farm_kind
        from app.db import SessionLocal
        from app.models import Installation
        from app.services import installation
        from app.tenant import unscoped

        token = {"Authorization": "Bearer %s"}
        with TestClient(app) as client:
            other = client.post("/api/setup/v1/initialize", headers=token,
                                json={"farm": "legacy_farm", "team_name": "Contract workshop"})
            made = client.post("/api/setup/v1/initialize", headers=token,
                               json={"farm": "openprinthq", "team_name": "Contract workshop"})
            key = {"Authorization": "Bearer " + made.json()["api_key"]}
            own = client.put("/api/connections/openprinthq", headers=key,
                             json={"config": {"url": "http://op.example.test"}})
            again = client.post("/api/setup/v1/initialize", headers=token,
                                json={"farm": "openprinthq", "team_name": "Again"})
            status = client.get("/api/setup/v1/status").json()
        s = SessionLocal()
        with unscoped():
            source = s.get(Installation, 1).farm_source
        s.close()
        installation.forget()
        print(json.dumps({"other": other.status_code, "made": made.status_code, "own": own.status_code,
                          "again": again.status_code, "status": status, "source": source,
                          "kind": [farm_kind(), farm_kind(1)]}))
        """.replace("%s", SETUP_TOKEN),
        HUB_SETUP_TOKEN=SETUP_TOKEN,
    )
    assert out["other"] == 422
    assert out["made"] == 200
    assert out["status"] == {
        "api_version": 1,
        "setup_complete": True,
        "farm": "openprinthq",
        "crafts": ["3d_printing"],
        "problems": [],
    }
    assert out["source"] == "setup"
    assert out["own"] == 200
    assert out["again"] == 409
    assert out["kind"] == ["openprinthq", "openprinthq"]


@pytest.mark.req("V2-CRAFT-02")
def test_setup_takes_the_crafts_and_the_installers_key_turns_more_on(tmp_path):
    out = hub(
        tmp_path,
        """
        from fastapi.testclient import TestClient
        from app.main import app

        token = {"Authorization": "Bearer %s"}
        with TestClient(app) as client:
            made = client.post("/api/setup/v1/initialize", headers=token,
                               json={"team_name": "Contract workshop", "crafts": ["laser"]})
            key = {"Authorization": "Bearer " + made.json()["api_key"]}
            status = client.get("/api/setup/v1/status").json()
            read = client.get("/api/crafts/v1", headers=key).json()
            more = client.put("/api/crafts/v1", headers=key, json={"enabled": ["laser", "graphic_art"]})
            bad = client.put("/api/crafts/v1", headers=key, json={"enabled": ["pottery"]})
            nav = [g["label"] for g in client.get("/api/nav/v1", headers=key).json()["groups"]]
            stranger = client.get("/api/nav/v1", headers={"Cookie": ""}).json()["groups"]
        print(json.dumps({"made": made.status_code, "crafts": made.json()["crafts"],
                          "status": status["crafts"],
                          "read": read["enabled"], "can_change": read["can_change"],
                          "more": [more.status_code, more.json()["enabled"]], "bad": bad.status_code,
                          "nav": nav, "stranger": stranger}))
        """.replace("%s", SETUP_TOKEN),
        HUB_SETUP_TOKEN=SETUP_TOKEN,
    )
    assert out["made"] == 200
    assert out["crafts"] == out["status"] == out["read"] == ["3d_printing", "laser"]
    assert out["can_change"] is True
    assert out["more"] == [200, ["3d_printing", "laser", "graphic_art"]]
    assert out["bad"] == 422
    assert "Laser Crafting" in out["nav"] and "Graphic Art" in out["nav"] and "Sublimation" not in out["nav"]
    assert out["stranger"] == [], "what the installation has is for people who are signed in"


@pytest.mark.req("V2-APPS-05")
def test_the_installers_key_tells_the_hub_its_desktop_apps(tmp_path):
    out = hub(
        tmp_path,
        """
        from fastapi.testclient import TestClient
        from app.main import app

        token = {"Authorization": "Bearer %s"}
        bambu = {"id": "bambustudio", "title": "Bambu Studio", "craft": "3d_printing",
                 "path": "/apps/bambustudio", "experimental": False, "shared": True}
        with TestClient(app) as client:
            made = client.post("/api/setup/v1/initialize", headers=token,
                               json={"team_name": "Contract workshop"})
            key = {"Authorization": "Bearer " + made.json()["api_key"]}
            put = client.put("/api/apps/v1", headers=key, json={"apps": [bambu]})
            bad = client.put("/api/apps/v1", headers=key, json={"apps": [{**bambu, "craft": "pottery"}]})
            read = client.get("/api/apps/v1", headers=key).json()
            groups = client.get("/api/nav/v1", headers=key).json()["groups"]
            items = [[i["href"], i.get("frame")] for g in groups for i in g["items"]]
        print(json.dumps({"put": put.status_code, "bad": bad.status_code,
                          "ids": [a["id"] for a in read["apps"]], "nav": items}))
        """.replace("%s", SETUP_TOKEN),
        HUB_SETUP_TOKEN=SETUP_TOKEN,
    )
    assert out["put"] == 200 and out["bad"] == 422
    assert out["ids"] == ["bambustudio"]
    # The sidebar opens the hub's page for the app, which shows the desktop at the app's own address.
    assert ["/open/bambustudio", "/apps/bambustudio/"] in out["nav"]


@pytest.mark.req("V2-APPS-09")
def test_the_hub_keeps_the_choice_for_the_desktops_files(tmp_path):
    out = hub(
        tmp_path,
        """
        from fastapi.testclient import TestClient
        from app.main import app

        token = {"Authorization": "Bearer %s"}
        with TestClient(app) as client:
            made = client.post("/api/setup/v1/initialize", headers=token,
                               json={"team_name": "Contract workshop"})
            key = {"Authorization": "Bearer " + made.json()["api_key"]}
            first = client.get("/api/apps/v1/files", headers=key).json()
            put = client.put("/api/apps/v1/files", headers=key, json={"files": "download"})
            bad = client.put("/api/apps/v1/files", headers=key, json={"files": "sometimes"})
            read = client.get("/api/apps/v1/files", headers=key).json()
        print(json.dumps({"first": first["files"], "put": put.status_code, "bad": bad.status_code,
                          "read": read["files"], "env": read["env"]}))
        """.replace("%s", SETUP_TOKEN),
        HUB_SETUP_TOKEN=SETUP_TOKEN,
    )
    # None until chosen, then the choice the installer's HubClient reads (manager.hubclient.desktop_files).
    assert out["first"] is None
    assert out["put"] == 200 and out["bad"] == 422 and out["read"] == "download"
    assert out["env"] == {"SELKIES_FILE_TRANSFERS": "download", "SELKIES_UI_SIDEBAR_SHOW_FILES": "true"}


@pytest.mark.req("V1-HUB-02")
def test_an_installation_on_another_farm_refuses_to_start_and_changes_nothing(tmp_path):
    hub(tmp_path, "from app.db import init_db\ninit_db()\nprint('{}')")
    out = hub(
        tmp_path,
        """
        from sqlalchemy import text
        from app.db import engine, init_db
        from app.services.installation import UnsupportedFarm
        with engine().begin() as c:
            c.execute(
                text("UPDATE installation SET farm = 'legacy_farm', farm_source = 'setup' WHERE id = 1")
            )
        try:
            init_db()
            refused = None
        except UnsupportedFarm as e:
            refused = str(e)
        with engine().connect() as c:
            farm = c.execute(text("SELECT farm FROM installation WHERE id = 1")).scalar()
        print(json.dumps({"refused": refused, "farm": farm}))
        """,
    )
    assert out["refused"] and "no longer supports" in out["refused"]
    assert out["farm"] == "legacy_farm"


# An installation from before the explicit setting: the hub's tables exist and are in use, but there is no
# installation row. OpenPrintHQ Farm is recorded only when it is already connected; nothing else is guessed.
UPGRADE_SCENARIOS = [
    (
        {1: ["openprinthq"], 2: ["openprinthq"]},
        ("openprinthq", "migrated"),
        {"1": "openprinthq", "2": "openprinthq"},
    ),
    (
        {1: ["legacy_farm"], 2: ["openprinthq"]},
        ("openprinthq", "migrated"),
        {"1": "openprinthq", "2": "openprinthq"},
    ),
    ({1: ["legacy_farm"]}, (None, "legacy"), {"1": None}),
]


@pytest.mark.req("V1-HUB-02")
@pytest.mark.parametrize(("teams", "expected", "per_team"), UPGRADE_SCENARIOS)
def test_on_upgrade_a_connected_openprinthq_farm_becomes_the_explicit_setting(
    tmp_path, teams, expected, per_team
):
    hub(tmp_path, "from app.db import init_db\ninit_db()\nprint('{}')")
    hub(
        tmp_path,
        f"""
        from sqlalchemy import text
        from app.db import SessionLocal, engine
        from app.models import Connection, Team, User
        from app.tenant import unscoped

        with engine().begin() as c:
            c.execute(text("DROP TABLE installation"))
        teams = {json.dumps(teams)}
        s = SessionLocal()
        with unscoped():
            for team_id, kinds in teams.items():
                if int(team_id) != 1:
                    s.add(Team(id=int(team_id), slug="team-" + team_id, name="Team " + team_id,
                               storage_prefix="team-" + team_id, source_dirs={{}}))
                    s.flush()
                for kind in kinds:
                    s.add(Connection(team_id=int(team_id), kind=kind, enabled=True,
                                     config={{"url": "http://" + kind + ".example.test"}}))
            s.add(User(sub="contract-user", email="someone@example.test"))
            s.commit()
        s.close()
        print("{{}}")
        """,
    )
    out = hub(
        tmp_path,
        f"""
        from app.db import init_db
        init_db()
        from app.clients import farm_kind
        from app.services.installation import FarmNotChosen, state

        def kind(t):
            try:
                return farm_kind(int(t))
            except FarmNotChosen:
                return None
        per_team = {{t: kind(t) for t in {json.dumps(sorted(per_team))}}}
        print(json.dumps({{"state": state(), "per_team": per_team}}))
        """,
    )
    assert (out["state"]["farm"], out["state"]["farm_source"]) == expected
    # An installation already in use never runs first-run setup again.
    assert out["state"]["setup_complete"] is True
    assert out["per_team"] == per_team

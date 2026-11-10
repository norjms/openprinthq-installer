"""The interview state machine and its API (V1-MGR-04), and the steps it runs: the database
(V1-DB-02, V1-DB-03), Spoolman (V1-SPOOL-02, V1-SPOOL-03) and the farm (V1-FARM-03)."""

import httpx
import pytest

from manager import components as comp
from manager.errors import InstallerError
from manager.interview import ComponentChoice, Stage
from manager.main import create_app
from manager.plan import Farm, Mode
from tests.support.api import signed_in
from tests.support.samples import check_golden
from tests.support.v1 import FakePostgres, make_installer

ADOPT = {"host": "db.example.test", "admin_user": "postgres", "admin_password": "admin-pw"}


def _to_components(installer):
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.OPENPRINTHQ, "Test workshop")
    installer.answer_access(False, "hub.example.test")


def _code(excinfo) -> str:
    return excinfo.value.code


@pytest.mark.req("V1-MGR-04")
def test_the_interview_runs_in_order_and_refuses_questions_out_of_turn(tmp_path):
    installer, *_ = make_installer(tmp_path)
    assert installer.view()["stage"] == "preflight"
    assert installer.view()["stages"] == [s.value for s in Stage]
    with pytest.raises(InstallerError) as excinfo:
        installer.answer_farm(Farm.LEGACY_FARM, "Too early")
    assert _code(excinfo) == "INTERVIEW_WRONG_STAGE"
    with pytest.raises(InstallerError) as excinfo:
        installer.continue_preflight()
    assert _code(excinfo) == "PRE_NOT_RUN"

    installer.preflight(None)
    assert installer.continue_preflight()["stage"] == "farm"
    assert installer.answer_farm(Farm.OPENPRINTHQ, "Test workshop")["stage"] == "access"
    with pytest.raises(InstallerError) as excinfo:
        installer.start_apply(background=False)
    assert _code(excinfo) == "INTERVIEW_WRONG_STAGE"
    assert installer.answer_access(False, "Hub.Example.Test.")["access"]["hub_hostname"] == "hub.example.test"
    view = installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "auth": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="skip"),
        }
    )
    assert view["stage"] == "steps"
    assert [s["id"] for s in view["steps"]] == ["auth.signin", "backup.setup"]


@pytest.mark.req("V1-MGR-04")
def test_going_back_keeps_answers_and_changed_answers_drop_stale_steps(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _to_components(installer)
    view = installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "auth": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="have"),
        }
    )
    assert [s["id"] for s in view["steps"]] == ["spoolman.connect", "auth.signin", "backup.setup"]
    view = installer.go_back(Stage.FARM)
    assert view["stage"] == "farm" and view["farm"]["value"] == "openprinthq"
    with pytest.raises(InstallerError) as excinfo:
        installer.go_back(Stage.SUMMARY)
    assert _code(excinfo) == "INTERVIEW_WRONG_STAGE"
    installer.answer_farm(Farm.LEGACY_FARM, "Renamed")
    installer.answer_access(True, "hub.example.test")
    view = installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "auth": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="skip"),
        }
    )
    # Used away from home now, so the check from outside joins; the Spoolman step went with its answer.
    assert [s["id"] for s in view["steps"]] == ["auth.signin", "reach.outside", "backup.setup"] and view[
        "farm"
    ]["value"] == "legacy_farm"


@pytest.mark.req("V1-MGR-04")
def test_a_component_answer_is_checked_against_its_choices(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _to_components(installer)
    with pytest.raises(InstallerError) as excinfo:
        installer.answer_components(
            {
                "database": ComponentChoice(choice="skip"),
                "auth": ComponentChoice(choice="need"),
                "proxy": ComponentChoice(choice="need"),
                "spoolman": ComponentChoice(choice="skip"),
            }
        )
    assert _code(excinfo) == "COMPONENT_NOT_SKIPPABLE"
    with pytest.raises(InstallerError) as excinfo:
        installer.answer_components(
            {
                "auth": ComponentChoice(choice="need"),
                "proxy": ComponentChoice(choice="need"),
                "spoolman": ComponentChoice(choice="skip"),
            }
        )
    assert _code(excinfo) == "INTERVIEW_ANSWER_INVALID"
    with pytest.raises(InstallerError) as excinfo:
        installer.answer_components(
            {
                "database": ComponentChoice(choice="have"),
                "auth": ComponentChoice(choice="need"),
                "proxy": ComponentChoice(choice="need"),
                "spoolman": ComponentChoice(choice="skip"),
            }
        )
    assert "adopt or manual" in excinfo.value.detail


def _client(tmp_path):
    installer, driver, hub, pg = make_installer(tmp_path)
    app = create_app(installer.settings, installer)
    return signed_in(app), installer


@pytest.mark.req("V1-MGR-04")
def test_the_install_api_is_versioned_and_its_routes_are_pinned(tmp_path):
    client, _ = _client(tmp_path)
    paths = client.get("/api/openapi.json").json()["paths"]
    routes = sorted(
        f"{m.upper()} {p}"
        for p, ops in paths.items()
        for m in ops
        if p.startswith(("/api/v1/install", "/api/v1/auth"))
    )
    check_golden("install_api_routes.txt", "\n".join(routes) + "\n")


@pytest.mark.req("V1-MGR-04")
def test_the_api_drives_the_whole_interview_and_errors_come_from_the_catalogue(tmp_path):
    client, _ = _client(tmp_path)
    assert client.get("/api/v1/install/state").json()["stage"] == "preflight"
    client.post("/api/v1/install/preflight", json={})
    assert client.post("/api/v1/install/preflight/continue").json()["stage"] == "farm"
    bad = client.post("/api/v1/install/farm", json={"farm": "both", "workspace_name": "x"})
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "REQUEST_INVALID"
    assert bad.json()["error"]["detail"] == "farm"
    r = client.post("/api/v1/install/farm", json={"farm": "legacy_farm", "workspace_name": "Shop"})
    assert r.json()["stage"] == "access"
    r = client.post("/api/v1/install/access", json={"away_from_home": False, "hub_hostname": "localhost"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "INTERVIEW_ANSWER_INVALID"
    assert r.json()["error"]["check"]
    r = client.post(
        "/api/v1/install/access", json={"away_from_home": False, "hub_hostname": "hub.example.test"}
    )
    r = client.post(
        "/api/v1/install/components",
        json={
            "answers": {
                "database": {"choice": "need"},
                "spoolman": {"choice": "need"},
                "auth": {"choice": "need"},
                "proxy": {"choice": "need"},
            }
        },
    )
    assert r.json()["stage"] == "steps"


@pytest.mark.req("V1-FARM-01")
def test_the_farm_question_offers_exactly_one_farm_and_says_what_it_means(tmp_path):
    installer, *_ = make_installer(tmp_path)
    farm = installer.view()["farm"]
    assert farm["choices"] == ["legacy_farm", "openprinthq"]
    assert "You can change it until you install" in farm["notes"]["permanent"]
    assert "Once the hub is set up the farm is fixed" in farm["notes"]["permanent"]
    assert "Only OpenPrintHQ can ever move to hosting" in farm["notes"]["hosting"]


@pytest.mark.req("V1-FARM-03")
def test_once_the_hub_is_set_up_changing_the_farm_is_refused(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _to_components(installer)
    installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "auth": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="skip"),
        }
    )
    installer.start_apply(background=False)
    view = installer.view()
    assert view["stage"] == "summary" and view["farm"]["locked"] is True
    with pytest.raises(InstallerError) as excinfo:
        installer.answer_farm(Farm.LEGACY_FARM, "Test workshop")
    assert _code(excinfo) == "FARM_LOCKED"


@pytest.mark.req("V1-SPOOL-03")
def test_skipping_spoolman_says_what_the_hub_loses(tmp_path):
    installer, *_ = make_installer(tmp_path)
    questions = {q["name"]: q for q in installer.view()["components"]["questions"]}
    assert questions["spoolman"]["choices"] == ["have", "need", "skip"]
    consequence = questions["spoolman"]["skip_consequence"]
    assert "no filament inventory" in consequence
    assert "deduction of filament" in consequence
    assert questions["database"]["skip_consequence"] == ""
    assert "skip" not in questions["database"]["choices"]


# The database steps


def _to_database_step(tmp_path, method, pg=None):
    installer, driver, hub, pg = make_installer(tmp_path, pg=pg)
    _to_components(installer)
    installer.answer_components(
        {
            "database": ComponentChoice(choice="have", method=method),
            "auth": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="skip"),
        }
    )
    return installer, pg


@pytest.mark.req("V1-DB-02")
def test_adopting_postgres_creates_the_hubs_database_and_user_and_never_keeps_the_admin_password(tmp_path):
    installer, pg = _to_database_step(tmp_path, "adopt")
    view = installer.verify_step("database.adopt", ADOPT)
    step = view["steps"][0]
    assert step["result"]["status"] == "passed", step["result"]
    assert step["result"]["detail"] == "postgresql://artisanhub@db.example.test:5432/artisanhub"
    assert pg.databases["artisanhub"] == "artisanhub"
    password = pg.roles["artisanhub"][0]
    # Verified by writing and reading a table as the hub's own user.
    assert ("artisanhub", "artisanhub") in pg.connections
    assert any(s.startswith("INSERT INTO") for s in pg.statements)

    secrets = installer.store.load_secrets()
    assert secrets.get(comp.DATABASE_PASSWORD) == password
    assert "admin-pw" not in secrets.to_dict().values()
    on_disk = "".join(p.read_text() for p in installer.settings.data_dir.iterdir() if p.is_file())
    assert "admin-pw" not in on_disk

    plan = installer.start_apply(background=False)["plan"]
    assert plan["components"]["database"] == {
        "mode": "connect",
        "url": "postgresql://artisanhub@db.example.test:5432/artisanhub",
        "secret_refs": {"password": comp.DATABASE_PASSWORD},
        "options": {},
    }


@pytest.mark.req("V1-DB-02")
def test_adopting_with_a_wrong_or_unprivileged_login_fails_with_its_code(tmp_path):
    installer, pg = _to_database_step(tmp_path, "adopt")
    view = installer.verify_step("database.adopt", {**ADOPT, "admin_password": "wrong"})
    assert view["steps"][0]["result"]["error"]["code"] == "DB_AUTH_FAILED"
    pg.roles["plain"] = ("plain-pw", False)
    view = installer.verify_step(
        "database.adopt", {**ADOPT, "admin_user": "plain", "admin_password": "plain-pw"}
    )
    assert view["steps"][0]["result"]["error"]["code"] == "DB_NOT_PRIVILEGED"
    pg.up = False
    view = installer.verify_step("database.adopt", ADOPT)
    assert view["steps"][0]["result"]["error"]["code"] == "DB_UNREACHABLE"
    view = installer.verify_step("database.adopt", {**ADOPT, "database": "Bad Name"})
    assert view["steps"][0]["result"]["error"]["code"] == "DB_NAME_INVALID"
    assert not installer.store.load_secrets().has(comp.DATABASE_PASSWORD)


@pytest.mark.req("V1-DB-02")
def test_adopting_again_reuses_the_hubs_password_rather_than_changing_it(tmp_path):
    installer, pg = _to_database_step(tmp_path, "adopt")
    installer.verify_step("database.adopt", ADOPT)
    first = pg.roles["artisanhub"][0]
    installer.verify_step("database.adopt", ADOPT)
    assert pg.roles["artisanhub"][0] == first


@pytest.mark.req("V1-DB-03")
def test_a_database_made_by_hand_is_verified_by_writing_and_reading_a_table(tmp_path):
    pg = FakePostgres()
    pg.roles["shopdb"] = ("hand-made", False)
    pg.databases["shopdb"] = "shopdb"
    installer, pg = _to_database_step(tmp_path, "manual", pg)
    step = installer.view()["steps"][0]
    assert "CREATE DATABASE artisanhub OWNER artisanhub;" in step["explain"]
    values = {"host": "db.example.test", "database": "shopdb", "user": "shopdb", "password": "nope"}
    view = installer.verify_step("database.manual", values)
    assert view["steps"][0]["result"]["error"]["code"] == "DB_AUTH_FAILED"
    assert not installer.store.load_secrets().has(comp.DATABASE_PASSWORD)
    view = installer.verify_step("database.manual", {**values, "password": "hand-made"})
    assert view["steps"][0]["result"]["status"] == "passed"
    assert installer.store.load_secrets().get(comp.DATABASE_PASSWORD) == "hand-made"
    assert ("shopdb", "shopdb") in pg.connections


@pytest.mark.req("V1-DB-03")
def test_a_hand_made_database_the_user_cannot_write_to_fails(tmp_path):
    pg = FakePostgres()
    pg.roles["reader"] = ("pw", False)
    pg.databases["shopdb"] = "postgres"
    installer, pg = _to_database_step(tmp_path, "manual", pg)
    values = {"host": "db.example.test", "database": "shopdb", "user": "reader", "password": "pw"}
    view = installer.verify_step("database.manual", values)
    assert view["steps"][0]["result"]["error"]["code"] == "DB_CHECK_FAILED"


@pytest.mark.req("V1-MGR-04")
def test_required_steps_must_pass_before_apply(tmp_path):
    installer, pg = _to_database_step(tmp_path, "adopt")
    with pytest.raises(InstallerError) as excinfo:
        installer.start_apply(background=False)
    assert _code(excinfo) == "STEP_REQUIRED_NOT_PASSED"
    with pytest.raises(InstallerError) as excinfo:
        installer.defer_step("database.adopt")
    assert _code(excinfo) == "STEP_NOT_DEFERRABLE"


# Spoolman


def _spoolman_http(status: int, body):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/info"
        return httpx.Response(status, json=body)

    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


@pytest.mark.req("V1-SPOOL-02")
@pytest.mark.parametrize(
    "status, body, code",
    [
        (200, {"version": "0.27.1"}, None),
        (200, {"hello": 1}, "SPOOL_NOT_SPOOLMAN"),
        (404, {}, "SPOOL_NOT_SPOOLMAN"),
    ],
)
def test_connecting_spoolman_checks_its_api(tmp_path, status, body, code):
    from manager.steps.base import StepContext, evaluate_step

    ctx = StepContext(data_dir=tmp_path, http=_spoolman_http(status, body))
    result = evaluate_step("spoolman.connect", {"url": "http://spool.example.test:7912/"}, ctx)
    assert result.error_code == code
    if code is None:
        assert dict(result.outputs) == {"url": "http://spool.example.test:7912"}


@pytest.mark.req("V1-SPOOL-02")
def test_an_unreachable_spoolman_or_a_bare_host_fails(tmp_path):
    from manager.steps.base import StepContext, evaluate_step

    def refuse(request):
        raise httpx.ConnectError("refused")

    ctx = StepContext(data_dir=tmp_path, http=lambda: httpx.Client(transport=httpx.MockTransport(refuse)))
    assert evaluate_step("spoolman.connect", {"url": "http://spool.example.test"}, ctx).error_code == (
        "SPOOL_UNREACHABLE"
    )
    assert (
        evaluate_step("spoolman.connect", {"url": "spool.example.test"}, ctx).error_code
        == "SPOOL_UNREACHABLE"
    )


@pytest.mark.req("V1-SPOOL-03")
def test_a_skipped_spoolman_is_neither_installed_nor_connected(tmp_path):
    installer, driver, hub, _ = make_installer(tmp_path)
    _to_components(installer)
    installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "auth": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="skip"),
        }
    )
    view = installer.start_apply(background=False)
    assert view["plan"]["components"]["spoolman"]["mode"] == Mode.SKIP.value
    assert not any("spoolman" in name for name in driver.containers)
    assert hub.connections == {}


@pytest.mark.req("V1-FARM-01")
def test_each_farm_has_a_description_that_says_who_installs_it(tmp_path):
    installer, *_ = make_installer(tmp_path)
    farm = installer.view()["farm"]
    descriptions = farm["descriptions"]
    assert set(descriptions) == set(farm["choices"])
    # Legacy farm is only ever one you run (decision 126); OpenPrintHQ the installer can install, or the hub
    # connects to one you run (decision 121).
    assert "The installer does not install" in descriptions["legacy_farm"]
    assert "you run" in descriptions["legacy_farm"]
    assert "The installer can install ArtisanHub Farm" in descriptions["openprinthq"]
    assert "you already run" in descriptions["openprinthq"]
    assert "Self-hosted only" in descriptions["legacy_farm"]
    assert "hosting later" in descriptions["openprinthq"]
    assert "first team" in farm["workspace_help"]


@pytest.mark.req("V1-MGR-04")
def test_the_view_gives_authentiks_default_name_and_every_name_served(tmp_path):
    installer, *_ = make_installer(tmp_path)
    assert installer.view()["access"]["auth_default_hostname"] is None
    _to_components(installer)
    access = installer.view()["access"]
    assert access["auth_default_hostname"] == "auth.example.test"
    assert access["hostnames"] == {"hub": "hub.example.test"}
    answers = {n: ComponentChoice(choice="need") for n in ("database", "spoolman", "auth", "proxy")}
    installer.answer_components(answers)
    assert installer.view()["access"]["hostnames"] == {"hub": "hub.example.test", "auth": "auth.example.test"}
    answers["auth"] = ComponentChoice(choice="need", hostname="Login.Example.Test")
    installer.answer_components(answers)
    view = installer.view()
    assert view["access"]["hostnames"]["auth"] == "login.example.test"
    # The plan serves exactly the names the view lists.
    installer.start_apply(background=False)
    view = installer.view()
    assert view["plan"]["hostnames"] == view["access"]["hostnames"]

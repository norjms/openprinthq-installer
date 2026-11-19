"""The interview state machine and its API (V1-MGR-04), and the steps it runs: the database
(V1-DB-02, V1-DB-03), Spoolman (V1-SPOOL-02, V1-SPOOL-03) and the farm (V1-FARM-03)."""

import httpx
import pytest

from manager import components as comp
from manager import interview as iv
from manager.errors import InstallerError
from manager.interview import ComponentChoice, Stage
from manager.main import create_app
from manager.plan import Farm
from tests.support.api import signed_in
from tests.support.samples import check_golden
from tests.support.v1 import FakePostgres, make_installer

ADOPT = {"host": "db.example.test", "admin_user": "postgres", "admin_password": "admin-pw"}


def _to_components(installer):
    installer.preflight(None)
    installer.answer_access(False, "hub.example.test", "Test workshop")
    installer.continue_preflight()


def _code(excinfo) -> str:
    return excinfo.value.code


@pytest.mark.req("V1-MGR-04")
def test_the_interview_runs_in_order_and_refuses_questions_out_of_turn(tmp_path):
    installer, *_ = make_installer(tmp_path)
    # B34: the hub is named first, then this machine is checked.
    assert installer.view()["stage"] == "access"
    assert installer.view()["stages"][:2] == ["access", "preflight"]
    assert installer.view()["stages"] == [s.value for s in Stage]
    assert "farm" not in installer.view()["stages"]
    with pytest.raises(InstallerError) as excinfo:
        installer.continue_preflight()
    assert _code(excinfo) == "INTERVIEW_WRONG_STAGE"
    with pytest.raises(InstallerError) as excinfo:
        installer.start_apply(background=False)
    assert _code(excinfo) == "INTERVIEW_WRONG_STAGE"
    view = installer.answer_access(False, "Hub.Example.Test.", "Test workshop")
    assert view["access"]["hub_hostname"] == "hub.example.test"
    assert view["stage"] == "preflight"
    with pytest.raises(InstallerError) as excinfo:
        installer.continue_preflight()
    assert _code(excinfo) == "PRE_NOT_RUN"
    installer.preflight(None)
    assert installer.continue_preflight()["stage"] == "components"
    view = installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="need"),
        }
    )
    assert view["stage"] == "steps"
    assert [s["id"] for s in view["steps"]] == ["owner.account", "auth.signin", "backup.setup"]


@pytest.mark.req("V1-MGR-04")
def test_going_back_keeps_answers_and_changed_answers_drop_stale_steps(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _to_components(installer)
    view = installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="have"),
        }
    )
    assert [s["id"] for s in view["steps"]] == [
        "owner.account",
        "spoolman.connect",
        "auth.signin",
        "backup.setup",
    ]
    view = installer.go_back(Stage.ACCESS)
    assert view["stage"] == "access" and view["access"]["shop_name"] == "Test workshop"
    with pytest.raises(InstallerError) as excinfo:
        installer.go_back(Stage.SUMMARY)
    assert _code(excinfo) == "INTERVIEW_WRONG_STAGE"
    installer.answer_access(True, "hub.example.test", "Test workshop")
    # Back past the check, it is shown again with its results kept; continuing needs no new run.
    assert installer.view()["stage"] == "preflight"
    installer.continue_preflight()
    view = installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="need"),
        }
    )
    # Used away from home now, so the check from outside joins; the Spoolman step went with its answer.
    # With Cloudflare offered for the public name (V2-CF-01), optional, so it holds nothing up.
    assert [s["id"] for s in view["steps"]] == [
        "owner.account",
        "auth.signin",
        "dns.cloudflare",
        "reach.outside",
        "backup.setup",
    ]


@pytest.mark.req("V1-MGR-04")
def test_a_component_answer_is_checked_against_its_choices(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _to_components(installer)
    with pytest.raises(InstallerError) as excinfo:
        installer.answer_components(
            {
                "database": ComponentChoice(choice="skip"),
                "proxy": ComponentChoice(choice="need"),
                "spoolman": ComponentChoice(choice="need"),
            }
        )
    assert _code(excinfo) == "COMPONENT_NOT_SKIPPABLE"
    with pytest.raises(InstallerError) as excinfo:
        installer.answer_components(
            {
                "proxy": ComponentChoice(choice="need"),
                "spoolman": ComponentChoice(choice="need"),
            }
        )
    assert _code(excinfo) == "INTERVIEW_ANSWER_INVALID"
    with pytest.raises(InstallerError) as excinfo:
        installer.answer_components(
            {
                "database": ComponentChoice(choice="have"),
                "proxy": ComponentChoice(choice="need"),
                "spoolman": ComponentChoice(choice="need"),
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
    assert client.get("/api/v1/install/state").json()["stage"] == "access"
    # There is no farm question: OpenPrintHQ Farm is the only farm.
    assert client.post("/api/v1/install/farm", json={"farm": "openprinthq"}).status_code == 404
    r = client.post(
        "/api/v1/install/access",
        json={"away_from_home": False, "hub_hostname": "localhost", "shop_name": "Shop"},
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "INTERVIEW_ANSWER_INVALID"
    assert r.json()["error"]["check"]
    r = client.post(
        "/api/v1/install/access",
        json={"away_from_home": False, "hub_hostname": "hub.example.test", "shop_name": "Shop"},
    )
    assert r.json()["stage"] == "preflight"
    client.post("/api/v1/install/preflight", json={})
    assert client.post("/api/v1/install/preflight/continue").json()["stage"] == "components"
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
def test_there_is_no_farm_question_and_openprinthq_farm_is_always_asked_about(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = installer.view()
    assert "farm" not in view and "farm" not in view["stages"]
    assert "openprinthq" in [q["name"] for q in view["components"]["questions"]]
    # B27 (round 39): the shop's name is asked beside the hub's name, and never called a first team.
    assert "first team" not in view["access"]["shop_name_help"]
    _to_components(installer)
    installer.answer_components(
        {
            "database": ComponentChoice(choice="need"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="need"),
        }
    )
    assert iv.build_plan(installer.load()).farm is Farm.OPENPRINTHQ


@pytest.mark.req("V1-FARM-03")
def test_an_interview_saved_at_the_old_farm_question_goes_on_with_openprinthq_farm(tmp_path):
    installer, *_ = make_installer(tmp_path)
    raw = installer.load().model_dump(mode="json")
    raw.update(stage="farm", farm="legacy_farm")
    state = iv.InterviewState.model_validate(raw)
    assert (state.stage, state.farm) == (Stage.ACCESS, Farm.OPENPRINTHQ)


@pytest.mark.req("V1-SPOOL-03")
def test_spoolman_is_always_part_of_the_installation_installed_or_the_users_own(tmp_path):
    installer, *_ = make_installer(tmp_path)
    questions = {q["name"]: q for q in installer.view()["components"]["questions"]}
    assert questions["spoolman"]["choices"] == ["have", "need"]
    assert "skip" not in questions["database"]["choices"]


# The database steps


def _to_database_step(tmp_path, method, pg=None):
    installer, driver, hub, pg = make_installer(tmp_path, pg=pg)
    _to_components(installer)
    installer.answer_components(
        {
            "database": ComponentChoice(choice="have", method=method),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="need"),
        }
    )
    return installer, pg


@pytest.mark.req("V1-DB-02")
def test_adopting_postgres_creates_the_hubs_database_and_user_and_never_keeps_the_admin_password(tmp_path):
    installer, pg = _to_database_step(tmp_path, "adopt")
    view = installer.verify_step("database.adopt", ADOPT)
    step = view["steps"][1]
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
    assert view["steps"][1]["result"]["error"]["code"] == "DB_AUTH_FAILED"
    pg.roles["plain"] = ("plain-pw", False)
    view = installer.verify_step(
        "database.adopt", {**ADOPT, "admin_user": "plain", "admin_password": "plain-pw"}
    )
    assert view["steps"][1]["result"]["error"]["code"] == "DB_NOT_PRIVILEGED"
    pg.up = False
    view = installer.verify_step("database.adopt", ADOPT)
    assert view["steps"][1]["result"]["error"]["code"] == "DB_UNREACHABLE"
    view = installer.verify_step("database.adopt", {**ADOPT, "database": "Bad Name"})
    assert view["steps"][1]["result"]["error"]["code"] == "DB_NAME_INVALID"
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
    step = installer.view()["steps"][1]
    assert "CREATE DATABASE artisanhub OWNER artisanhub;" in step["explain"]
    values = {"host": "db.example.test", "database": "shopdb", "user": "shopdb", "password": "nope"}
    view = installer.verify_step("database.manual", values)
    assert view["steps"][1]["result"]["error"]["code"] == "DB_AUTH_FAILED"
    assert not installer.store.load_secrets().has(comp.DATABASE_PASSWORD)
    view = installer.verify_step("database.manual", {**values, "password": "hand-made"})
    assert view["steps"][1]["result"]["status"] == "passed"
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
    assert view["steps"][1]["result"]["error"]["code"] == "DB_CHECK_FAILED"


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
def test_spoolman_cannot_be_skipped(tmp_path):
    installer, driver, hub, _ = make_installer(tmp_path)
    _to_components(installer)
    with pytest.raises(InstallerError) as excinfo:
        installer.answer_components(
            {
                "database": ComponentChoice(choice="need"),
                "proxy": ComponentChoice(choice="need"),
                "spoolman": ComponentChoice(choice="skip"),
            }
        )
    assert _code(excinfo) == "COMPONENT_NOT_SKIPPABLE"


@pytest.mark.req("V1-MGR-04")
def test_the_view_gives_authelias_address_and_every_name_served(tmp_path):
    installer, *_ = make_installer(tmp_path)
    assert installer.view()["access"]["auth_url"] is None
    _to_components(installer)
    access = installer.view()["access"]
    assert access["auth_url"] == "https://hub.example.test/authelia"
    assert access["hostnames"] == {"hub": "hub.example.test"}
    answers = {n: ComponentChoice(choice="need") for n in ("database", "spoolman", "proxy")}
    installer.answer_components(answers)
    # One name, whatever is installed (decision 133).
    assert installer.view()["access"]["hostnames"] == {"hub": "hub.example.test"}
    # The plan serves exactly the names the view lists.
    installer.start_apply(background=False)
    view = installer.view()
    assert view["plan"]["hostnames"] == view["access"]["hostnames"]


@pytest.mark.req("V1-MGR-04")
def test_an_interview_saved_at_the_check_before_the_hub_was_named_goes_back_to_the_hub(tmp_path):
    # B34: saved by an older installer, when the check came first and the hub was not named yet.
    from manager import interview as iv

    state = iv.load_state({"install_id": "hub-0000aaaa", "stage": "preflight"})
    assert state.stage is Stage.ACCESS
    named = iv.load_state(
        {"install_id": "hub-0000aaaa", "stage": "preflight", "hub_hostname": "hub.example.test"}
    )
    assert named.stage is Stage.PREFLIGHT


@pytest.mark.req("V1-MGR-04")
def test_the_hub_step_recommends_cloudflare_and_says_any_other_dns_is_by_hand(tmp_path):
    # B34: said once, where the hub is named.
    installer, *_ = make_installer(tmp_path)
    help_ = installer.view()["access"]["dns_help"]
    text = " ".join(help_["paragraphs"])
    assert "Cloudflare" in help_["title"]
    assert "registrar" in text and "no markup" in text
    assert "by hand" in text

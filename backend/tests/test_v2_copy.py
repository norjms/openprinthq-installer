"""What the screens say, from the review of sha-3104f1b (B27 to B32, round 39)."""

import re

import pytest

from manager import components as comp
from manager import interview as iv
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from manager.plan import Farm
from tests.support.v1 import FakePostgres, make_installer

ADOPT = {"host": "db.example.test", "admin_user": "postgres", "admin_password": "admin-pw"}


def _questions(installer) -> dict:
    return {q["name"]: q for q in installer.view()["components"]["questions"]}


def _to_components(installer, farm=Farm.OPENPRINTHQ, shop="Artisan Prints"):
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(farm)
    installer.answer_access(False, "hub.example.test", shop)


@pytest.mark.req("V2-COPY-01")
def test_the_shops_name_is_asked_beside_the_hubs_name_and_is_never_a_team(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = installer.view()
    assert "workspace_name" not in view["farm"] and "workspace_help" not in view["farm"]
    assert "first team" not in view["access"]["shop_name_help"]
    assert "shop" in view["access"]["shop_name_help"]
    _to_components(installer, shop="  Artisan Prints ")
    assert installer.view()["access"]["shop_name"] == "Artisan Prints"
    with pytest.raises(InstallerError) as excinfo:
        installer.answer_access(False, "hub.example.test", "   ")
    assert excinfo.value.code == "INTERVIEW_ANSWER_INVALID"


@pytest.mark.req("V2-COPY-02")
def test_the_database_is_named_postgresql_with_the_version_from_the_pinned_image(tmp_path):
    version = re.match(r"postgres:([\d.]+)-", comp.POSTGRES_IMAGE).group(1)
    assert comp.POSTGRES_VERSION == version
    assert comp.POSTGRES_MIN_MAJOR == int(version.split(".")[0])
    installer, *_ = make_installer(tmp_path)
    _to_components(installer)
    db = _questions(installer)["database"]
    assert "PostgreSQL" in db["title"]
    assert f"PostgreSQL {version}" in db["about"]
    assert f"version {comp.POSTGRES_MIN_MAJOR} or newer" in db["about"]


@pytest.mark.req("V2-COPY-02")
@pytest.mark.parametrize("version_num, passes", [(150008, False), (160004, True), (170002, True)])
def test_a_postgresql_the_user_runs_must_be_the_supported_major_or_newer(tmp_path, version_num, passes):
    pg = FakePostgres(version_num=version_num)
    installer, *_ = make_installer(tmp_path, pg=pg)
    _to_components(installer)
    installer.answer_components(
        {
            "database": ComponentChoice(choice="have", method="adopt"),
            "proxy": ComponentChoice(choice="need"),
            "spoolman": ComponentChoice(choice="need"),
        }
    )
    result = installer.verify_step("database.adopt", ADOPT)["steps"][1]["result"]
    if passes:
        assert result["status"] == "passed", result
    else:
        assert result["error"]["code"] == "DB_VERSION_TOO_OLD"
        assert f"{comp.POSTGRES_MIN_MAJOR} or newer" in str(result)
        # Refused before anything was written.
        assert not any(s.startswith("CREATE TABLE") for s in pg.statements)


def _user_facing_texts(installer) -> str:
    view = installer.view()
    parts = [str(view["farm"]), str(view["access"].get("shop_name_help"))]
    for q in view["components"]["questions"]:
        parts += [q["title"], q.get("about", ""), q.get("skip_consequence", ""), str(q.get("labels", {}))]
    return "\n".join(parts)


@pytest.mark.req("V2-COPY-03")
def test_openprinthq_is_named_once_in_the_line_saying_artisanhub_farm_is_a_fork_of_it(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _to_components(installer)
    texts = _user_facing_texts(installer)
    assert texts.count("OpenPrintHQ") == 1
    assert "ArtisanHub Farm is a fork of OpenPrintHQ" in iv.FARM_DESCRIPTIONS["openprinthq"]
    assert "OpenPrintHQ" not in iv.FARM_NOTES["hosting"]
    assert comp.COMPONENTS["openprinthq"].title.startswith("ArtisanHub Farm")


@pytest.mark.req("V2-COPY-03")
def test_no_error_message_names_openprinthq():
    from manager.errors import catalogue

    for code, entry in catalogue().items():
        text = " ".join([entry.message, *entry.check])
        assert "OpenPrintHQ" not in text, code


@pytest.mark.req("V2-COPY-04")
def test_the_email_row_says_why_resend_and_what_its_free_plan_covers(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _to_components(installer)
    about = _questions(installer)["mail"]["about"]
    assert "no mail server to run" in about
    assert "free plan" in about and "3,000 emails a month" in about and "100 a day" in about

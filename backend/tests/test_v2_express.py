"""The express install (B47): one page, every component, then the install. Fakes only."""

import pytest

from manager import components as comp
from manager.interview import ExpressAnswers
from tests.support.v1 import LOGIN, make_installer
from tests.test_v1_backup import FOLDER, PASS

SHOP = "shop.workshop.example"


def _answers(**changes):
    values = {
        "shop_name": "Test workshop",
        "hub_hostname": "hub.workshop.lan",
        "away_from_home": False,
        "store_hostname": SHOP,
        "store_public": False,
        "username": LOGIN["username"],
        "name": LOGIN["name"],
        "email": LOGIN["email"],
        "password": LOGIN["password"],
        "backup_folder": FOLDER,
        "backup_passphrase": PASS,
        "start": False,
    }
    return ExpressAnswers(**{**values, **changes})


def _step(view, step_id):
    return next(s for s in view["steps"] if s["id"] == step_id)


@pytest.mark.req("V2-EXPRESS-01")
def test_express_answers_everything_on_one_page_with_every_component(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = installer.express(_answers())
    assert view["express"] == {"stopped_at": None}
    assert view["stage"] == "steps"
    answers = view["components"]["answers"]
    # Every component but the desktop apps besides OrcaSlicer, each chosen on its own (manager.desktop_apps).
    others = {a for a in comp.APP_CATALOG if a != "orcaslicer"}
    assert {name for name, a in answers.items() if a["choice"] == "need"} == set(comp.COMPONENTS) - others
    assert all(answers[a]["choice"] == "skip" for a in others)
    assert answers["store"]["hostname"] == SHOP and answers["store"]["store_title"] == "Test workshop"
    assert answers["store"]["store_email"] == LOGIN["email"]
    for step_id in ("owner.account", "backup.setup"):
        assert _step(view, step_id)["result"]["status"] == "passed", step_id
    # Blank, an optional step is left for the step-by-step screens, as it would be there.
    assert _step(view, "mail.resend")["result"]["status"] != "passed"
    assert LOGIN["password"] not in str(view) and PASS not in str(view)


@pytest.mark.req("V2-EXPRESS-01")
def test_express_stops_where_a_check_fails_and_the_screens_carry_on_from_there(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = installer.express(_answers(password="too-short", start=True))
    assert view["express"] == {"stopped_at": "owner.account"}
    assert view["stage"] == "steps"
    assert _step(view, "owner.account")["result"]["error"]["code"] == "LOGIN_PASSWORD_WEAK"
    assert _step(view, "backup.setup")["result"]["status"] != "passed"
    view = installer.verify_step("owner.account", dict(LOGIN))
    assert _step(view, "owner.account")["result"]["status"] == "passed"


@pytest.mark.req("V2-EXPRESS-01")
def test_express_is_one_call_of_the_install_api_that_takes_only_its_answers(tmp_path):
    from pydantic import ValidationError

    from manager.api.install import router

    route = next(r for r in router.routes if r.path == "/api/v1/install/express")
    assert route.methods == {"POST"} and route.status_code == 202
    with pytest.raises(ValidationError):
        ExpressAnswers(**{**_answers().model_dump(), "surprise": 1})
    with pytest.raises(ValidationError):
        ExpressAnswers(**{**_answers().model_dump(), "email": "not-an-address"})

"""The person's own login and everything asked before the install (V2-OWNER-01 to V2-OWNER-03). Fakes
only."""

import threading

import pytest

from manager import components as comp
from manager.interview import ComponentChoice
from manager.plan import Farm
from tests.support.v1 import LOGIN, FakeLldap, make_installer

NEED = ComponentChoice(choice="need")


def _step(view, step_id):
    return next(s for s in view["steps"] if s["id"] == step_id)


def _to_steps(installer, away=False, **more):
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.LEGACY_FARM, "Login workshop")
    installer.answer_access(away, "hub.workshop.example" if away else "hub.workshop.lan")
    return installer.answer_components({"database": NEED, "proxy": NEED, "spoolman": NEED, **more})


@pytest.mark.req("V2-OWNER-01")
def test_the_login_comes_first_and_is_checked_before_anything_is_installed(tmp_path):
    installer, *_ = make_installer(tmp_path)
    view = _to_steps(installer)
    assert view["steps"][0]["id"] == "owner.account" and not view["steps"][0]["after_apply"]
    assert "owner.account" in view["pending"]["blocking"]

    def code(**changes):
        result = _step(installer.verify_step("owner.account", {**LOGIN, **changes}), "owner.account")[
            "result"
        ]
        return result.get("error", {}).get("code")

    assert code(username="1ada") == "LOGIN_USERNAME_INVALID"
    assert code(username="ada lovelace") == "LOGIN_USERNAME_INVALID"
    assert code(username="ab") == "LOGIN_USERNAME_INVALID"
    assert code(username="admin") == "LOGIN_USERNAME_RESERVED"
    assert code(username="authelia") == "LOGIN_USERNAME_RESERVED"
    assert code(email="not-an-address") == "LOGIN_EMAIL_INVALID"
    assert code(password_again="something-else-entirely") == "LOGIN_PASSWORD_MISMATCH"
    assert not installer.store.load_secrets().has(comp.OWNER_PASSWORD)
    assert code(password="too-short", password_again="too-short") == "LOGIN_PASSWORD_WEAK"
    view = installer.verify_step("owner.account", dict(LOGIN))
    assert _step(view, "owner.account")["result"]["status"] == "passed"
    assert "owner.account" not in view["pending"]["blocking"]
    # The password is kept encrypted, never in the state or what the screens get.
    assert installer.store.load_secrets().get(comp.OWNER_PASSWORD) == LOGIN["password"]
    assert LOGIN["password"] not in str(view)
    assert LOGIN["password"] not in (installer.settings.data_dir / "interview.json").read_text()


@pytest.mark.req("V2-OWNER-01")
def test_the_install_makes_the_login_everywhere_then_forgets_the_password(tmp_path):
    fake = FakeLldap()
    installer, *_ = make_installer(tmp_path, auth=fake)
    _to_steps(installer)
    installer.verify_step("owner.account", {**LOGIN, "username": "james", "name": "James  Norman"})
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    plan = installer.load().plan
    assert plan.components["auth"].options == {
        "owner": "james",
        "owner_name": "James Norman",
        "owner_email": LOGIN["email"],
    }
    assert fake.users["james"] == LOGIN["email"] and fake.passwords["james"] == LOGIN["password"]
    assert {"hub-admins", "hub-users"} <= {g for g, members in fake.groups.items() if "james" in members}
    assert "owner" not in fake.users
    assert not installer.store.load_secrets().has(comp.OWNER_PASSWORD)
    # Applying again leaves the password as it is: the installer no longer has it.
    fake.passwords["james"] = "changed-by-the-person"
    from manager.apply.runner import run_apply

    assert run_apply(plan, installer.apply_env(), None)["state"] == "done"
    assert fake.passwords["james"] == "changed-by-the-person"


@pytest.mark.req("V2-OWNER-02")
def test_the_accounts_to_make_first_follow_the_choices(tmp_path):
    from tests.test_v2_store import shop

    installer, *_ = make_installer(tmp_path)
    view = _to_steps(installer)
    accounts = view["accounts"]
    assert accounts["seen"] is False
    # At home with no store and no email: only somewhere off this machine for backups, which is optional.
    assert [(a["id"], a["required"]) for a in accounts["needed"]] == [("backups", False)]
    view = installer.see_accounts()
    assert view["accounts"]["seen"] is True

    from manager.interview import Stage

    installer.go_back(Stage.COMPONENTS)
    view = installer.answer_components(
        {
            "database": NEED,
            "proxy": NEED,
            "spoolman": NEED,
            "mail": NEED,
            "store": shop(store_public=True, store_tunnel=True),
        }
    )
    assert view["accounts"]["seen"] is False
    needed = {a["id"]: a for a in view["accounts"]["needed"]}
    assert list(needed) == ["cloudflare", "resend", "backups", "payments"]
    assert needed["cloudflare"]["required"] and needed["resend"]["required"]
    assert not needed["payments"]["required"]
    assert any("Account, Cloudflare Tunnel, Edit" in line for line in needed["cloudflare"]["todo"])
    assert needed["cloudflare"]["link"].startswith("https://dash.cloudflare.com/")


@pytest.mark.req("V2-OWNER-03")
def test_backups_are_asked_before_the_install_and_can_still_change_after(tmp_path):
    from tests.test_v1_backup import FOLDER, PASS

    installer, *_ = make_installer(tmp_path)
    view = _to_steps(installer)
    backup = _step(view, "backup.setup")
    assert not backup["after_apply"] and "backup.setup" in view["pending"]["blocking"]
    values = {"folder": FOLDER, "passphrase": PASS, "passphrase_again": PASS}
    view = installer.verify_step("backup.setup", values)
    assert _step(view, "backup.setup")["result"]["status"] == "passed"
    assert installer.start_apply(background=False)["apply"]["state"] == "done"
    view = installer.verify_step("backup.setup", {**values, "folder": FOLDER + "-2"})
    assert view["backup"]["folder"] == FOLDER + "-2"


@pytest.mark.req("V2-OWNER-03")
def test_left_for_later_backups_wait_on_the_summary(tmp_path):
    installer, *_ = make_installer(tmp_path)
    _to_steps(installer)
    installer.defer_step("backup.setup")
    view = installer.start_apply(background=False)
    assert "backup.setup" in view["pending"]["later"]


@pytest.mark.req("V2-OWNER-03")
def test_when_the_install_finishes_the_store_is_checked_and_the_first_backup_starts(tmp_path):
    from tests.test_v1_backup import FOLDER, PASS
    from tests.test_v2_store import SHOP, FakeWpCli, shop

    installer, driver, hub, _ = make_installer(tmp_path)
    installer._apply_overrides["wp_cli"] = FakeWpCli()  # noqa: SLF001
    hub.reachable.add(f"https://{SHOP}")
    _to_steps(installer, store=shop())
    installer.verify_step("owner.account", dict(LOGIN))
    installer.verify_step("backup.setup", {"folder": FOLDER, "passphrase": PASS, "passphrase_again": PASS})
    installer.start_apply(background=True)
    installer.wait(60)
    first = [t for t in threading.enumerate() if t.name == "first-backup"]
    for thread in first:
        thread.join(60)
    view = installer.view()
    assert view["stage"] == "summary"
    assert _step(view, "store.owner")["result"]["status"] == "passed"
    assert installer.store.load_backup().get("last", {}).get("state") == "done", installer.store.load_backup()

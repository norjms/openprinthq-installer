"""The store's updates (V2-UPD-01 to V2-UPD-03), against WP-CLI as a fake that keeps the store's versions and
its snapshots the way the script in store_files/updates.sh does."""

from datetime import datetime

import pytest

from manager import store, store_updates
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from tests.test_v2_mail import _installer, _transport
from tests.test_v2_store import FakeWpCli, shop


class FakeUpdates(FakeWpCli):
    """A store at WordPress 6.9.1 and WooCommerce 11.2.2, with the releases WP-CLI would offer."""

    def __init__(
        self, core_updates=(("6.9.2", "minor"),), woo_to="11.2.3", break_update=False, woo_branch=""
    ) -> None:
        super().__init__()
        self.core, self.woo = "6.9.1", "11.2.2"
        self.core_updates, self.woo_to = list(core_updates), woo_to
        # The newest release of the installed branch, which the script finds at WordPress.org.
        self.woo_branch = woo_branch
        self.break_update = break_update
        self.snapshots: dict[str, tuple[str, str]] = {}

    def __call__(self, plan, driver):
        base = super().__call__(plan, driver)

        def run(script, env):
            if script != store_updates.SCRIPT:
                return base(script, env)
            self.runs.append((script, dict(env)))
            action = env["AHI_DO"]
            if action == "check":
                lines = [f"AHI-CORE {self.core}"]
                lines += [f"AHI-CORE-UPDATE {v},{kind}" for v, kind in self.core_updates if v != self.core]
                newer = self.woo_to if self.woo_to and self.woo_to != self.woo else ""
                lines.append(f"AHI-PLUGIN woocommerce,{self.woo},{newer}")
                if self.woo_branch and self.woo_branch != self.woo:
                    lines.append(f"AHI-PLUGIN-BRANCH woocommerce,{self.woo_branch}")
                return store.CliResult(0, "\n".join(lines) + "\n")
            if action == "snapshot":
                self.snapshots[env["AHI_SNAP"]] = (self.core, self.woo)
                return store.CliResult(0, f"AHI-SNAPSHOT {env['AHI_SNAP']}\n")
            if action == "update":
                if env["AHI_CORE_TO"]:
                    self.core = env["AHI_CORE_TO"]
                for item in env["AHI_PLUGIN_TO"].split():
                    self.woo = item.split("=", 1)[1]
                if self.break_update:
                    return store.CliResult(0, "AHI-HOME 500\nAHI-UPDATED\n")
                return store.CliResult(0, "AHI-HOME 200\nAHI-UPDATED\n")
            if action == "rollback":
                self.core, self.woo = self.snapshots[env["AHI_SNAP"]]
                return store.CliResult(0, f"AHI-ROLLED-BACK {env['AHI_SNAP']}\n")
            return store.CliResult(1, "unknown action")

        return run

    def actions(self) -> list[str]:
        return [env["AHI_DO"] for script, env in self.runs if script == store_updates.SCRIPT]


def _installed(tmp_path, cli: FakeUpdates, store_choice=None):
    installer, driver, hub = _installer(tmp_path, _transport())
    installer._apply_overrides["wp_cli"] = cli  # noqa: SLF001
    hub.reachable.add("https://shop.workshop.lan")
    installer.preflight(None)
    installer.continue_preflight()
    from manager.plan import Farm

    installer.answer_farm(Farm.LEGACY_FARM, "Update workshop")
    installer.answer_access(False, "hub.workshop.lan")
    need = ComponentChoice(choice="need")
    installer.answer_components(
        {
            "database": need,
            "proxy": need,
            "spoolman": ComponentChoice(choice="need"),
            "store": store_choice or shop(hostname="shop.workshop.lan", store_public=False),
        }
    )
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"].get("error")
    return installer


@pytest.mark.req("V2-UPD-01")
def test_a_release_is_major_when_its_first_two_numbers_change():
    assert not store_updates.is_major("6.9.1", "6.9.2")
    assert store_updates.is_major("6.9.1", "7.0")
    assert not store_updates.is_major("11.2.2", "11.2.10")
    assert store_updates.is_major("11.2.2", "11.3.0")
    assert store_updates.is_major("11.2.2", "12.0.0")


@pytest.mark.req("V2-UPD-01", "V2-UPD-02")
def test_minor_releases_apply_after_a_snapshot_and_majors_wait_for_the_owner(tmp_path):
    cli = FakeUpdates(core_updates=(("7.0", "major"), ("6.9.2", "minor")), woo_to="11.3.0")
    installer = _installed(tmp_path, cli)
    journal = installer.store_update()
    last = journal["last"]
    assert last["state"] == "updated"
    assert [u["what"] for u in last["applied"]] == ["wordpress"] and cli.core == "6.9.2"
    assert [(u["what"], u["to"]) for u in last["held"]] == [("woocommerce", "11.3.0")]
    assert cli.actions() == ["check", "snapshot", "update"]
    assert journal["snapshot"]["name"] == last["snapshot"] and last["snapshot"] in cli.snapshots
    # The summary shows it; the owner applies the major one.
    assert installer.view()["store_updates"]["last"]["held"][0]["to"] == "11.3.0"
    journal = installer.store_update(include_major=True)
    assert cli.woo == "11.3.0" and cli.core == "7.0"


@pytest.mark.req("V2-UPD-01", "V2-UPD-02")
def test_while_a_major_release_waits_the_installed_branch_still_gets_its_patches(tmp_path):
    """WooCommerce 11.3.0 is out, so WP-CLI offers only it; 11.2.5, the newest of the 11.2 branch installed,
    still applies on its own, and 11.3.0 waits for the owner."""
    cli = FakeUpdates(core_updates=(), woo_to="11.3.0", woo_branch="11.2.5")
    installer = _installed(tmp_path, cli)
    last = installer.store_update()["last"]
    assert last["state"] == "updated"
    assert [(u["what"], u["to"]) for u in last["applied"]] == [
        ("woocommerce", "11.2.5")
    ] and cli.woo == "11.2.5"
    assert [(u["what"], u["to"]) for u in last["held"]] == [("woocommerce", "11.3.0")]
    # Taking the major release goes straight to it.
    cli.woo_branch = ""
    last = installer.store_update(include_major=True)["last"]
    assert [(u["what"], u["to"]) for u in last["applied"]] == [
        ("woocommerce", "11.3.0")
    ] and cli.woo == "11.3.0"


@pytest.mark.req("V2-UPD-01")
def test_the_patch_beside_a_major_release_is_not_applied_twice_when_both_are_taken(tmp_path):
    cli = FakeUpdates(core_updates=(), woo_to="11.3.0", woo_branch="11.2.5")
    installer = _installed(tmp_path, cli)
    last = installer.store_update(include_major=True)["last"]
    assert [(u["what"], u["to"]) for u in last["applied"]] == [("woocommerce", "11.3.0")]
    updates = [
        env for script, env in cli.runs if script == store_updates.SCRIPT and env["AHI_DO"] == "update"
    ]
    assert [env["AHI_PLUGIN_TO"] for env in updates] == ["woocommerce=11.3.0"]


@pytest.mark.req("V2-UPD-02")
def test_an_update_that_breaks_the_shop_is_rolled_back_at_once(tmp_path):
    cli = FakeUpdates(break_update=True)
    installer = _installed(tmp_path, cli)
    journal = installer.store_update()
    last = journal["last"]
    assert last["state"] == "rolled_back" and last["error"]["code"] == "STORE_UPDATE_FAILED"
    assert (cli.core, cli.woo) == ("6.9.1", "11.2.2")
    assert cli.actions() == ["check", "snapshot", "update", "rollback"]


@pytest.mark.req("V2-UPD-02")
def test_the_owner_can_roll_back_to_the_last_snapshot_once(tmp_path):
    cli = FakeUpdates()
    installer = _installed(tmp_path, cli)
    with pytest.raises(InstallerError) as excinfo:
        installer.store_rollback()
    assert excinfo.value.code == "STORE_NO_SNAPSHOT"
    installer.store_update()
    assert (cli.core, cli.woo) == ("6.9.2", "11.2.3")
    journal = installer.store_rollback()
    assert (cli.core, cli.woo) == ("6.9.1", "11.2.2")
    assert journal["last"]["state"] == "rolled_back_by_owner" and journal["snapshot"] is None


@pytest.mark.req("V2-UPD-01")
def test_the_nightly_check_runs_once_a_day_after_the_backup_hour(tmp_path):
    cli = FakeUpdates()
    installer = _installed(tmp_path, cli)
    early = datetime(2026, 11, 10, 2, 0).astimezone()
    late = datetime(2026, 11, 10, 4, 30).astimezone()
    assert installer.run_store_updates_once(early) is False
    assert installer.run_store_updates_once(late) is True
    assert installer.run_store_updates_once(late) is False
    assert installer.view()["store_updates"]["last"]["by"] == "schedule"
    assert cli.core == "6.9.2"


@pytest.mark.req("V2-UPD-03")
def test_a_store_the_installer_did_not_install_is_never_updated(tmp_path):
    cli = FakeUpdates()
    installer = _installed(tmp_path, cli, store_choice=ComponentChoice(choice="skip"))
    assert installer.view()["store_updates"] is None
    with pytest.raises(InstallerError) as excinfo:
        installer.store_update()
    assert excinfo.value.code == "STORE_NOT_MANAGED"
    assert installer.run_store_updates_once(datetime(2026, 11, 10, 5, 0).astimezone()) is False
    assert cli.actions() == []

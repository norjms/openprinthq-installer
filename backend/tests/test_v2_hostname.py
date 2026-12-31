"""The hub's name changed after the install (OPHQ-69). Fakes only."""

import pytest

from manager import components as comp
from manager import tls
from manager.errors import InstallerError
from tests.support.api import signed_in
from tests.test_v2_apps import _install

NEW = "print.lan"


@pytest.mark.req("V2-NAME-01")
def test_the_hub_gets_another_name_and_keeps_its_data(tmp_path):
    installer, driver, _ = _install(tmp_path)
    installer._name_taken = lambda name: True  # noqa: SLF001
    before = installer.load().plan
    volumes = set(driver.volumes)
    password = installer.store.load_secrets().get(comp.HUB_API_KEY)
    view = installer.change_hostname(" Print.LAN. ", background=False)
    assert view["apply"]["state"] == "done", view["apply"]
    state = installer.load()
    assert state.plan.hostnames["hub"] == state.hub_hostname == NEW != before.hostnames["hub"]
    hub = driver.containers[f"ahi-{before.install_id}-hub-hub"]
    assert dict(hub.spec.env)["HUB_PUBLIC_URL"] == f"https://{NEW}"
    secrets = installer.store.load_secrets()
    assert NEW in tls.describe(secrets.get(tls.HUB_CERT)).names
    # Nothing is made afresh, and the owner is asked to sign in at the new name.
    assert volumes <= set(driver.volumes) and secrets.get(comp.HUB_API_KEY) == password
    assert "auth.signin" in state.rerun
    # The same name again changes nothing.
    assert installer.change_hostname(NEW, background=False)["stage"] == "summary"


@pytest.mark.req("V2-NAME-01")
def test_a_name_that_leads_nowhere_changes_nothing_unless_asked(tmp_path):
    installer, *_ = _install(tmp_path)
    installer._name_taken = lambda name: False  # noqa: SLF001
    old = installer.load().plan.hostnames["hub"]
    for name, code in ((NEW, "HOSTNAME_NOT_FOUND"), ("hub", "INTERVIEW_ANSWER_INVALID")):
        with pytest.raises(InstallerError) as caught:
            installer.change_hostname(name, background=False)
        assert caught.value.code == code
    assert installer.load().plan.hostnames["hub"] == old
    installer.change_hostname(NEW, anyway=True, background=False)
    assert installer.load().plan.hostnames["hub"] == NEW


@pytest.mark.req("V2-NAME-01")
def test_after_a_change_that_failed_the_name_can_be_changed_back(tmp_path):
    installer, *_ = _install(tmp_path)
    installer._name_taken = lambda name: True  # noqa: SLF001
    state = installer.load()
    old = state.plan.hostnames["hub"]
    installer.change_hostname(NEW, background=False)
    state = installer.load()
    from manager import interview as iv

    state.stage, state.apply_failed = iv.Stage.APPLY, True
    installer.save(state)
    assert installer.change_hostname(old, background=False)["apply"]["state"] == "done"
    assert installer.load().plan.hostnames["hub"] == old


@pytest.mark.req("V2-NAME-01")
def test_a_wrong_name_at_the_first_installation_can_be_corrected(tmp_path):
    from manager import interview as iv

    installer, *_ = _install(tmp_path)
    installer._name_taken = lambda name: True  # noqa: SLF001
    state = installer.load()
    # Failed before the hub was set up: the earlier screens are open again, as they are before installing.
    state.stage, state.apply_failed, state.installed, state.hub_setup_done = (
        iv.Stage.APPLY,
        True,
        False,
        False,
    )
    view = installer.view(state)
    assert (view["answers_open"], view["name_open"]) == (True, False)
    # Failed after that, at the certificate, say: the name alone can change, in place.
    state.hub_setup_done = True
    installer.save(state)
    view = installer.view()
    assert (view["answers_open"], view["name_open"]) == (False, True)
    assert installer.change_hostname(NEW, background=False)["apply"]["state"] == "done"
    assert installer.load().plan.hostnames["hub"] == NEW


@pytest.mark.req("V2-NAME-01")
def test_the_owner_changes_it_on_the_page(tmp_path):
    from manager.main import create_app

    installer, *_ = _install(tmp_path)
    installer._name_taken = lambda name: True  # noqa: SLF001
    with signed_in(create_app(installer.settings, installer=installer)) as client:
        assert client.put("/api/v1/install/hostname", json={"hostname": NEW}).status_code == 202
    assert installer.load().plan.hostnames["hub"] == NEW


def _failed_after_the_hub(installer):
    """The first installation as it is once the proxy or the certificate failed: the hub is set up."""
    from manager import interview as iv

    state = installer.load()
    state.stage, state.apply_failed, state.installed, state.hub_setup_done = iv.Stage.APPLY, True, False, True
    installer.save(state)


@pytest.mark.req("V2-NAME-02")
def test_a_first_installation_meant_for_home_can_be_put_right(tmp_path):
    installer, driver, _ = _install(tmp_path)
    installer._name_taken = lambda name: False  # noqa: SLF001
    state = installer.load()
    # "Away from home" was chosen by mistake: its name has no DNS record, so no certificate comes.
    state.away_from_home, state.hub_hostname = True, "hub.exmaple.org"
    installer.save(state)
    _failed_after_the_hub(installer)
    assert installer.view()["installed"] is False
    view = installer.change_hostname(NEW, away_from_home=False, background=False)
    assert view["apply"]["state"] == "done" and view["installed"] is True, view["apply"]
    state = installer.load()
    assert (state.hub_hostname, state.away_from_home, state.hub_name_resolves) == (NEW, False, None)
    assert state.plan.features["away_from_home"] is False
    assert state.plan.components["proxy"].options["tls"] == "lan"
    assert "reach.outside" not in [s["id"] for s in installer.view()["steps"]]
    hub = driver.containers[f"ahi-{state.install_id}-hub-hub"]
    assert dict(hub.spec.env)["HUB_PUBLIC_URL"] == f"https://{NEW}"
    # Once installed, only the name changes here.
    with pytest.raises(InstallerError) as caught:
        installer.change_hostname(NEW, away_from_home=True, anyway=True, background=False)
    assert caught.value.code == "INTERVIEW_WRONG_STAGE"


@pytest.mark.req("V2-NAME-02")
def test_a_first_installation_can_become_one_for_the_internet(tmp_path):
    installer, *_ = _install(tmp_path)
    installer._name_taken = lambda name: name == "hub.example.org"  # noqa: SLF001
    _failed_after_the_hub(installer)
    for name, code in (("hub.exmaple.org", "HOSTNAME_NOT_FOUND"), ("hub.lan", "HOSTNAME_NOT_PUBLIC")):
        with pytest.raises(InstallerError) as caught:
            installer.change_hostname(name, away_from_home=True, background=False)
        assert caught.value.code == code
        assert installer.load().away_from_home is False
    installer.change_hostname("hub.example.org", away_from_home=True, background=False)
    plan = installer.load().plan
    assert plan.components["proxy"].options["tls"] == "acme" and plan.features["away_from_home"] is True

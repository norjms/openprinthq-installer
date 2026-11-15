"""Applying a new installer build to an installed hub (B50). Fakes only."""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from manager import components as comp
from manager.driver.base import SPEC_LABEL
from manager.main import create_app
from tests.test_v2_manage import AWAY, _installed


def _as_an_older_build_left_it(driver, alias):
    """The container as an older build made it: another spec, so another hash."""
    c = next(c for c in driver.containers.values() if c.spec.aliases and c.spec.aliases[0] == alias)
    labels = dict(c.spec.labels)
    labels[SPEC_LABEL] = "an-older-build"
    c.spec = replace(c.spec, labels=tuple(sorted(labels.items())))
    return c.spec.name


@pytest.mark.req("V2-UPDATE-01")
def test_the_summary_says_when_this_build_would_change_the_installation(tmp_path):
    installer, driver = _installed(tmp_path)
    assert installer.view()["update"] == {"ready": False, "changes": 0}
    _as_an_older_build_left_it(driver, comp.OPHQ_WEB_HOST)
    assert installer.view()["update"] == {"ready": True, "changes": 1}
    # Before the install has finished there is nothing to update.
    state = installer.load()
    state.stage = state.stage.__class__.APPLY
    assert installer.view(state)["update"] is None


@pytest.mark.req("V2-UPDATE-01")
def test_the_update_replaces_what_changed_and_keeps_the_installations_data(tmp_path):
    installer, driver = _installed(tmp_path)
    name = _as_an_older_build_left_it(driver, comp.OPHQ_WEB_HOST)
    volumes = set(driver.volumes)
    hub = next(c for c in driver.containers.values() if c.spec.aliases[0] == "hub")
    hub_hash = hub.spec.spec_hash()
    view = installer.apply_update(background=False)
    assert view["stage"] == "summary" and view["apply"]["state"] == "done"
    assert view["update"] == {"ready": False, "changes": 0}
    assert driver.containers[name].spec.label_dict()[SPEC_LABEL] != "an-older-build"
    # Nothing kept is lost, and what did not change is left as it was.
    assert volumes <= set(driver.volumes)
    assert hub.spec.spec_hash() == hub_hash
    assert installer.load().installed


@pytest.mark.req("V2-UPDATE-01")
def test_the_update_is_for_after_the_install_and_through_the_api(tmp_path):
    installer, _ = _installed(tmp_path)
    from manager.api.install import router

    route = next(r for r in router.routes if r.path == "/api/v1/install/update")
    assert route.methods == {"POST"} and route.status_code == 202
    state = installer.load()
    state.stage = state.stage.__class__.STEPS
    installer.save(state)
    with pytest.raises(Exception) as err:
        installer.apply_update(background=False)
    assert getattr(err.value, "code", "") == "INTERVIEW_WRONG_STAGE"


@pytest.mark.req("V2-MANAGE-03")
def test_while_an_update_runs_the_own_port_stays_closed(tmp_path):
    installer, _ = _installed(tmp_path)
    state = installer.load()
    state.stage = state.stage.__class__.APPLY  # as during an update
    installer.save(state)
    away = TestClient(create_app(installer.settings, installer), client=AWAY)
    r = away.get("/manage/api/v1/install/state")
    assert r.status_code == 403 and r.json()["error"]["code"] == "INSTALLER_MOVED"

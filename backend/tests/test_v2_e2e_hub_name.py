"""The hub's name changed after the install, end to end against real Docker (V2-NAME-01, OPHQ-69).

A full stack is installed and used. Then its name changes to one in another domain, so the certificate is made
again too, and back. After each change the same person signs in at the name of the moment, through the real
sign-in, and finds the model, the picture and the spools; the name before no longer opens the hub.
"""

import io
import os
import uuid

import httpx
import pytest

from manager import authelia
from manager import components as comp
from manager.apply.engine import teardown
from manager.apply.runner import directory_client
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from tests.support.signin import create_person, sign_in
from tests.test_v1_e2e_backup import (
    ME,
    PERSON,
    PERSON_PW,
    _fail_with_logs,
    _manager,
    _png,
    _trusting,
)
from tests.test_v2_e2e_standby import _spoolman

pytestmark = pytest.mark.e2e_docker


def _opens_the_hub(name, trust) -> bool:
    """Whether this name still leads to the hub: found, with a certificate for it, and answered by the hub."""
    try:
        answer = httpx.get(f"https://{name}/healthz", verify=trust, timeout=10)
    except httpx.TransportError:
        return False
    return answer.status_code == 200


@pytest.mark.req("V2-NAME-01")
def test_the_hub_moves_to_another_name_and_back_with_everything_in_it(docker_driver, tmp_path):
    run = os.environ.get("AHI_E2E_RUN", "local").lower()
    install_id = f"e2e-{run}-{uuid.uuid4().hex[:6]}"
    first, second = "hub.firstname.example.test", "hub.secondname.example.test"
    manager = _manager(tmp_path, docker_driver, "main")
    state = manager.load()
    state.install_id = install_id
    manager.save(state)
    try:
        manager.preflight(None)
        manager.answer_access(False, first, "Test workshop")
        manager.continue_preflight()
        manager.answer_components(
            {name: ComponentChoice(choice="need") for name in ("database", "spoolman", "proxy")}
        )
        view = manager.start_apply(background=False)
        if view["apply"]["state"] != "done":
            _fail_with_logs(view, docker_driver, install_id)
        secrets = manager.store.load_secrets()
        directory = directory_client(secrets)
        try:
            create_person(directory, PERSON, PERSON_PW, (authelia.ADMIN_GROUP, authelia.USER_GROUP))
        finally:
            directory.close()
        api = httpx.Client(
            base_url=f"https://{first}",
            headers={"Authorization": f"Bearer {secrets.get(comp.HUB_API_KEY)}"},
            verify=_trusting(manager),
            timeout=30,
        )
        model = api.post("/api/models", json={"name": "Named Benchy"}).json()
        picture = _png()
        added = api.post(
            f"/api/models/{model['id']}/images",
            files={"files": ("benchy.png", io.BytesIO(picture), "image/png")},
        ).json()["added"]
        vendor = _spoolman("POST", "/vendor", json={"name": "Named Vendor"})

        # A name this machine cannot find is refused until it is asked for once more, and changes nothing.
        with pytest.raises(InstallerError) as refused:
            manager.change_hostname(second, background=False)
        assert refused.value.code == "HOSTNAME_NOT_FOUND"
        assert _opens_the_hub(first, _trusting(manager))

        for old, new in ((first, second), (second, first)):
            view = manager.change_hostname(new, anyway=True, background=False)
            if view["apply"]["state"] != "done":
                _fail_with_logs(view, docker_driver, install_id)
            trust = _trusting(manager)
            session = sign_in(f"https://{new}", PERSON, PERSON_PW, trust)
            assert session.get(f"https://{new}/api/me").json()["team"]["role"] == "owner"
            models = session.get(f"https://{new}/api/models").json()
            names = {m["name"] for m in (models["items"] if isinstance(models, dict) else models)}
            assert "Named Benchy" in names
            original = session.get(f"https://{new}/media/{added[0]}/original")
            assert original.status_code == 200 and original.content == picture
            assert _spoolman("GET", f"/vendor/{vendor['id']}")["name"] == "Named Vendor"
            assert not _opens_the_hub(old, trust)
    finally:
        teardown(install_id, docker_driver, remove_data=True, detach=(ME,))

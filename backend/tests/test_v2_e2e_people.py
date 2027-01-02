"""v2 end to end: inviting people, from the invite to their first use and to the end of it (V2-SIGN-06).

A managed install with the hub, the farm, the model library and Laser Crafting, on real Docker. Everything
goes from outside through the proxy, as the pages do it: the owner invites a Viewer, a Member, an Admin and
a second Owner, one of them twice; each follows their link, chooses a password, signs in and accepts; an
owner picks one of two printers for them; and then every person is asked what they reach and what they may
do, in the hub, the farm, the model library, Laser Crafting and the installer. Roles and single permissions
change while they are signed in. At the end one is removed and one invite canceled, and neither login opens
anything any more. The two printers are rows in the farm's database with an address nothing answers on.
Everything is labelled with this run's install ID and removed afterwards.
"""

import json
import socket
import ssl
import threading
import time
from collections.abc import Callable

import docker
import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from manager import components as comp
from manager import license as lic
from manager.apply.engine import container_name, teardown
from manager.config import Settings
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.main import create_app
from tests.support.api import signed_in
from tests.support.records import attach
from tests.support.signin import choose_password, sign_in, sign_in_refused
from tests.support.v1 import LOGIN, with_login

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
PASSWORD = "Owner-chooses-this-9!"
THEIRS = "Person-chooses-this-7!"
NEED = ComponentChoice(choice="need")
PAGE = {"Accept": "text/html", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
ASKS = {"Accept": "application/json", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"}
ENGINE = "/apps/farm/api/engine/api/v1"
# The parts of the installation and the farm's pages, as someone opens them.
PARTS = ("/", "/settings", "/apps/models/", "/apps/laser/")
FARM = tuple(
    f"/apps/farm/app{p}"
    for p in ("", "/printers", "/queue", "/filament", "/projects", "/statistics", "/timelapses")
)
ALPHA, BETA = 1, 2
TWO_PRINTERS = """
INSERT INTO printers (id, name, serial_number, ip_address, access_code, model, nozzle_count, is_active,
  auto_archive, print_hours_offset, runtime_seconds, external_camera_enabled, camera_rotation,
  plate_detection_enabled, awaiting_plate_clear)
VALUES
  (1, 'Alpha', 'E2E0000000001', '192.0.2.11', '1234', 'P1S', 1, false, true, 0, 0, false, 0, false, false),
  (2, 'Beta', 'E2E0000000002', '192.0.2.12', '1234', 'P1S', 1, false, true, 0, 0, false, 0, false, false)
"""


def _until(what: str, ask: Callable[[], object], want: object, seconds: float = 30) -> None:
    """The hub hands the farm its people in the background, and Authelia reads groups once a minute."""
    end = time.monotonic() + seconds
    while (got := ask()) != want:
        assert time.monotonic() < end, f"{what}: {got!r}, wanted {want!r}"
        time.sleep(1)


def _serve(app: FastAPI) -> uvicorn.Server:
    """The manager itself, where the proxy sends /manage: this container, under its name on the stack
    network."""
    server = uvicorn.Server(
        uvicorn.Config(app, host="0.0.0.0", port=comp.MANAGER_PORT, lifespan="off", log_level="warning")
    )
    threading.Thread(target=server.run, daemon=True).start()
    end = time.monotonic() + 20
    while not server.started:
        assert time.monotonic() < end, "the manager did not start"
        time.sleep(0.2)
    return server


class Hub:
    """The installation from outside, for one test."""

    def __init__(self, url: str, trusting: ssl.SSLContext) -> None:
        self.url, self.trusting = url, trusting
        self.owner = sign_in(url, LOGIN["username"], PASSWORD, trusting)

    def invite(self, email: str, role: str, **extra: object) -> dict:
        answer = self.owner.post(self.url + "/api/team/invites", json={"email": email, "role": role, **extra})
        assert answer.status_code == 200, answer.text[:300]
        return answer.json()

    def info(self, invite: dict) -> httpx.Response:
        token = invite["link"].rsplit("/", 1)[1]
        return httpx.get(f"{self.url}/api/invites/{token}", verify=self.trusting, timeout=30)

    def join(self, email: str, invite: dict) -> httpx.Client:
        """What the person does: Create login, choose a password, Sign in, Accept invite."""
        offered = self.info(invite).json()["signup_url"]
        assert offered == invite["signup_url"]
        choose_password(offered, THEIRS, self.trusting)
        assert self.info(invite).json()["signup_url"] is None, "a login is made once"
        person = sign_in(self.url, email.split("@")[0], THEIRS, self.trusting)
        # Signed in, and in no team yet: nothing of the farm.
        assert person.get(self.url + "/api/me", headers=ASKS).status_code == 403
        assert person.get(self.url + ENGINE + "/printers/", headers=ASKS).status_code == 403
        token = invite["link"].rsplit("/", 1)[1]
        accepted = person.post(f"{self.url}/api/invites/{token}/accept")
        assert accepted.status_code == 200, accepted.text[:300]
        assert self.info(invite).status_code == 404, "an invite is accepted once"
        return person

    def members(self) -> dict[str, dict]:
        team = self.owner.get(self.url + "/api/team", headers=ASKS).json()
        return {m["email"].split("@")[0]: m for m in team["members"]}

    def change(self, who: str, **body: object) -> None:
        answer = self.owner.patch(f"{self.url}/api/team/members/{self.members()[who]['user_id']}", json=body)
        assert answer.status_code == 200, answer.text[:300]

    def printers_for(self, who: str, keys: list[str]) -> None:
        answer = self.owner.put(
            f"{self.url}/api/team/members/{self.members()[who]['user_id']}/printers", json={"printers": keys}
        )
        assert answer.status_code == 200, answer.text[:300]

    def opens(self, person: httpx.Client, *places: str) -> dict[str, int]:
        return {p: person.get(self.url + p, headers=PAGE).status_code for p in places}

    def installer(
        self, person: httpx.Client, method: str = "GET", path: str = "/manage/api/v1/install/state"
    ) -> int:
        return person.request(method, self.url + path, headers={**ASKS, "X-Installer": "1"}).status_code

    def rights(self, person: httpx.Client) -> list[str]:
        return person.get(self.url + "/apps/farm/api/me", headers=ASKS).json().get("rights")

    def sees(self, person: httpx.Client) -> list[str]:
        answer = person.get(self.url + ENGINE + "/printers/", headers=ASKS)
        assert answer.status_code == 200, answer.text[:300]
        return [p["name"] for p in answer.json()]

    def may(self, person: httpx.Client) -> set[str]:
        """What the servers let this person do. Each step comes to nothing when it is let through: a printer
        that is not connected, a job, printer or model that does not exist, an invite with no address."""
        steps = {
            "queue": ("PATCH", f"{ENGINE}/queue/99999", {}),
            "control": ("POST", f"{ENGINE}/printers/{ALPHA}/print/pause", None),
            "delete a printer": ("DELETE", f"{ENGINE}/printers/99999", None),
            "farm keys": ("POST", f"{ENGINE}/api-keys/", {}),
            "models": ("PATCH", "/api/models/99999", {}),
            "settings": ("PUT", "/api/connections/nothing", {}),
            "invite": ("POST", "/api/team/invites", {"email": "", "role": "viewer"}),
            "whole hub": ("GET", "/api/platform/users", None),
        }
        out = set()
        for name, (method, path, body) in steps.items():
            answer = person.request(method, self.url + path, json=body, headers=ASKS)
            assert answer.status_code < 500 or name == "control", (
                name,
                answer.status_code,
                answer.text[:200],
            )
            if answer.status_code != 403:
                out.add(name)
        return out


MEMBER = {"queue", "control", "delete a printer", "models"}
MAY = {
    "vic": ("viewer", set()),
    "mia": ("member", MEMBER),
    "adam": ("admin", MEMBER | {"settings"}),
    "olga": ("owner", MEMBER | {"settings", "invite", "farm keys"}),
}


@pytest.mark.req("V2-SIGN-06")
def test_people_invited_work_as_their_role_says_until_they_are_removed(
    docker_driver, e2e_install_id, tmp_path
):
    data = tmp_path / "data"
    data.mkdir()
    installer = Installer(
        Settings(bind="127.0.0.1", port=18367, data_dir=data, self_container=ME, resume_apply=False),
        driver_factory=lambda: docker_driver,
        name_taken=lambda name: False,
        apply_overrides={"wait_seconds": 420},
    )
    state = installer.load()
    state.install_id = e2e_install_id
    installer.save(state)
    attach(installer)
    installer.accept_license(lic.LICENSE_VERSION, "test")
    manager = None
    try:
        with_login(installer)
        installer.preflight(None)
        installer.answer_access(False, f"hub.{e2e_install_id}.example.test", "Test workshop")
        installer.continue_preflight()
        need = dict.fromkeys(("database", "spoolman", "proxy", "openprinthq"), NEED)
        installer.answer_components(need, ["laser"])
        view = installer.start_apply(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
        plan = installer.load().plan
        postgres = docker.from_env().containers.get(container_name(plan, "database", comp.POSTGRES_HOST))
        made = postgres.exec_run(["psql", "-U", "postgres", "-d", comp.OPHQ_ENGINE_DB, "-c", TWO_PRINTERS])
        assert made.exit_code == 0, made.output
        trusting = ssl.create_default_context(cadata=installer.ca_certificate())
        api = signed_in(create_app(installer.settings, installer))
        manager = _serve(create_app(installer.settings, installer))
        choose_password(api.post("/api/v1/install/auth/password-link").json()["link"], PASSWORD, trusting)
        hub = Hub(f"https://{plan.hostnames['hub']}", trusting)
        assert hub.sees(hub.owner) == ["Alpha", "Beta"]

        # Invited twice before the first was finished: the second replaces the first, and still makes the
        # login.
        first = hub.invite("mia@people.test", "viewer")
        invites = {"mia": hub.invite("mia@people.test", "member", name="Mia Member")}
        assert hub.info(first).status_code == 404
        assert httpx.get(first["signup_url"], verify=trusting).status_code == 410
        for who in ("vic", "adam", "olga"):
            invites[who] = hub.invite(f"{who}@people.test", MAY[who][0])
        assert {i["account"] for i in invites.values()} == {"invited"}
        people = {who: hub.join(f"{who}@people.test", invites[who]) for who in invites}

        # At once, everyone opens every part and page. No printers yet: they watch, and send and control
        # nothing.
        for who, person in people.items():
            assert hub.opens(person, *PARTS, *FARM) == dict.fromkeys((*PARTS, *FARM), 200), who
            if who != "olga":
                refused = person.get(hub.url + "/manage/", headers=PAGE)
                assert refused.status_code == 302 and "/authelia/denied" in refused.headers["location"], who
            _until(f"{who} is known to the farm", lambda p=person: bool(hub.rights(p)), True)
        for who in ("vic", "mia", "adam"):
            assert hub.sees(people[who]) == [], who
            assert not hub.may(people[who]) & {"queue", "control"}, who
        assert hub.sees(people["olga"]) == ["Alpha", "Beta"], "owners have every printer"

        # The owner picks one printer for each. The other one does not exist for them.
        for who in ("vic", "mia", "adam"):
            hub.printers_for(who, [str(ALPHA)])
        for who in ("vic", "mia", "adam"):
            _until(f"{who}'s printers", lambda w=who: hub.sees(people[w]), ["Alpha"])
            other = f"{hub.url}{ENGINE}/printers/{BETA}"
            assert people[who].get(other + "/status", headers=ASKS).status_code == 404, who
            assert people[who].delete(other, headers=ASKS).status_code in (403, 404), who
        assert hub.sees(hub.owner) == ["Alpha", "Beta"]
        assert {who: hub.may(person) for who, person in people.items()} == {
            w: may for w, (_, may) in MAY.items()
        }
        assert hub.may(hub.owner) >= MAY["olga"][1] | {"whole hub"}

        # Mia's download add-on: the farm checks its key, not the sign-in, and it does what Mia may. Vic, who
        # only watches, can't make a key that sends files.
        def farm_key(person, label):
            asked = {"label": label, "scope": "submit"}
            return person.post(hub.url + "/apps/farm/api/api-keys", json=asked, headers=ASKS)

        assert farm_key(people["vic"], "Vic's add-on").status_code == 403
        key = farm_key(people["mia"], "Mia's add-on")
        assert key.status_code == 201, key.text[:300]
        pub = hub.url + "/apps/farm/api/pub/v1/ingest/capabilities"
        with httpx.Client(verify=trusting, timeout=60) as addon:
            assert addon.get(pub).status_code == 401
            assert addon.get(pub, headers={"X-Api-Key": "ophqk_nope"}).status_code == 401
            addon.headers["X-Api-Key"] = key.json()["token"]
            assert addon.get(pub).json()["printhost"] is True
            sent = addon.post(
                hub.url + "/apps/farm/printhost/api/files/local",
                files={"file": ("clip.gcode", b"; made for a test\nG28\n"), "print": (None, "false")},
            )
            assert sent.status_code < 300, sent.text[:300]
            # The farm's own routes take a farm key too: Mia's one printer to look at, and nothing to control.
            printers = hub.url + ENGINE + "/printers/"
            assert [p["name"] for p in addon.get(printers, headers=ASKS).json()] == ["Alpha"]
            assert addon.get(f"{printers}{BETA}/status", headers=ASKS).status_code == 404
            assert addon.post(f"{printers}{ALPHA}/print/pause", headers=ASKS).status_code == 403
            del addon.headers["X-Api-Key"]
            assert addon.get(printers, headers=ASKS).status_code in (302, 401)
        listed = people["mia"].get(hub.url + ENGINE + "/library/files", headers=ASKS)
        assert "clip.gcode" in listed.text, listed.text[:500]

        # Olga is an owner, so the installer opens for them too, once Authelia has read their groups. What is
        # the first owner's own stays theirs, there and on People.
        _until("Olga's installer", lambda: hub.installer(people["olga"]), 200, 120)
        assert hub.installer(hub.owner) == 200 and hub.installer(people["adam"]) == 302
        link = "/manage/api/v1/install/auth/password-link"
        assert hub.installer(people["olga"], "POST", link) == 403
        assert hub.installer(hub.owner, "POST", link) == 200
        me = f"{hub.url}/api/team/members/{hub.members()[LOGIN['email'].split('@')[0]]['user_id']}"
        assert people["olga"].patch(me, json={"role": "viewer"}).status_code == 403
        assert people["olga"].delete(me).status_code == 403
        # An Admin again: out within the two seconds the hub's last yes is used, not after Authelia's minute.
        hub.change("olga", role="admin")
        _until("Olga is out", lambda: hub.installer(people["olga"]) == 200, False, 4)
        hub.change("olga", role="owner")
        _until("Olga is back", lambda: hub.installer(people["olga"]), 200, 120)
        gone = hub.owner.delete(f"{hub.url}/api/team/members/{hub.members()['olga']['user_id']}")
        assert gone.status_code == 200
        _until("Olga is out for good", lambda: hub.installer(people["olga"]) == 200, False, 4)

        # A role, and single permissions, change under someone who is signed in.
        hub.change("mia", role="viewer")
        _until("Mia as a viewer", lambda: hub.may(people["mia"]), set())
        hub.change("mia", role="member", perms=["view", "farm_queue"])
        _until("Mia with Queue and not Control", lambda: hub.may(people["mia"]), {"queue"})
        assert hub.members()["mia"]["custom"] is True

        # Removed: closed in the hub and the farm at once, and within Authelia's minute the login opens
        # nothing.
        vic = hub.members()["vic"]["user_id"]
        removed = hub.owner.delete(f"{hub.url}/api/team/members/{vic}")
        assert removed.status_code == 200 and removed.json()["hub_access_removed"], removed.text
        # And someone who chose a password and whose invite is then canceled.
        canceled = hub.invite("nell@people.test", "member")
        choose_password(canceled["signup_url"], THEIRS, trusting)
        assert hub.owner.delete(f"{hub.url}/api/team/invites/{canceled['invite']['id']}").status_code == 200
        gone = people["vic"]
        assert gone.get(hub.url + "/api/me", headers=ASKS).status_code == 403
        _until(
            "the farm forgets Vic",
            lambda: gone.get(hub.url + ENGINE + "/printers/", headers=ASKS).status_code,
            403,
        )
        closed = (*FARM, "/apps/models/", "/apps/laser/")
        _until("Vic's open pages", lambda: hub.opens(gone, *closed), dict.fromkeys(closed, 302), 90)
        page = gone.get(hub.url + "/apps/farm/app", headers=PAGE).headers["location"]
        assert page == f"{hub.url}/authelia/denied?app=the%20print%20farm"
        for who in ("vic", "nell"):
            for app in ("/apps/farm", "/apps/models", "/apps/laser"):
                answer = sign_in_refused(hub.url + app, who, THEIRS, trusting)
                assert answer.status_code == 302 and "/denied?" in answer.headers["location"], (who, app)
            with pytest.raises(AssertionError, match="callback answered 403"):
                sign_in(hub.url, who, THEIRS, trusting)

        # Asked back: they have a login, so the new invite is one to accept, and they start with no printers.
        again = hub.invite("vic@people.test", "viewer")
        assert again["account"] == "existing" and hub.info(again).json()["signup_url"] is None
        back = sign_in(hub.url, "vic", THEIRS, trusting)
        assert back.post(f"{hub.url}/api/invites/{again['link'].rsplit('/', 1)[1]}/accept").status_code == 200
        assert hub.opens(back, *PARTS, *FARM) == dict.fromkeys((*PARTS, *FARM), 200)
        _until(
            "the farm knows Vic again",
            lambda: back.get(hub.url + ENGINE + "/printers/", headers=ASKS).status_code,
            200,
        )
        assert hub.sees(back) == []
        assert set(hub.members()) == {LOGIN["email"].split("@")[0], *MAY} - {"olga"}
    finally:
        if manager is not None:
            manager.should_exit = True
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))

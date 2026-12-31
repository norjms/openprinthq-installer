"""v2 end to end: two-factor sign-in, which each person turns on for their own login (V2-SIGN-07).

A managed install with the hub, the farm and the model library, on real Docker, with its rules and
configuration as every installation has them. Riley turns it on with an authenticator app; from then on the
password alone opens nothing anywhere, on a computer that was signed in before as on a new one, while Sam and
the owner notice nothing. Then every way back: a recovery code, the owner on People, and for an owner who
lost everything, a command on the machine itself. Everything is labelled with this run's install ID and
removed afterwards.
"""

import json
import re
import socket
import ssl
import time
from collections.abc import Callable
from urllib.parse import urljoin, urlsplit

import docker
import httpx
import pytest

from manager import components as comp
from manager import license as lic
from manager.apply.engine import container_name, teardown
from manager.config import Settings
from manager.installer import Installer
from manager.interview import ComponentChoice
from manager.main import create_app
from tests.support.api import signed_in
from tests.support.records import attach
from tests.support.signin import AuthenticatorApp, choose_password, password_again, send_code, sign_in
from tests.support.v1 import LOGIN, with_login

pytestmark = pytest.mark.e2e_docker

ME = socket.gethostname()
PASSWORD = "Owner-chooses-this-9!"
THEIRS = "Person-chooses-this-7!"
NEED = ComponentChoice(choice="need")
PAGE = {"Accept": "text/html", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
ASKS = {"Accept": "application/json", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"}
PLACES = ("/api/me", "/apps/farm/api/me", "/apps/farm/app", "/apps/models/")
MINE, LOST = "/account/two-factor", "/account/two-factor/lost"
SETTLED = 12  # an answer about somebody is used for a few seconds, in Authelia, the farm's router and the hub


def _until(what: str, ask: Callable[[], object], want: object, seconds: float = SETTLED) -> None:
    end = time.monotonic() + seconds
    while (got := ask()) != want:
        assert time.monotonic() < end, f"{what}: {got!r}, wanted {want!r}"
        time.sleep(1)


class Hub:
    def __init__(self, url: str, trusting: ssl.SSLContext) -> None:
        self.url, self.trusting = url, trusting

    def opens(self, person: httpx.Client) -> list[str]:
        return [p for p in PLACES if person.get(self.url + p, headers=PAGE).status_code == 200]

    def turn_on(self, person: httpx.Client) -> tuple[AuthenticatorApp, list[str]]:
        page = person.get(self.url + MINE)
        assert page.status_code == 200, (page.status_code, page.headers.get("location"))
        app = AuthenticatorApp(re.search(r'class="key">([A-Z2-7 ]+)<', page.text)[1])
        assert person.post(self.url + MINE, data={"code": "000000"}).status_code == 400
        done = person.post(self.url + MINE, data={"code": app.code()})
        codes = re.findall(r"<span>(\w{4}-\w{4})</span>", done.text)
        assert done.status_code == 200 and len(codes) == 10, done.text[-600:]
        return app, codes

    def password_alone(self, who: str, password: str) -> bool:
        """Whether the password alone still signs this person in."""
        try:
            sign_in(self.url, who, password, self.trusting).close()
        except AssertionError as refused:
            assert "asked to sign in again" in str(refused), refused
            return False
        return True

    def lost(self, who: str, password: str, code: str) -> int:
        with httpx.Client(verify=self.trusting, timeout=60) as stranger:
            return stranger.post(
                self.url + LOST, data={"login": who, "password": password, "code": code}
            ).status_code


@pytest.mark.req("V2-SIGN-07")
def test_a_person_with_two_factor_sign_in_is_asked_for_a_code_everywhere(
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
    try:
        with_login(installer)
        installer.preflight(None)
        installer.answer_access(False, f"hub.{e2e_install_id}.example.test", "Test workshop")
        installer.continue_preflight()
        need = dict.fromkeys(("database", "spoolman", "proxy", "openprinthq"), NEED)
        installer.answer_components(need)
        view = installer.start_apply(background=False)
        assert view["apply"]["state"] == "done", json.dumps(view["apply"].get("error"))
        plan = installer.load().plan
        trusting = ssl.create_default_context(cadata=installer.ca_certificate())
        api = signed_in(create_app(installer.settings, installer))
        choose_password(api.post("/api/v1/install/auth/password-link").json()["link"], PASSWORD, trusting)
        hub = Hub(f"https://{plan.hostnames['hub']}", trusting)
        owner = sign_in(hub.url, LOGIN["username"], PASSWORD, trusting)

        people = {}
        for who in ("riley", "sam"):
            invite = owner.post(
                hub.url + "/api/team/invites", json={"email": f"{who}@people.test", "role": "member"}
            ).json()
            choose_password(invite["signup_url"], THEIRS, trusting)
            people[who] = sign_in(hub.url, who, THEIRS, trusting)
            token = invite["link"].rsplit("/", 1)[1]
            assert people[who].post(f"{hub.url}/api/invites/{token}/accept").status_code == 200
        riley, sam = people["riley"], people["sam"]
        laptop = sign_in(hub.url, "riley", THEIRS, trusting)
        for person in (owner, riley, laptop, sam):
            _until("everything opens", lambda p=person: hub.opens(p), list(PLACES), 60)

        # Nobody has it on: the sign-in is what it was.
        everyone = owner.get(hub.url + "/api/platform/users", headers=ASKS).json()
        ids = {u["email"].split("@")[0]: u["id"] for u in everyone}
        assert owner.get(hub.url + "/api/platform/two-factor", headers=ASKS).json()["on"] == {}
        assert riley.get(hub.url + "/api/me", headers=ASKS).json()["two_factor"] is True

        # Riley turns it on. This browser stays signed in, the laptop is asked for a code, and nobody else is.
        app, codes = hub.turn_on(riley)
        _until("the laptop is closed", lambda: hub.opens(laptop), [])
        assert hub.opens(riley) == hub.opens(sam) == hub.opens(owner) == list(PLACES)
        away = laptop.get(hub.url + "/apps/farm/app", headers=PAGE)
        assert away.is_redirect and "/authelia/" in away.headers["location"]
        # The laptop's session is still there and has shown the password: the code is all it takes, once.
        used = app.code()
        portal = urljoin(hub.url, away.headers["location"])
        assert send_code(laptop, portal, "000000").status_code == 403 and hub.opens(laptop) == []
        assert send_code(laptop, portal, used).json()["data"]["redirect"] == hub.url + "/apps/farm/app"
        assert laptop.get(hub.url + "/apps/farm/app", headers=PAGE).status_code == 200

        # A new computer: the password alone gets nowhere; the password and a code open everything.
        assert not hub.password_alone("riley", THEIRS) and hub.password_alone("sam", THEIRS)
        with httpx.Client(verify=trusting, timeout=60) as thief:
            auth = hub.url + "/authelia/api"
            told = thief.post(auth + "/firstfactor", json={"username": "riley", "password": THEIRS})
            assert told.json() == {"status": "OK"}
            assert hub.opens(thief) == []
            assert thief.post(auth + "/secondfactor/totp", json={"token": used}).status_code == 403
            for method, path in (("PUT", "totp/register"), ("DELETE", "totp")):
                assert thief.request(method, f"{auth}/secondfactor/{path}", json={}).status_code in (404, 405)
            for call in ("people", "start", "confirm", "off"):
                asked = thief.post(f"{auth}/openprinthq/two-factor/{call}", json={"username": "riley"})
                assert asked.status_code == 403, call
        fresh = sign_in(hub.url, "riley", THEIRS, trusting, app.code)
        _until("everything opens with the code", lambda: hub.opens(fresh), list(PLACES))

        # Before something sensitive, the password again and not the code. Authelia counts in whole seconds: a
        # password typed in this very second would still do.
        time.sleep(2)
        again = fresh.get(hub.url + f"/auth/login?again=1&next={MINE}")
        while again.is_redirect and "/consent/" not in urlsplit(again.headers["location"]).path:
            again = fresh.get(urljoin(str(again.url), again.headers["location"]))
        assert again.is_redirect, f"the password was not asked for again: {again.url}"
        back = password_again(fresh, urljoin(hub.url, again.headers["location"]), THEIRS)
        while back.startswith(hub.url + "/auth") or "/api/oidc/" in back:
            answer = fresh.get(back)
            assert answer.is_redirect, (back, answer.status_code)
            back = urljoin(back, answer.headers["location"])
        assert back.endswith(MINE) and "Two-factor sign-in is on" in fresh.get(back).text

        # The phone is gone. A recovery code and the password turn it off; the other codes went with it.
        assert hub.lost("riley", "not-the-password", codes[0]) == 400
        assert hub.lost("riley", THEIRS, "aaaa-aaaa") == 400
        assert hub.lost("riley", THEIRS, codes[4]) == 303
        _until("the password is enough again", lambda: hub.password_alone("riley", THEIRS), True)

        # Again, and this time the codes are gone too: the owner sees it and turns it off on People.
        _, codes = hub.turn_on(fresh)
        seen = owner.get(hub.url + "/api/platform/two-factor", headers=ASKS).json()["on"]
        assert set(seen) == {str(ids["riley"])}
        _until("the code is asked for", lambda: hub.password_alone("riley", THEIRS), False)
        off = f"{hub.url}/api/platform/users/{ids['riley']}/two-factor"
        assert sam.delete(off).status_code == 403 and owner.delete(off).status_code == 200
        _until("the owner turned it off", lambda: hub.password_alone("riley", THEIRS), True)
        assert hub.lost("riley", THEIRS, codes[0]) == 400

        # The owner lost both: on the machine itself, Authelia's own command.
        hub.turn_on(owner)
        name = LOGIN["username"]
        _until("the owner's code is asked for", lambda: hub.password_alone(name, PASSWORD), False)
        authelia = docker.from_env().containers.get(container_name(plan, "auth", comp.AUTHELIA_HOST))
        done = authelia.exec_run(["authelia", "storage", "user", "totp", "delete", name])
        assert done.exit_code == 0, done.output
        _until("the owner is back", lambda: hub.password_alone(name, PASSWORD), True)
        assert owner.get(hub.url + "/api/platform/two-factor", headers=ASKS).json()["on"] == {}
    finally:
        teardown(e2e_install_id, docker_driver, remove_data=True, detach=(ME,))

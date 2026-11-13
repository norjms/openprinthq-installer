"""Email (V2-MAIL-01 to V2-MAIL-05), against fakes of Resend's API, DNS over HTTPS and an SMTP server. The
real Resend is in tests/test_v2_e2e_mail.py."""

import json
import re

import httpx
import pytest

from manager import components as comp
from manager import mail
from manager.interview import ComponentChoice
from manager.plan import Farm
from tests.support.v1 import make_installer
from tests.test_v2_cloudflare import TOKEN, FakeCloudflare
from tests.test_v2_store import SHOP, FakeWpCli, shop

NEED = ComponentChoice(choice="need")
KEY = "re_test_key"
SENDER = "Workshop Shop <orders@workshop.example>"


class FakeResend:
    """Resend's domains and emails: a domain is verified once its DKIM record is at the fake Cloudflare."""

    def __init__(self, cloudflare: FakeCloudflare | None = None, verified: bool = False) -> None:
        self.domains: dict[str, dict] = {}
        self.sent: list[dict] = []
        self.cloudflare = cloudflare
        self.verified = verified

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != f"Bearer {KEY}":
            return httpx.Response(401, json={"name": "validation_error", "message": "API key is invalid"})
        path, method = request.url.path, request.method
        if path == "/domains" and method == "GET":
            return httpx.Response(200, json={"data": list(self.domains.values())})
        if path == "/domains" and method == "POST":
            name = json.loads(request.content)["name"]
            self.domains[name] = {"id": f"d-{name}", "name": name, "status": "not_started"}
            return httpx.Response(201, json=self.domains[name])
        found = re.fullmatch(r"/domains/d-([^/]+)(/verify)?", path)
        if found:
            domain = self.domains[found.group(1)]
            if found.group(2):
                return httpx.Response(200, json={"object": "domain", "id": domain["id"]})
            return httpx.Response(
                200, json={**domain, "status": self._status(domain["name"]), "records": self._records()}
            )
        if path == "/emails":
            self.sent.append(json.loads(request.content))
            return httpx.Response(200, json={"id": "e-1"})
        return httpx.Response(404, json={"message": "not found"})

    def _status(self, name: str) -> str:
        if self.verified:
            return "verified"
        records = self.cloudflare.records.values() if self.cloudflare else []
        return "verified" if any(r["name"] == f"resend._domainkey.{name}" for r in records) else "pending"

    @staticmethod
    def _records() -> list[dict]:
        return [
            {
                "record": "DKIM",
                "name": "resend._domainkey",
                "type": "TXT",
                "value": "p=MIGfMA0GCSq",
                "ttl": "Auto",
            },
            {
                "record": "SPF",
                "name": "send",
                "type": "MX",
                "value": "feedback-smtp.example.com",
                "priority": 10,
            },
            {"record": "SPF", "name": "send", "type": "TXT", "value": "v=spf1 include:amazonses.com ~all"},
        ]


class FakeDns:
    """DNS over HTTPS: TXT answers by name."""

    def __init__(self, txt: dict[str, list[str]] | None = None) -> None:
        self.txt = txt or {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = request.url.params.get("name")
        answers = [{"name": name, "type": 16, "data": f'"{value}"'} for value in self.txt.get(name, [])]
        return httpx.Response(200, json={"Status": 0, "Answer": answers})


class FakeSmtp:
    """One SMTP server: STARTTLS, sign-in with one password, and the messages it accepted."""

    def __init__(self, password: str = "app-password", starttls: bool = True) -> None:
        self.password, self.starttls_ok = password, starttls
        self.messages: list = []
        self.opened: list[tuple[str, int]] = []

    def __call__(self, host: str, port: int) -> "FakeSmtp":
        self.opened.append((host, port))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def ehlo(self):
        pass

    def starttls(self, context=None):
        import smtplib

        if not self.starttls_ok:
            raise smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server.")

    def login(self, user, password):
        import smtplib

        if password != self.password:
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 bad credentials")

    def send_message(self, message):
        self.messages.append(message)


def _transport(cloudflare=None, resend=None, dns=None):
    def route(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "api.cloudflare.com" and cloudflare:
            return cloudflare(request)
        if host == "api.resend.com" and resend:
            return resend(request)
        if host == "cloudflare-dns.com":
            return (dns or FakeDns())(request)
        return httpx.Response(599)

    return lambda: httpx.Client(transport=httpx.MockTransport(route))


def _installer(tmp_path, http, smtp=None):
    installer, driver, hub, pg = make_installer(tmp_path)
    installer._apply_overrides.update(wp_cli=FakeWpCli(), name_resolves=lambda name: True)  # noqa: SLF001
    plain = installer._step_context  # noqa: SLF001

    def ctx(inst):
        base = plain(inst)
        base.http = http
        if smtp is not None:
            base.smtp = smtp
        return base

    installer._step_context = ctx  # noqa: SLF001
    hub.reachable.add(f"https://{SHOP}")
    return installer, driver, hub


def _answer(installer, mail_choice, store=None, away=True):
    installer.preflight(None)
    installer.continue_preflight()
    installer.answer_farm(Farm.LEGACY_FARM)
    installer.answer_access(away, "hub.workshop.example" if away else "hub.workshop.lan", "Test workshop")
    answers = {"database": NEED, "proxy": NEED, "spoolman": ComponentChoice(choice="need")}
    if store is not None:
        answers["store"] = store
    if mail_choice is not None:
        answers["mail"] = mail_choice
    return installer.answer_components(answers)


def _step(view, step_id):
    return next(s for s in view["steps"] if s["id"] == step_id)


@pytest.mark.req("V2-MAIL-01")
def test_email_is_a_question_with_its_own_choices_and_unanswered_means_not_yet(tmp_path):
    installer, *_ = _installer(tmp_path, _transport())
    view = _answer(installer, None)
    question = next(q for q in view["components"]["questions"] if q["name"] == "mail")
    assert question["choices"] == ["need", "have", "skip"]
    assert question["labels"] == {"need": "Send with Resend", "have": "My own mail server", "skip": "Not yet"}
    assert view["components"]["answers"]["mail"] == {"choice": "skip"}
    assert not [s for s in view["steps"] if s["id"].startswith("mail.")]
    plan = installer.start_apply(background=False)["plan"]
    assert plan["components"]["mail"]["mode"] == "skip"


@pytest.mark.req("V2-MAIL-02", "V2-MAIL-05")
def test_resend_with_cloudflare_makes_the_records_waits_for_verification_and_sends_a_test(tmp_path):
    cloudflare = FakeCloudflare()
    resend = FakeResend()
    installer, *_ = _installer(tmp_path, _transport(cloudflare, resend))
    view = _answer(installer, NEED)
    ids = [s["id"] for s in view["steps"]]
    assert ids.index("dns.cloudflare") < ids.index("mail.resend")
    installer.verify_step("dns.cloudflare", {"token": TOKEN})
    # The first check adds the domain, makes its records, and waits: Resend has not looked yet.
    resend.cloudflare = None
    values = {"api_key": KEY, "sender": SENDER, "test_to": "owner@example.net"}
    step = _step(installer.verify_step("mail.resend", values), "mail.resend")
    assert step["result"]["error"]["code"] == "MAIL_DOMAIN_NOT_VERIFIED"
    assert "made them at Cloudflare" in json.dumps(step["result"])
    made = sorted(
        (r["type"], r["name"], r["content"], r.get("priority")) for r in cloudflare.records.values()
    )
    assert made == [
        ("MX", "send.workshop.example", "feedback-smtp.example.com", 10),
        ("TXT", "_dmarc.workshop.example", mail.DMARC, None),
        ("TXT", "resend._domainkey.workshop.example", "p=MIGfMA0GCSq", None),
        ("TXT", "send.workshop.example", "v=spf1 include:amazonses.com ~all", None),
    ]
    assert "MX  send.workshop.example  feedback-smtp.example.com (priority 10)" in step["show"]["records"]
    assert resend.sent == []
    # The screen counts down to its own next check (B21).
    assert step["show"]["recheck_seconds"] == "15"
    # Resend sees the records: the next check sends the test message and passes. The screen's own check
    # sends no key, and the one kept from the first check is used.
    resend.cloudflare = cloudflare
    step = _step(installer.verify_step("mail.resend", {**values, "api_key": ""}), "mail.resend")
    assert step["result"]["status"] == "passed", step["result"]
    assert resend.sent == [
        {"from": SENDER, "to": ["owner@example.net"], "subject": mail.SUBJECT, "text": mail.test_text()}
    ]
    # The hub and the store send through Resend's relay, with the key as the password (V2-MAIL-04).
    view = installer.start_apply(background=False)
    plan = installer.load().plan
    assert plan.components["mail"].options == {
        "provider": "resend",
        "host": "smtp.resend.com",
        "port": "587",
        "user": "resend",
        "from": SENDER,
    }
    assert plan.components["mail"].secret_refs == {"password": comp.MAIL_RESEND_KEY}
    assert KEY not in json.dumps(view)


@pytest.mark.req("V2-MAIL-02", "V2-MAIL-05")
def test_resend_without_cloudflare_lists_the_records_to_add(tmp_path):
    resend = FakeResend()
    installer, *_ = _installer(tmp_path, _transport(resend=resend))
    _answer(installer, NEED, away=False)
    values = {"api_key": KEY, "sender": SENDER, "test_to": "owner@example.net"}
    step = _step(installer.verify_step("mail.resend", values), "mail.resend")
    assert step["result"]["error"]["code"] == "MAIL_DOMAIN_NOT_VERIFIED"
    assert "Add these records" in json.dumps(step["result"])
    lines = step["show"]["records"].splitlines()
    assert "TXT  resend._domainkey.workshop.example  p=MIGfMA0GCSq" in lines
    assert f"TXT  _dmarc.workshop.example  {mail.DMARC}" in lines
    # Verified without DMARC: passes, and DMARC is still shown, as a warning.
    resend.verified = True
    step = _step(installer.verify_step("mail.resend", values), "mail.resend")
    assert step["result"]["status"] == "passed" and step["result"]["warning"]["code"] == "MAIL_DMARC_MISSING"
    assert step["show"]["records"] == f"TXT  _dmarc.workshop.example  {mail.DMARC}"
    assert "recheck_seconds" not in step["show"]


@pytest.mark.req("V2-MAIL-02")
def test_resend_without_a_key_entered_or_kept_asks_for_it(tmp_path):
    installer, *_ = _installer(tmp_path, _transport(resend=FakeResend()))
    _answer(installer, NEED, away=False)
    values = {"api_key": "", "sender": SENDER, "test_to": "owner@example.net"}
    step = _step(installer.verify_step("mail.resend", values), "mail.resend")
    assert step["result"]["error"]["code"] == "STEP_FIELD_MISSING" and step["result"]["detail"] == "api_key"


class SendOnlyResend(FakeResend):
    """A key restricted to sending: the domains API refuses it, sending works from a verified domain only."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/domains"):
            return httpx.Response(
                401,
                json={
                    "name": "restricted_api_key",
                    "message": "This API key is restricted to only send emails",
                },
            )
        if request.url.path == "/emails" and not self.verified:
            return httpx.Response(403, json={"name": "validation_error", "message": "domain is not verified"})
        return super().__call__(request)


@pytest.mark.req("V2-MAIL-06")
def test_a_sending_only_key_works_for_a_domain_resend_already_verified(tmp_path):
    resend = SendOnlyResend(verified=True)
    dns = FakeDns({"_dmarc.workshop.example": ["v=DMARC1; p=none"]})
    installer, *_ = _installer(tmp_path, _transport(resend=resend, dns=dns))
    _answer(installer, NEED, away=False)
    values = {"api_key": KEY, "sender": SENDER, "test_to": "owner@example.net"}
    step = _step(installer.verify_step("mail.resend", values), "mail.resend")
    assert step["result"]["status"] == "passed" and "warning" not in step["result"], step["result"]
    assert "may only send" in step["result"]["detail"]
    assert resend.sent and resend.sent[0]["to"] == ["owner@example.net"]
    # Not verified at Resend: it says what to do instead.
    installer, *_ = _installer(tmp_path / "unverified", _transport(resend=SendOnlyResend(), dns=dns))
    _answer(installer, NEED, away=False)
    step = _step(installer.verify_step("mail.resend", values), "mail.resend")
    assert step["result"]["error"]["code"] == "MAIL_RESEND_KEY_SEND_ONLY"


@pytest.mark.req("V2-MAIL-02")
def test_a_refused_resend_key_says_so(tmp_path):
    installer, *_ = _installer(tmp_path, _transport(resend=FakeResend()))
    _answer(installer, NEED, away=False)
    values = {"api_key": "re_wrong", "sender": SENDER, "test_to": "owner@example.net"}
    step = _step(installer.verify_step("mail.resend", values), "mail.resend")
    assert step["result"]["error"]["code"] == "MAIL_RESEND_KEY_INVALID"


def _smtp_values(**over):
    values = {
        "host": "smtp.mailhost.example",
        "port": "587",
        "user": "orders@workshop.example",
        "password": "app-password",
        "sender": SENDER,
        "test_to": "owner@example.net",
        "code": "",
    }
    return {**values, **over}


def _code(server: FakeSmtp) -> str:
    return re.search(r"installer: (\d{6})", server.messages[-1].get_content()).group(1)


@pytest.mark.req("V2-MAIL-03", "V2-MAIL-04")
def test_own_smtp_sends_a_code_and_passes_when_the_owner_enters_it(tmp_path):
    server = FakeSmtp()
    dns = FakeDns({"workshop.example": ["v=spf1 include:mailhost.example ~all"],
                   "default._domainkey.workshop.example": ["v=DKIM1; p=MIIB"],
                   "_dmarc.workshop.example": ["v=DMARC1; p=none;"]})  # fmt: skip
    installer, driver, _ = _installer(tmp_path, _transport(dns=dns), smtp=server)
    view = _answer(installer, ComponentChoice(choice="have"), store=shop(hostname=SHOP, store_public=True))
    assert "mail.smtp" in [s["id"] for s in view["steps"]]
    step = _step(installer.verify_step("mail.smtp", _smtp_values()), "mail.smtp")
    assert step["result"]["error"]["code"] == "MAIL_CONFIRM_CODE"
    assert server.opened == [("smtp.mailhost.example", 587)] and len(server.messages) == 1
    assert server.messages[0]["From"] == SENDER and server.messages[0]["To"] == "owner@example.net"
    wrong = _step(installer.verify_step("mail.smtp", _smtp_values(code="000000")), "mail.smtp")
    if _code(server) != "000000":
        assert wrong["result"]["error"]["code"] == "MAIL_CODE_WRONG"
    step = _step(installer.verify_step("mail.smtp", _smtp_values(code=_code(server))), "mail.smtp")
    assert step["result"]["status"] == "passed", step["result"]
    assert "warning" not in step["result"] or not step["result"]["warning"]
    assert len(server.messages) == 1
    view = installer.start_apply(background=False)
    assert view["apply"]["state"] == "done", view["apply"].get("error")
    plan = installer.load().plan
    assert plan.components["mail"].url == "smtp://smtp.mailhost.example:587"
    # The hub and the store's WordPress are started with the server; the password only as a secret.
    hub_env = next(c.spec.env_dict() for c in driver.containers.values() if c.spec.name.endswith("-hub-hub"))
    assert (
        hub_env["HUB_SMTP_HOST"] == "smtp.mailhost.example" and hub_env["HUB_SMTP_PASSWORD"] == "app-password"
    )
    assert hub_env["HUB_SMTP_FROM"] == SENDER and hub_env["HUB_SMTP_USER"] == "orders@workshop.example"
    wp_env = next(
        c.spec.env_dict() for c in driver.containers.values() if c.spec.name.endswith("store-wordpress")
    )
    assert (
        wp_env["AHI_SMTP_HOST"] == "smtp.mailhost.example"
        and wp_env["AHI_SMTP_FROM"] == "orders@workshop.example"
    )
    assert wp_env["AHI_SMTP_FROM_NAME"] == "Workshop Shop" and wp_env["AHI_SMTP_PASSWORD"] == "app-password"
    assert "app-password" not in json.dumps(view)


@pytest.mark.req("V2-MAIL-03", "V2-MAIL-05")
def test_a_gmail_app_password_gets_the_throttling_warning_and_missing_records_are_named(tmp_path):
    server = FakeSmtp()
    installer, *_ = _installer(tmp_path, _transport(dns=FakeDns()), smtp=server)
    _answer(installer, ComponentChoice(choice="have"), away=False)
    values = _smtp_values(host="smtp.gmail.com")
    installer.verify_step("mail.smtp", values)
    step = _step(installer.verify_step("mail.smtp", {**values, "code": _code(server)}), "mail.smtp")
    assert step["result"]["status"] == "passed"
    assert step["result"]["warning"]["code"] == "MAIL_PROVIDER_THROTTLES"
    assert "has no SPF, DKIM, DMARC record" in step["result"]["detail"]
    assert step["show"]["records"] == f"TXT  _dmarc.workshop.example  {mail.DMARC}"


@pytest.mark.req("V2-MAIL-03")
def test_smtp_failures_say_what_went_wrong(tmp_path):
    installer, *_ = _installer(tmp_path, _transport(), smtp=FakeSmtp(password="other"))
    _answer(installer, ComponentChoice(choice="have"), away=False)
    step = _step(installer.verify_step("mail.smtp", _smtp_values()), "mail.smtp")
    assert step["result"]["error"]["code"] == "MAIL_SMTP_AUTH_FAILED"
    step = _step(installer.verify_step("mail.smtp", _smtp_values(port="465")), "mail.smtp")
    assert step["result"]["error"]["code"] == "MAIL_SMTP_FAILED"
    installer2, *_ = _installer(tmp_path / "b", _transport(), smtp=FakeSmtp(starttls=False))
    _answer(installer2, ComponentChoice(choice="have"), away=False)
    step = _step(installer2.verify_step("mail.smtp", _smtp_values()), "mail.smtp")
    assert step["result"]["error"]["code"] == "MAIL_SMTP_FAILED" and "STARTTLS" in json.dumps(step["result"])


@pytest.mark.req("V2-MAIL-04")
def test_the_store_gets_the_mail_plugin_with_its_connector():
    from manager import store

    assert "__MAIL__" not in store.SETUP_SCRIPT and store.MAIL_FILE in store.SETUP_SCRIPT
    assert "phpmailer_init" in store.MAIL_PLUGIN and "getenv('AHI_SMTP_HOST')" in store.MAIL_PLUGIN


@pytest.mark.req("V2-MAIL-02")
def test_a_sending_subdomain_s_records_are_named_from_the_zone():
    assert mail.fqdn("send", "workshop.example") == "send.workshop.example"
    assert (
        mail.fqdn("resend._domainkey.mail", "mail.workshop.example")
        == "resend._domainkey.mail.workshop.example"
    )
    assert mail.fqdn("send.mail", "mail.shop.co.uk", zone="shop.co.uk") == "send.mail.shop.co.uk"
    assert (
        mail.fqdn("_dmarc.mail.workshop.example", "mail.workshop.example") == "_dmarc.mail.workshop.example"
    )

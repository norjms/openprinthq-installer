"""How the hub and the store send email (V2-MAIL-01 to V2-MAIL-05).

``mail.resend`` takes a Resend API key and the address to send from: it adds the sending domain at Resend,
makes its DNS records at Cloudflare when the installer manages DNS there (otherwise lists them to add), waits
for Resend to report the domain verified, and sends a real test message. ``mail.smtp`` takes the owner's own
server: it sends a real message with a code, and passes when the owner enters the code, which proves the
message arrived. Both add DMARC at monitor only when the domain has none.
"""

import secrets as random_secrets

from manager import cloudflare as cf
from manager import components as comp
from manager import mail
from manager.errors import InstallerError
from manager.steps.base import Act, Field, StepContext, StepResult, step

SENDER_HELP = (
    "The address the hub's and the store's messages come from, such as Your Shop <orders@yourshop.com>. "
    "Its domain is the one the records are for."
)
TEST_HELP = "A mailbox you can read now. The installer sends one test message to it."
KEY_HELP = "Starts with re_. Full access. Once it has been entered, leave it empty to use the same key."
# While Resend has not verified the domain, the screen checks again on its own this often (B21).
RECHECK_SECONDS = 15


def _cloudflare(ctx: StepContext) -> cf.Cloudflare | None:
    if not ctx.secrets.has(comp.CLOUDFLARE_TOKEN):
        return None
    return cf.Cloudflare(ctx.secrets.get(comp.CLOUDFLARE_TOKEN), ctx.http)


def _make_records(api: cf.Cloudflare, domain: str, records: list[dict]) -> str | None:
    """Makes the records at Cloudflare. Returns the zone they went into, or None when the token cannot reach
    the domain's zone."""
    try:
        zone_id, zone = api.zone_for(domain)
        for r in records:
            name = mail.fqdn(r["name"], domain, zone)
            api.upsert(zone_id, r["type"], name, r["value"], priority=r.get("priority"))
    except InstallerError:
        return None
    return zone


@step(
    id="mail.resend",
    title="Send email with Resend",
    explain=(
        "The hub sends alerts and invitations, and the store sends order emails. Resend delivers them from "
        "your own domain. In Resend, create an API key with full access (it adds your domain) and paste it "
        "here with the address to send from. The installer adds the domain at Resend and its DNS records at "
        "Cloudflare when it manages your DNS; otherwise it lists the records to add. Once Resend sees them, "
        "the installer sends a test message."
    ),
    act=Act(link=mail.RESEND_KEYS_PAGE, link_label="Resend API keys"),
    collect=(
        Field(name="api_key", label="Resend API key", kind="secret", required=False, help=KEY_HELP),
        Field(name="sender", label="Send from", help=SENDER_HELP),
        Field(name="test_to", label="Send a test message to", help=TEST_HELP),
    ),
    verify_description=(
        "Adds or finds the domain at Resend, makes or lists its records, asks Resend whether it is verified,"
        " then sends a test message through Resend."
    ),
    deferrable=False,
)
def resend(ctx: StepContext, values: dict[str, str]) -> StepResult:
    try:
        name, address = mail.address(values["sender"])
        _, to = mail.address(values["test_to"])
        domain = address.rsplit("@", 1)[1]
        # The key entered, or the one kept from an earlier check: the screen checks again without it (B21).
        key = values.get("api_key", "").strip()
        if not key and ctx.secrets.has(comp.MAIL_RESEND_KEY):
            key = ctx.secrets.get(comp.MAIL_RESEND_KEY)
        if not key:
            return StepResult.fail("STEP_FIELD_MISSING", "api_key")
        api = mail.Resend(key, ctx.http)
        sender = f"{name} <{address}>" if name else address
        try:
            found = api.domain(domain)
        except InstallerError as exc:
            if not exc.detail.startswith("a sending-only key"):
                raise
            return _send_only(ctx, api, sender, address, to, domain)
        records = list(found.get("records") or [])
        has_dmarc = any(t.startswith("v=DMARC1") for t in mail.txt(f"_dmarc.{domain}", ctx.http))
        if not has_dmarc:
            records.append(mail.dmarc_record(domain))
        cloudflare = _cloudflare(ctx)
        zone = _make_records(cloudflare, domain, records) if cloudflare is not None else None
        made = zone is not None
        lines = mail.record_lines(records, domain, zone)
        if found.get("status") != "verified":
            api.verify(found["id"])
            how = (
                "The installer made them at Cloudflare" if made else "Add these records at your DNS provider"
            )
            return StepResult.fail(
                "MAIL_DOMAIN_NOT_VERIFIED",
                f"Resend has not verified {domain} yet. {how}. Resend usually sees them within a few minutes;"
                " while this page is open, the installer checks again on its own.",
                records=lines,
                domain=domain,
                recheck_seconds=str(RECHECK_SECONDS),
            )
        api.send(sender, to, mail.SUBJECT, mail.test_text())
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    warning = None if has_dmarc or made else "MAIL_DMARC_MISSING"
    outputs = {"sender": sender, "domain": domain}
    if warning:
        outputs["records"] = mail.record_lines([mail.dmarc_record(domain)], domain)
    return StepResult.passed(
        detail=f"Resend sent a test message to {to} from {address}", warning=warning, **outputs
    )


def _send_only(
    ctx: StepContext, api: mail.Resend, sender: str, address: str, to: str, domain: str
) -> StepResult:
    """A sending-only key cannot read or add the domain, but it can send from a domain Resend has already
    verified, which the test message proves (V2-MAIL-06). Its records are then not made or listed."""
    try:
        api.send(sender, to, mail.SUBJECT, mail.test_text())
    except InstallerError as exc:
        return StepResult.fail("MAIL_RESEND_KEY_SEND_ONLY", f"{domain}: {exc.detail}")
    has_dmarc = any(t.startswith("v=DMARC1") for t in mail.txt(f"_dmarc.{domain}", ctx.http))
    outputs = {"sender": sender, "domain": domain}
    if not has_dmarc:
        outputs["records"] = mail.record_lines([mail.dmarc_record(domain)], domain)
    return StepResult.passed(
        detail=(
            f"Resend sent a test message to {to} from {address}, with a key that may only send: {domain} was "
            "already verified at Resend"
        ),
        warning=None if has_dmarc else "MAIL_DMARC_MISSING",
        **outputs,
    )


def _fingerprint(values: dict[str, str]) -> str:
    return "|".join(values.get(k, "").strip().lower() for k in ("host", "port", "user", "sender", "test_to"))


@step(
    id="mail.smtp",
    title="Send email through your own mail server",
    explain=(
        "The hub and the store send through your mail server with STARTTLS, usually on port 587. Enter its "
        "details and the address to send from. The installer sends a test message with a code: enter the "
        "code here to show it arrived. Gmail and Microsoft 365 work with an app password, but they limit how"
        " much a shop can send."
    ),
    collect=(
        Field(name="host", label="Mail server", help="For example smtp.yourprovider.com."),
        Field(name="port", label="Port", default="587", help="The STARTTLS port, usually 587."),
        Field(name="user", label="User name", required=False),
        Field(name="password", label="Password", kind="secret", required=False),
        Field(name="sender", label="Send from", help=SENDER_HELP),
        Field(name="test_to", label="Send a test message to", help=TEST_HELP),
        Field(
            name="code", label="Code from the test message", required=False, help="Leave empty to send it."
        ),
    ),
    verify_description=(
        "Sends a message with a code through the server, then compares the code entered. Checks SPF, DKIM "
        "and DMARC on the sending domain."
    ),
    deferrable=False,
)
def smtp(ctx: StepContext, values: dict[str, str]) -> StepResult:
    try:
        name, address = mail.address(values["sender"])
        _, to = mail.address(values["test_to"])
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    host = values["host"].strip().lower().rstrip(".")
    try:
        port = int(values["port"].strip() or mail.RESEND_SMTP_PORT)
    except ValueError:
        return StepResult.fail("INTERVIEW_ANSWER_INVALID", f"port {values['port']!r}")
    if port == 465:
        return StepResult.fail("MAIL_SMTP_FAILED", "the hub sends with STARTTLS: use the server's port 587")
    previous, fingerprint, code = ctx.previous, _fingerprint(values), values.get("code", "").strip()
    sender = f"{name} <{address}>" if name else address
    sent = previous.get("code_hash") and previous.get("fingerprint") == fingerprint
    if code and sent:
        if mail.code_hash(code, previous["salt"]) != previous["code_hash"]:
            return StepResult.fail("MAIL_CODE_WRONG", f"not the code sent to {to}", **previous)
        domain = address.rsplit("@", 1)[1]
        found = mail.auth_records(domain, ctx.http)
        missing = [k.upper() for k, ok in found.items() if not ok]
        outputs = {"host": host, "port": str(port), "user": values.get("user", "").strip(), "sender": sender}
        if not found["dmarc"]:
            outputs["records"] = mail.record_lines([mail.dmarc_record(domain)], domain)
        warning = None
        detail = f"{host} delivered the test message to {to}"
        if mail.throttled(host):
            warning = "MAIL_PROVIDER_THROTTLES"
        elif missing:
            warning = "MAIL_AUTH_RECORDS_MISSING"
        if missing:
            detail += f"; {domain} has no {', '.join(missing)} record"
        return StepResult.passed(detail=detail, warning=warning, **outputs)
    new = mail.new_code()
    salt = random_secrets.token_hex(8)
    try:
        mail.smtp_send(
            ctx.smtp,
            host,
            port,
            values.get("user", "").strip(),
            values.get("password", ""),
            sender,
            to,
            mail.SUBJECT,
            mail.test_text(new),
        )
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    return StepResult.fail(
        "MAIL_CONFIRM_CODE",
        f"A message with a code went to {to}. Enter the code to finish.",
        code_hash=mail.code_hash(new, salt),
        salt=salt,
        fingerprint=fingerprint,
    )

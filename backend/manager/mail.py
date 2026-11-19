"""Email for the hub and the store (V2-MAIL-01 to V2-MAIL-05, decisions 28 to 32).

Two ways to send: Resend, whose API adds the sending domain and reports when its DNS records are in place,
and the owner's own SMTP server. Either way the hub and the store's WordPress send through SMTP with
STARTTLS (the hub only speaks STARTTLS): Resend's SMTP relay is ``smtp.resend.com`` with the user ``resend``
and the API key as the password.

DNS lookups for SPF, DKIM and DMARC go through DNS over HTTPS, so they see what the internet sees, not a
home router's view.
"""

import hashlib
import secrets as random_secrets
import smtplib
import ssl
from collections.abc import Callable
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any

import httpx

from manager.errors import InstallerError

RESEND_API = "https://api.resend.com"
RESEND_KEYS_PAGE = "https://resend.com/api-keys"
RESEND_SMTP_HOST = "smtp.resend.com"
RESEND_SMTP_PORT = 587
RESEND_SMTP_USER = "resend"
DOH = "https://cloudflare-dns.com/dns-query"
# Monitor only (V2-MAIL-05): reports, and nothing rejected while the owner sees what sends as the domain.
DMARC = "v=DMARC1; p=none;"
# Providers whose app passwords throttle a shop's mail (V2-MAIL-03).
THROTTLED = ("gmail.com", "googlemail.com", "office365.com", "outlook.com", "hotmail.com", "live.com")
# Selectors tried when checking an SMTP sender's DKIM; the owner's provider may use another.
DKIM_SELECTORS = ("default", "google", "selector1", "selector2", "k1", "s1", "s2", "mail", "dkim", "resend")
SUBJECT = "OpenPrintHQ test message"


def _default_http() -> httpx.Client:
    return httpx.Client(timeout=20, follow_redirects=False)


def address(text: str) -> tuple[str, str]:
    """(display name, address) of a from line such as ``Shop <orders@example.com>``; refuses anything else."""
    name, addr = parseaddr(text.strip())
    if "@" not in addr or "." not in addr.rsplit("@", 1)[1] or " " in addr:
        raise InstallerError("INTERVIEW_ANSWER_INVALID", f"{text!r} is not an email address")
    return name, addr.lower()


def domain_of(text: str) -> str:
    return address(text)[1].rsplit("@", 1)[1]


# DNS, as the internet sees it


def txt(name: str, http: Callable[[], httpx.Client] = _default_http) -> list[str]:
    try:
        with http() as client:
            response = client.get(
                DOH, params={"name": name, "type": "TXT"}, headers={"accept": "application/dns-json"}
            )
        answers = response.json().get("Answer") or []
    except (httpx.HTTPError, ValueError):
        return []
    return [
        "".join(part for part in str(a.get("data", "")).split('"') if part.strip())
        for a in answers
        if a.get("type") == 16
    ]


def auth_records(domain: str, http: Callable[[], httpx.Client] = _default_http) -> dict[str, bool]:
    """Whether the domain has SPF, a DKIM key at one of the usual selectors, and DMARC."""
    spf = any(t.startswith("v=spf1") for t in txt(domain, http))
    dkim = any(
        any("p=" in t for t in txt(f"{selector}._domainkey.{domain}", http)) for selector in DKIM_SELECTORS
    )
    dmarc = any(t.startswith("v=DMARC1") for t in txt(f"_dmarc.{domain}", http))
    return {"spf": spf, "dkim": dkim, "dmarc": dmarc}


# Resend


class Resend:
    def __init__(self, key: str, http: Callable[[], httpx.Client] = _default_http) -> None:
        self.key = key
        self.http = http

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            with self.http() as client:
                response = client.request(
                    method, f"{RESEND_API}{path}", headers={"Authorization": f"Bearer {self.key}"}, **kwargs
                )
        except httpx.HTTPError as exc:
            raise InstallerError("MAIL_RESEND_UNREACHABLE", f"api.resend.com: {type(exc).__name__}") from None
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code in (401, 403):
            name = body.get("name", "") if isinstance(body, dict) else ""
            detail = (
                "a sending-only key cannot add a domain" if name == "restricted_api_key" else "key refused"
            )
            raise InstallerError("MAIL_RESEND_KEY_INVALID", detail)
        if response.status_code >= 400:
            message = body.get("message", "") if isinstance(body, dict) else ""
            raise InstallerError(
                "MAIL_RESEND_REFUSED", f"{method} {path}: {response.status_code} {message}".strip()
            )
        return body

    def domain(self, name: str) -> dict[str, Any]:
        """The domain at Resend, added if it is not there yet, with its records and status."""
        listed = self._call("GET", "/domains").get("data") or []
        found = next((d for d in listed if d.get("name") == name), None)
        if found is None:
            found = self._call("POST", "/domains", json={"name": name})
        return self._call("GET", f"/domains/{found['id']}")

    def verify(self, domain_id: str) -> None:
        self._call("POST", f"/domains/{domain_id}/verify")

    def send(self, sender: str, to: str, subject: str, text: str) -> str:
        sent = self._call(
            "POST", "/emails", json={"from": sender, "to": [to], "subject": subject, "text": text}
        )
        return str(sent.get("id", ""))


def fqdn(record_name: str, domain: str, zone: str | None = None) -> str:
    """A record's full name. Resend names a sending subdomain's records from the zone, not from the sending
    domain: for ``mail.shop.example`` its DKIM record is ``resend._domainkey.mail``, in the zone
    ``shop.example``. Without the zone, the last two labels are taken for it."""
    name = record_name.rstrip(".")
    if not name or name == "@":
        return domain
    if name == domain or name.endswith(f".{domain}"):
        return name
    base = zone or ".".join(domain.split(".")[-2:])
    sub = domain[: -len(base) - 1] if domain.endswith(f".{base}") else ""
    if sub and (name == sub or name.endswith(f".{sub}")):
        return f"{name}.{base}"
    return f"{name}.{domain}"


def record_lines(records: list[dict[str, Any]], domain: str, zone: str | None = None) -> str:
    """The records to add, one per line, for the owner to copy (V2-CF-02)."""
    lines = []
    for r in records:
        priority = f" (priority {r['priority']})" if r.get("priority") is not None else ""
        lines.append(f"{r['type']}  {fqdn(r['name'], domain, zone)}  {r['value']}{priority}")
    return "\n".join(lines)


def dmarc_record(domain: str) -> dict[str, Any]:
    return {"record": "DMARC", "type": "TXT", "name": f"_dmarc.{domain}", "value": DMARC}


# SMTP

Smtp = Callable[[str, int], Any]


def _default_smtp(host: str, port: int) -> smtplib.SMTP:
    return smtplib.SMTP(host, port, timeout=20)


def throttled(host: str) -> bool:
    host = host.lower().rstrip(".")
    return any(host == p or host.endswith(f".{p}") for p in THROTTLED)


def new_code() -> str:
    return f"{random_secrets.randbelow(1_000_000):06d}"


def code_hash(code: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{code.strip()}".encode()).hexdigest()


def smtp_send(
    smtp: Smtp, host: str, port: int, user: str, password: str, sender: str, to: str, subject: str, text: str
) -> None:
    """Sends one message the way the hub does: STARTTLS, then sign in."""
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = sender, to, subject
    message.set_content(text)
    try:
        with smtp(host, port) as session:
            session.ehlo()
            session.starttls(context=ssl.create_default_context())
            session.ehlo()
            if user:
                session.login(user, password)
            session.send_message(message)
    except smtplib.SMTPAuthenticationError:
        raise InstallerError(
            "MAIL_SMTP_AUTH_FAILED", f"{host}: the user name or password was refused"
        ) from None
    except smtplib.SMTPNotSupportedError:
        raise InstallerError("MAIL_SMTP_FAILED", f"{host}:{port} does not offer STARTTLS") from None
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        raise InstallerError(
            "MAIL_SMTP_FAILED", f"{host}:{port}: {type(exc).__name__} {exc}".strip()
        ) from None


def test_text(code: str = "") -> str:
    lines = ["This message is from the OpenPrintHQ installer, checking that the hub can send email."]
    if code:
        lines += ["", f"The code to enter in the installer: {code}"]
    return "\n".join(lines) + "\n"

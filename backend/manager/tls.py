"""TLS for a hub used only at home (decision 87, V1-PROXY-05).

A public certificate authority will not issue a certificate for a name it cannot check from the internet,
so a LAN-only install gets its own authority: created once per install, its key kept in the secret store,
and its certificate offered for download with instructions for trusting it on each kind of device. The
hub's certificate is issued from it and given to Caddy, the managed proxy, as a file.

The authority is limited to the names of this install (a name constraint), so even if its key leaked it
could not be used to impersonate any other site to a device that trusts it.
"""

import datetime as dt
from dataclasses import dataclass

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from manager.errors import InstallerError
from manager.plan.models import Plan
from manager.secrets import SecretStore

CA_KEY = "secret:tls.ca_key"
CA_CERT = "secret:tls.ca_cert"
HUB_KEY = "secret:tls.hub_key"
HUB_CERT = "secret:tls.hub_cert"

CA_DAYS = 3650
# Apple devices refuse certificates valid for more than 398 days, so the hub's stays under that. In its
# last 30 days it is issued again by any apply, and by the manager itself at night (V1-PROXY-09).
LEAF_DAYS = 397
RENEW_BEFORE = dt.timedelta(days=30)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _key_pem(key: ec.EllipticCurvePrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


def _cert_pem(cert: x509.Certificate) -> str:
    return cert.public_bytes(serialization.Encoding.PEM).decode()


# Top-level names that are never public, so an authority may cover all of them safely.
LOCAL_TLDS = {"lan", "local", "home", "internal", "localdomain", "test", "intranet", "corp", "private"}


def _domain_root(hostname: str) -> str:
    """The name the authority is constrained to: the hub's parent domain (hub.home.example.org gives
    home.example.org), a private top-level name for a two-label name (hub.lan gives lan), or else the name
    itself, so a public-looking domain is never covered beyond the one name."""
    labels = hostname.split(".")
    if len(labels) > 2:
        return ".".join(labels[1:])
    if labels[-1] in LOCAL_TLDS:
        return labels[-1]
    return hostname


def create_ca(install_id: str, hostnames: list[str]) -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "OpenPrintHQ"),
            x509.NameAttribute(NameOID.COMMON_NAME, f"OpenPrintHQ local authority {install_id}"),
        ]
    )
    permitted = sorted({_domain_root(h) for h in hostnames})
    now = _now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=CA_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.NameConstraints(
                permitted_subtrees=[x509.DNSName(d) for d in permitted], excluded_subtrees=None
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    return _cert_pem(cert), _key_pem(key)


def issue(ca_cert_pem: str, ca_key_pem: str, hostnames: list[str]) -> tuple[str, str]:
    ca_cert = x509.load_pem_x509_certificate(ca_cert_pem.encode())
    ca_key = serialization.load_pem_private_key(ca_key_pem.encode(), password=None)
    key = ec.generate_private_key(ec.SECP256R1())
    now = _now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostnames[0])]))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=LEAF_DAYS))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(h) for h in hostnames]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_cert.public_key()),  # type: ignore[arg-type]
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())  # type: ignore[arg-type]
    )
    return _cert_pem(cert), _key_pem(key)


@dataclass(frozen=True)
class CertInfo:
    names: tuple[str, ...]
    not_after: dt.datetime
    issuer: str


def describe(cert_pem: str) -> CertInfo:
    cert = x509.load_pem_x509_certificate(cert_pem.encode())
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names = tuple(sorted(san.get_values_for_type(x509.DNSName)))
    except x509.ExtensionNotFound:
        names = ()
    return CertInfo(names=names, not_after=cert.not_valid_after_utc, issuer=cert.issuer.rfc4514_string())


def lan_hostnames(plan: Plan) -> list[str]:
    return sorted(set(plan.hostnames.values()), key=lambda h: (h != plan.hostnames["hub"], h))


def home_names(plan: Plan) -> list[str]:
    """The names with no public certificate, which get one from the installation's own authority."""
    from manager import components as comp

    return [name for name in lan_hostnames(plan) if name not in comp.acme_names(plan)]


def authority_covers(ca_cert_pem: str, hostnames: list[str]) -> bool:
    """Whether the authority's name constraint allows every name, as after a restore onto a new domain."""
    cert = x509.load_pem_x509_certificate(ca_cert_pem.encode("ascii"))
    try:
        constraint = cert.extensions.get_extension_for_class(x509.NameConstraints).value
    except x509.ExtensionNotFound:
        return True
    roots = [str(d.value).lstrip(".").lower() for d in (constraint.permitted_subtrees or [])]
    return all(any(h == r or h.endswith("." + r) for r in roots) for h in hostnames)


def ensure_lan_certificates(plan: Plan, store: SecretStore, names: list[str] | None = None) -> bool:
    """Create the authority once, and (re)issue the hub's certificate when the names changed or it is in its
    last 30 days. Returns whether anything was created. ``names`` narrows the certificate to the names that
    get no public one: a name in it is one the proxy serves from it, so a public name there would never get
    its Let's Encrypt certificate (Caddy skips a name a loaded certificate already covers)."""
    names = names or lan_hostnames(plan)
    changed = False
    try:
        renewed = False
        if not store.has(CA_KEY) or not authority_covers(store.get(CA_CERT), names):
            # A new authority means every device has to trust it again; restore says so.
            cert, key = create_ca(plan.install_id, names)
            store.put(CA_CERT, cert)
            store.put(CA_KEY, key)
            changed = renewed = True
        current = None if renewed or not store.has(HUB_CERT) else describe(store.get(HUB_CERT))
        stale = current is None or set(current.names) != set(names)
        stale = stale or current.not_after - _now() < RENEW_BEFORE
        if stale:
            cert, key = issue(store.get(CA_CERT), store.get(CA_KEY), names)
            store.put(HUB_CERT, cert)
            store.put(HUB_KEY, key)
            changed = True
    except ValueError as exc:
        raise InstallerError("TLS_CA_FAILED", str(exc)) from None
    return changed


TRUST_INSTRUCTIONS: dict[str, str] = {
    "windows": (
        "Double-click the downloaded file, choose Install Certificate, then Local Machine, then "
        "Place all certificates in the following store, Browse, and Trusted Root Certification Authorities."
    ),
    "macos": (
        "Double-click the downloaded file to add it to Keychain Access, open it there, expand Trust, and set "
        "When using this certificate to Always Trust."
    ),
    "linux": (
        "Copy the file to /usr/local/share/ca-certificates/artisanhub.crt and run "
        "sudo update-ca-certificates. "
        "Firefox keeps its own list: Settings, Privacy and Security, View Certificates, Authorities, Import."
    ),
    "ios": (
        "Open the file on the device and install the profile from Settings, then turn it on under General, "
        "About, Certificate Trust Settings."
    ),
    "android": (
        "Open Settings, Security, Encryption and credentials, Install a certificate, CA certificate, and "
        "choose the downloaded file."
    ),
}

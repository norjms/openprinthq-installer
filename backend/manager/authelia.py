"""Signing in: Authelia, with LLDAP behind it holding the people and groups (round 29).

Authelia is the OpenID Connect provider the hub signs people in through, served under the hub's name at
/authelia (decision 133, round 29), and the forward-auth that OpenPrintHQ Farm's router asks. LLDAP is the
directory: people, their groups, and their passwords. Neither is published; people reach Authelia through the
proxy, and nobody reaches LLDAP from outside the stack.

The installer writes Authelia's whole configuration as one file in its volume (secrets included: only Authelia
mounts it), from the plan and the secret store, so the same plan always gives the same file. A changed file
replaces the container (its digest is in the container's environment).

Passwords are never chosen here. The owner's login is made in LLDAP without one; the owner chooses it on the
hub's own one-time page, from a link the hub gives the installer. Authelia's own password reset stays off:
its "Forgot your password?" opens the hub's reset page, https://<hub>/account/password (V2-SIGN-04,
password_reset.custom_url), which emails a one-time link when the hub has mail set up and says to ask the
hub's owner when it has not. With a custom address, Authelia registers none of its own reset endpoints
(internal/server/handlers.go of the pinned release registers /api/reset-password/* only when the reset is on
and no custom address is set).
"""

import functools
import hashlib
import json
from typing import Any

from manager import components as comp
from manager.plan import Mode, Plan
from manager.secrets import SecretStore

CONFIG_FILE = "configuration.yml"
# The hub's page where someone who forgot their password asks for a one-time link (V2-SIGN-04).
RESET_PATH = "/account/password"
CONFIG_DIR = "/config"
HEADER_BYTES = 32 * 1024  # the longest request and answer headers Authelia takes

# Files Authelia serves from its volume (server.asset_path). The sign-in page reads the installation's name
# from INSTALL_FILE (V2-SIGN-02).
ASSET_DIR = "assets"
INSTALL_FILE = f"{ASSET_DIR}/locales/en/install.json"
BASE_DN = "dc=artisanhub,dc=local"
# The hub's admin and user groups (the hub's own defaults), the farm's owner and user groups, and the
# people besides the owners who may open OrcaSlicer in the browser (the hub's owner turns it on per person
# on People).
ADMIN_GROUP = "hub-admins"
USER_GROUP = "hub-users"
OPHQ_OWNER_GROUP = "openprinthq-owners"
OPHQ_USER_GROUP = "openprinthq-users"
ORCASLICER_GROUP = "orcaslicer-users"
# Accounts in LLDAP: its own administrator, the hub's (it makes the logins of people it invites), Authelia's
# (read only), and the owner's.
LLDAP_ADMIN = "admin"
HUB_ACCOUNT = "hub"
AUTHELIA_ACCOUNT = "authelia"
OWNER = "owner"


# When the one sign-in ends, for the hub and every app (V2-SIGN-05): this long after the password was typed,
# this long with nobody there, and with "Keep me signed in" this long after the password with no other limit.
SESSION_TOTAL = "12h"
SESSION_IDLE = "2h"
SESSION_KEPT = "30d"


def public_url(plan: Plan) -> str:
    return comp.auth_public_url(plan)


def issuer(plan: Plan) -> str:
    return public_url(plan)


def owner_email(plan: Plan) -> str:
    return comp.owner_email(plan)


def _q(value: str) -> str:
    """A YAML scalar, quoted: JSON strings are valid YAML."""
    return json.dumps(value)


def _block(text: str, indent: int) -> str:
    pad = " " * indent
    return "\n".join(pad + line for line in text.strip().splitlines())


def configuration(plan: Plan, secrets: SecretStore, smtp: dict[str, str] | None = None) -> str:
    """Authelia's configuration for this installation."""
    hub = plan.hostnames["hub"]
    auth = public_url(plan)
    farm = comp.ophq_mode(plan) is Mode.MANAGED
    redirect = f"https://{hub}/auth/callback"
    rules = []
    if farm:
        # OpenPrintHQ Farm's router asks for every page of the farm; only its owners and users get in.
        rules.append(
            "    - domain: " + _q(hub) + "\n"
            "      resources:\n"
            f"        - {_q('^' + comp.OPHQ_PATH + '([/?].*)?$')}\n"
            "      subject:\n"
            f"        - {_q('group:' + OPHQ_OWNER_GROUP)}\n"
            f"        - {_q('group:' + OPHQ_USER_GROUP)}\n"
            "      policy: one_factor"
        )
    if comp.orcaslicer_mode(plan) is Mode.MANAGED:
        # The OrcaSlicer desktop (round 30), which the proxy asks about: the owners always, and the people
        # the hub's owner gives it on People (its own group, not the hub's or the farm's users). It is one
        # desktop, with one set of profiles, and can reach everything on the stack network.
        rules.append(
            "    - domain: " + _q(hub) + "\n"
            "      resources:\n"
            f"        - {_q('^' + comp.ORCASLICER_PATH + '([/?].*)?$')}\n"
            "      subject:\n"
            f"        - {_q('group:' + ADMIN_GROUP)}\n"
            f"        - {_q('group:' + OPHQ_OWNER_GROUP)}\n"
            f"        - {_q('group:' + ORCASLICER_GROUP)}\n"
            "      policy: one_factor"
        )
    for app in comp.installed_apps(plan):
        if app.id == "orcaslicer":
            continue
        # Every other desktop app (manager.desktop_apps), as OrcaSlicer: the owners and the app's own group.
        rules.append(
            "    - domain: " + _q(hub) + "\n"
            "      resources:\n"
            f"        - {_q('^' + app.path + '([/?].*)?$')}\n"
            "      subject:\n"
            f"        - {_q('group:' + ADMIN_GROUP)}\n"
            f"        - {_q('group:' + OPHQ_OWNER_GROUP)}\n"
            f"        - {_q('group:' + app.group)}\n"
            "      policy: one_factor"
        )
    if comp.laser_mode(plan) is Mode.MANAGED:
        # OpenPrintHQ Laser (crafts, V2-CRAFT-03), which the proxy asks about: anyone who signs in to the hub.
        # It converts files in the person's browser and keeps nothing, so there is nothing to keep apart.
        rules.append(
            "    - domain: " + _q(hub) + "\n"
            "      resources:\n"
            f"        - {_q('^' + comp.LASER_PATH + '([/?].*)?$')}\n"
            "      policy: one_factor"
        )
    if comp.models_mode(plan) is Mode.MANAGED:
        # The model library, which the proxy asks about too: anyone who signs in to the hub. What each person
        # may do in it follows from their groups, which it reads when they sign in.
        rules.append(
            "    - domain: " + _q(hub) + "\n"
            "      resources:\n"
            f"        - {_q('^' + comp.MODELS_PATH + '([/?].*)?$')}\n"
            "      policy: one_factor"
        )
    # The hub itself asks about every request that comes with a sign-in (V2-SIGN-05, the hub's
    # docs/sign-in.md), always about this one path: anyone signed in. Who may do what in the hub is the hub's.
    rules.append(
        "    - domain: " + _q(hub) + "\n"
        "      resources:\n"
        f"        - {_q('^' + comp.HUB_SESSION_PATH + '$')}\n"
        "      policy: one_factor"
    )
    # The installer under the hub's name (B45): the hub's admins only.
    rules.append(
        "    - domain: " + _q(hub) + "\n"
        "      resources:\n"
        f"        - {_q('^' + comp.MANAGE_PATH + '([/?].*)?$')}\n"
        "      subject:\n"
        f"        - {_q('group:' + ADMIN_GROUP)}\n"
        "      policy: one_factor"
    )
    access = "\n".join(rules)
    # Forward-auth is asked by the farm's router and, for the OrcaSlicer desktop and OpenPrintHQ Laser, by the
    # proxy. With neither,
    # no rule is needed, and Authelia then wants a default that signs people in rather than one that denies
    # (its own rule).
    default = "deny" if rules else "one_factor"
    if smtp:
        notifier = (
            "notifier:\n"
            "  smtp:\n"
            f"    address: {_q('submission://' + smtp['host'] + ':' + smtp['port'])}\n"
            f"    username: {_q(smtp['user'])}\n"
            f"    password: {_q(smtp['password'])}\n"
            f"    sender: {_q(smtp['from'])}\n"
        )
    else:
        notifier = "notifier:\n  filesystem:\n    filename: /config/notifications.txt\n"
    return (
        f"# Authelia for {plan.install_id}, written by the installer. Changes here are replaced.\n"
        "theme: auto\n"
        "server:\n"
        f"  address: {_q('tcp://:' + str(comp.AUTHELIA_PORT) + comp.AUTH_PATH)}\n"
        f"  asset_path: {_q(CONFIG_DIR + '/' + ASSET_DIR)}\n"
        # The hub's name carries every app's cookies, and Authelia's own 4 KB is all of a request's headers: with a few
        # desktops opened, typing the password again answered 431.
        f"  buffers:\n    read: {HEADER_BYTES}\n    write: {HEADER_BYTES}\n"
        "log:\n  level: info\n"
        "telemetry:\n  metrics:\n    enabled: false\n"
        "identity_validation:\n"
        "  reset_password:\n"
        f"    jwt_secret: {_q(secrets.get(comp.AUTH_RESET_SECRET))}\n"
        "authentication_backend:\n"
        "  password_reset:\n    disable: false\n"
        f"    custom_url: {_q('https://' + hub + RESET_PATH)}\n"
        "  password_change:\n    disable: true\n"
        "  refresh_interval: 1m\n"
        "  ldap:\n"
        "    implementation: lldap\n"
        f"    address: {_q('ldap://' + comp.LLDAP_HOST + ':' + str(comp.LLDAP_LDAP_PORT))}\n"
        f"    base_dn: {_q(BASE_DN)}\n"
        f"    user: {_q(f'uid={AUTHELIA_ACCOUNT},ou=people,{BASE_DN}')}\n"
        f"    password: {_q(secrets.get(comp.AUTH_LDAP_PASSWORD))}\n"
        "access_control:\n"
        f"  default_policy: {default}\n" + ("  rules:\n" + access + "\n" if access else "") + "session:\n"
        f"  secret: {_q(secrets.get(comp.AUTH_SESSION_SECRET))}\n"
        "  name: artisanhub_session\n"
        f"  expiration: {SESSION_TOTAL}\n"
        f"  inactivity: {SESSION_IDLE}\n"
        f"  remember_me: {SESSION_KEPT}\n"
        "  cookies:\n"
        f"    - domain: {_q(hub)}\n"
        f"      authelia_url: {_q(auth)}\n"
        f"      default_redirection_url: {_q('https://' + hub + '/')}\n"
        # Kept in Valkey, not in Authelia's memory, so restarting Authelia or the machine signs nobody out.
        "  redis:\n"
        f"    host: {_q(comp.AUTH_SESSIONS_HOST)}\n"
        f"    port: {comp.AUTH_SESSIONS_PORT}\n"
        f"    password: {_q(secrets.get(comp.AUTH_SESSIONS_PASSWORD))}\n"
        "regulation:\n  max_retries: 5\n  find_time: 2m\n  ban_time: 10m\n"
        "storage:\n"
        f"  encryption_key: {_q(secrets.get(comp.AUTH_STORAGE_KEY))}\n"
        "  postgres:\n"
        f"    address: {_q('tcp://' + comp.POSTGRES_HOST + ':5432')}\n"
        f"    database: {_q(comp.AUTHELIA_DB)}\n"
        f"    username: {_q(comp.AUTHELIA_DB)}\n"
        f"    password: {_q(secrets.get(comp.AUTH_DB_PASSWORD))}\n" + notifier + "identity_providers:\n"
        "  oidc:\n"
        f"    hmac_secret: {_q(secrets.get(comp.AUTH_HMAC_SECRET))}\n"
        "    jwks:\n"
        "      - key_id: artisanhub\n"
        "        algorithm: RS256\n"
        "        use: sig\n"
        "        key: |\n" + _block(secrets.get(comp.AUTH_JWKS_KEY), 10) + "\n"
        "    claims_policies:\n"
        "      hub:\n"
        # The hub reads who signed in, and their groups, from the ID token itself.
        "        id_token: [email, email_verified, name, preferred_username, groups]\n"
        "    clients:\n"
        f"      - client_id: {_q(comp.OIDC_CLIENT_ID)}\n"
        "        client_name: OpenPrintHQ\n"
        f"        client_secret: {_q(client_secret_digest(secrets.get(comp.AUTH_CLIENT_SECRET)))}\n"
        "        public: false\n"
        "        authorization_policy: one_factor\n"
        "        consent_mode: implicit\n"
        "        claims_policy: hub\n"
        "        require_pkce: true\n"
        "        pkce_challenge_method: S256\n"
        f"        redirect_uris: [{_q(redirect)}]\n"
        "        scopes: [openid, email, profile, groups, offline_access]\n"
        "        grant_types: [authorization_code, refresh_token]\n"
        "        response_types: [code]\n"
        "        token_endpoint_auth_method: client_secret_basic\n"
        + _models_client(plan, secrets)
        + _store_client(plan, secrets)
    )


def _store_client(plan: Plan, secrets: SecretStore) -> str:
    """The store's client (B36): the store's administrator signs in to WordPress with their OpenPrintHQ
    login. The authorization code with PKCE, the client secret in the Basic header, and who signed in from
    the userinfo endpoint."""
    if comp.store_mode(plan) is not Mode.MANAGED or not secrets.has(comp.STORE_CLIENT_SECRET):
        return ""
    return (
        f"      - client_id: {_q(comp.STORE_OIDC_CLIENT_ID)}\n"
        "        client_name: OpenPrintHQ store\n"
        f"        client_secret: {_q(client_secret_digest(secrets.get(comp.STORE_CLIENT_SECRET)))}\n"
        "        public: false\n"
        "        authorization_policy: one_factor\n"
        "        consent_mode: implicit\n"
        "        require_pkce: true\n"
        "        pkce_challenge_method: S256\n"
        f"        redirect_uris: [{_q(comp.store_sso_redirect_uri(plan))}]\n"
        "        scopes: [openid, email, profile, groups]\n"
        "        grant_types: [authorization_code]\n"
        "        response_types: [code]\n"
        "        token_endpoint_auth_method: client_secret_basic\n"
    )


def _models_client(plan: Plan, secrets: SecretStore) -> str:
    """The model library's client (round 34): it signs people in with the authorization code and a client
    secret in the Basic header, and reads their groups to give the hub's admins its admin role."""
    if comp.models_mode(plan) is not Mode.MANAGED:
        return ""
    return (
        f"      - client_id: {_q(comp.MODELS_OIDC_CLIENT_ID)}\n"
        "        client_name: OpenPrintHQ Models\n"
        f"        client_secret: {_q(client_secret_digest(secrets.get(comp.MODELS_CLIENT_SECRET)))}\n"
        "        public: false\n"
        "        authorization_policy: one_factor\n"
        "        consent_mode: implicit\n"
        "        claims_policy: hub\n"
        f"        redirect_uris: [{_q(comp.models_redirect_uri(plan))}]\n"
        "        scopes: [openid, email, profile, groups]\n"
        "        grant_types: [authorization_code]\n"
        "        response_types: [code]\n"
        "        token_endpoint_auth_method: client_secret_basic\n"
    )


def install_info(plan: Plan) -> str:
    """What the sign-in page says it is signing in to: the installation's name (its first team's), or the
    hub's name when there is none. Nothing secret: anyone can read it before signing in."""
    return json.dumps({"name": plan.workspace_name or plan.hostnames["hub"]}) + "\n"


def files(plan: Plan, secrets: SecretStore) -> dict[str, str]:
    """Every file of Authelia's volume, by its path in the volume."""
    return {CONFIG_FILE: configuration(plan, secrets), INSTALL_FILE: install_info(plan)}


@functools.lru_cache(maxsize=8)
def client_secret_digest(secret: str) -> str:
    """The hub's client secret as Authelia stores it: a PBKDF2-SHA512 digest in its crypt format, since a
    plaintext secret is deprecated. The salt comes from the secret itself, so the same secret always gives
    the same configuration (and the container is not replaced for nothing); the secret is long and random."""
    import base64

    rounds = 310000
    salt = hashlib.sha256(b"artisanhub-oidc-salt:" + secret.encode()).digest()[:16]
    key = hashlib.pbkdf2_hmac("sha512", secret.encode(), salt, rounds)

    def ab64(raw: bytes) -> str:
        return base64.b64encode(raw).decode().rstrip("=").replace("+", ".")

    return f"$pbkdf2-sha512${rounds}${ab64(salt)}${ab64(key)}"


def digest(config: str) -> str:
    return hashlib.sha256(config.encode()).hexdigest()[:16]


def new_jwks_key() -> str:
    """The RSA key Authelia signs ID tokens with, as PKCS#8 PEM."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


def lldap_env(plan: Plan) -> dict[str, str]:
    return {
        # Since 0.6.4 LLDAP listens on :: by default, which a machine with IPv6 switched off cannot.
        "LLDAP_HTTP_HOST": "0.0.0.0",
        "LLDAP_LDAP_HOST": "0.0.0.0",
        "LLDAP_LDAP_BASE_DN": BASE_DN,
        "LLDAP_HTTP_URL": f"http://{comp.LLDAP_HOST}:{comp.LLDAP_HTTP_PORT}",
        "TZ": "Etc/UTC",
    }


def lldap_secret_env(plan: Plan, secrets: SecretStore) -> dict[str, str]:
    from urllib.parse import quote

    password = quote(secrets.get(comp.LLDAP_DB_PASSWORD), safe="")
    return {
        "LLDAP_JWT_SECRET": secrets.get(comp.LLDAP_JWT_SECRET),
        "LLDAP_KEY_SEED": secrets.get(comp.LLDAP_KEY_SEED),
        "LLDAP_LDAP_USER_PASS": secrets.get(comp.LLDAP_ADMIN_PASSWORD),
        "LLDAP_DATABASE_URL": f"postgres://{comp.LLDAP_DB}:{password}@{comp.POSTGRES_HOST}:5432/{comp.LLDAP_DB}",
    }


def summary(plan: Plan) -> dict[str, Any]:
    return {"url": public_url(plan), "owner": comp.owner(plan), "owner_email": owner_email(plan)}

"""Setting up Authentik for the hub (decision 11, V1-AUTH-01, V1-AUTH-04).

The hub signs people in only through OpenID Connect (decision 80), so Authentik needs an OAuth2 provider for
it, an application, and the two groups the hub reads: admins and users. This module creates them through
Authentik's API with one token, and finds each by name first and changes it only where it differs, so
running it again changes nothing.

The same objects can be made without a token, from the generated blueprint (V1-AUTH-03); see ``blueprint``.
"""

from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from manager.errors import InstallerError

SLUG = "artisanhub"
APP_NAME = "ArtisanHub"
PROVIDER_NAME = "ArtisanHub"
ADMIN_GROUP = "hub-admins"
USER_GROUP = "hub-users"
AUTHORIZATION_FLOW = "default-provider-authorization-implicit-consent"
INVALIDATION_FLOW = "default-provider-invalidation-flow"
SIGNING_KEY = "authentik Self-signed Certificate"
# The hub asks for openid, email, profile (which carries the groups) and offline_access.
SCOPES = ("openid", "email", "profile", "offline_access")
GRANT_TYPES = ["authorization_code", "refresh_token"]

# The flow the owner of a managed Authentik chooses akadmin's password with (decision 98, V1-AUTH-06).
# Authentik closes its initial setup page once it starts with a bootstrap token, so the installer asks it
# for a one-time link into this flow instead: a password prompt, then the password is written and the
# person signed in.
PASSWORD_FLOW = "artisanhub-set-password"
PASSWORD_POLICY = "default-password-change-password-policy"
OWN_PASSWORD_POLICY = f"{PASSWORD_FLOW}-policy"
LINK_MINUTES = 30


def issuer(base_url: str, slug: str = SLUG) -> str:
    return f"{base_url.rstrip('/')}/application/o/{slug}/"


def callback(hub_hostname: str) -> str:
    return f"https://{hub_hostname}/auth/callback"


def _default_client(base_url: str, verify: Any) -> httpx.Client:
    return httpx.Client(base_url=base_url, timeout=30, follow_redirects=False, verify=verify)


class Authentik:
    def __init__(
        self,
        base_url: str,
        token: str,
        verify: Any = True,
        client: Callable[[str, Any], httpx.Client] = _default_client,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._http = client(self.base_url, verify)
        self._token = token
        self.changes: list[str] = []

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "Authentik":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            response = self._http.request(method, f"/api/v3{path}", headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise InstallerError("AUTH_UNREACHABLE", f"{self.base_url}: {type(exc).__name__}") from None
        if response.status_code in (401, 403):
            raise InstallerError("AUTH_TOKEN_REFUSED", f"{method} {path}: {response.status_code}")
        if response.status_code >= 400:
            raise InstallerError(
                "AUTH_API_REFUSED", f"{method} {path}: {response.status_code} {response.text[:300]}"
            )
        return response.json() if response.content else None

    def _one(self, path: str, **params: str) -> dict[str, Any] | None:
        results = (self._call("GET", path, params=params) or {}).get("results", [])
        return results[0] if results else None

    def ready(self) -> None:
        """Raises until the API answers to this token and Authentik's own defaults are in place. A new
        Authentik answers its API before its worker has applied the default blueprints that make its flows
        and scope mappings, so the API alone is not enough."""
        self._call("GET", "/core/users/me/")
        self._flow(AUTHORIZATION_FLOW)
        self._flow(INVALIDATION_FLOW)
        self._scope_mappings()
        self._default_brand()

    def _default_brand(self) -> dict[str, Any]:
        found = self._one("/core/brands/", default="true")
        if found is None:
            raise InstallerError("AUTH_MISSING_DEFAULTS", "the default brand")
        return found

    # Lookups of what Authentik ships with

    def _flow(self, slug: str) -> str:
        found = self._one("/flows/instances/", slug=slug)
        if found is None:
            raise InstallerError("AUTH_MISSING_DEFAULTS", f"flow {slug}")
        return str(found["pk"])

    def _scope_mappings(self) -> list[str]:
        wanted = {f"goauthentik.io/providers/oauth2/scope-{s}" for s in SCOPES}
        found = self._call("GET", "/propertymappings/provider/scope/", params={"page_size": 200}) or {}
        pks = sorted(str(m["pk"]) for m in found.get("results", []) if m.get("managed") in wanted)
        if len(pks) != len(wanted):
            raise InstallerError("AUTH_MISSING_DEFAULTS", "the default OpenID scope mappings")
        return pks

    def _signing_key(self) -> str | None:
        found = self._one("/crypto/certificatekeypairs/", name=SIGNING_KEY, has_key="true")
        return str(found["pk"]) if found else None

    # What the hub needs

    def group(self, name: str) -> str:
        found = self._one("/core/groups/", name=name)
        if found:
            return str(found["pk"])
        self.changes.append(f"group {name}")
        return str(self._call("POST", "/core/groups/", json={"name": name})["pk"])

    def _ensure(
        self, path: str, found: dict[str, Any] | None, body: dict[str, Any], what: str
    ) -> dict[str, Any]:
        if found is None:
            self.changes.append(f"create {what}")
            return self._call("POST", path, json=body)
        differs = {k: v for k, v in body.items() if _normal(found.get(k)) != _normal(v)}
        if differs:
            self.changes.append(f"update {what}: {', '.join(sorted(differs))}")
            return self._call("PATCH", f"{path}{found['pk']}/", json=differs)
        return found

    def configure(self, hub_hostname: str, client_id: str, client_secret: str) -> list[str]:
        """Groups, provider and application for the hub. Returns what changed; empty when nothing did."""
        self.changes = []
        self.group(ADMIN_GROUP)
        self.group(USER_GROUP)
        provider_body: dict[str, Any] = {
            "name": PROVIDER_NAME,
            "authorization_flow": self._flow(AUTHORIZATION_FLOW),
            "invalidation_flow": self._flow(INVALIDATION_FLOW),
            "client_type": "confidential",
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_types": GRANT_TYPES,
            "redirect_uris": [{"matching_mode": "strict", "url": callback(hub_hostname)}],
            "property_mappings": self._scope_mappings(),
            "include_claims_in_id_token": True,
        }
        key = self._signing_key()
        if key:
            provider_body["signing_key"] = key
        provider = self._ensure(
            "/providers/oauth2/",
            self._one("/providers/oauth2/", name=PROVIDER_NAME),
            provider_body,
            "provider",
        )
        self._ensure(
            "/core/applications/",
            self._application(),
            {"name": APP_NAME, "slug": SLUG, "provider": provider["pk"]},
            "application",
        )
        return list(self.changes)

    def configure_forward_auth(
        self,
        name: str,
        slug: str,
        external_host: str,
        groups: tuple[str, ...],
        public_url: str,
        launch_url: str | None = None,
    ) -> list[str]:
        """Forward-auth for an application behind a router that asks Authentik's embedded outpost, such as
        OpenPrintHQ (decision 121): its groups, a proxy provider in forward-auth mode for its address, an
        application, and that provider on the embedded outpost. ``public_url`` is Authentik's own public
        address, where the outpost sends people to sign in. ``launch_url`` is where Authentik's library
        opens the application, when that is not ``external_host`` itself (ArtisanHub Farm, at a path of the
        hub's name). Returns what changed."""
        self.changes = []
        for group in groups:
            self.group(group)
        provider = self._ensure(
            "/providers/proxy/",
            self._one("/providers/proxy/", name=name),
            {
                "name": name,
                "authorization_flow": self._flow(AUTHORIZATION_FLOW),
                "invalidation_flow": self._flow(INVALIDATION_FLOW),
                "mode": "forward_single",
                "external_host": external_host.rstrip("/"),
            },
            f"{name} provider",
        )
        found = self._one("/core/applications/", slug=slug)
        self._ensure(
            "/core/applications/",
            {**found, "pk": slug} if found else None,
            {"name": name, "slug": slug, "provider": provider["pk"]}
            | ({"meta_launch_url": launch_url} if launch_url else {}),
            f"{name} application",
        )
        outpost = self._one("/outposts/instances/", managed="goauthentik.io/outposts/embedded")
        if outpost is None:
            raise InstallerError("AUTH_MISSING_DEFAULTS", "the embedded outpost")
        providers = sorted({int(p) for p in outpost.get("providers", [])} | {int(provider["pk"])})
        config = dict(outpost.get("config") or {})
        changed: dict[str, Any] = {}
        if providers != sorted(int(p) for p in outpost.get("providers", [])):
            changed["providers"] = providers
        if config.get("authentik_host") != public_url.rstrip("/") + "/":
            config["authentik_host"] = public_url.rstrip("/") + "/"
            changed["config"] = config
        if changed:
            self.changes.append(f"embedded outpost: {', '.join(sorted(changed))}")
            self._call("PATCH", f"/outposts/instances/{outpost['pk']}/", json=changed)
        return list(self.changes)

    def _application(self) -> dict[str, Any] | None:
        found = self._one("/core/applications/", slug=SLUG)
        if found is not None:
            # Applications are addressed by slug, not by number.
            found = {**found, "pk": SLUG}
        return found

    # The owner's password (V1-AUTH-06): only ever for the Authentik the installer runs

    def _password_policy(self) -> str:
        found = self._one("/policies/password/", name=PASSWORD_POLICY)
        if found is not None:
            return str(found["pk"])
        # Authentik's own default is missing: make one that asks the same.
        own = self._ensure(
            "/policies/password/",
            self._one("/policies/password/", name=OWN_PASSWORD_POLICY),
            {
                "name": OWN_PASSWORD_POLICY,
                "password_field": "password",
                "length_min": 8,
                "check_static_rules": True,
                "check_zxcvbn": True,
                "zxcvbn_score_threshold": 2,
                "error_message": "Password needs to be 8 characters or longer.",
            },
            "password policy",
        )
        return str(own["pk"])

    def _named(self, path: str, name: str, body: dict[str, Any], what: str) -> str:
        return str(self._ensure(path, self._one(path, name=name), {"name": name, **body}, what)["pk"])

    def ensure_password_flow(self) -> list[str]:
        """The recovery flow the owner sets akadmin's password with, and the default brand pointing at it.
        Returns what changed; empty when nothing did."""
        self.changes = []
        policy = self._password_policy()
        prompts = [
            self._named(
                "/stages/prompt/prompts/",
                f"{PASSWORD_FLOW}-field-{key.replace('_', '-')}",
                {
                    "field_key": key,
                    "label": label,
                    "type": "password",
                    "required": True,
                    "placeholder": label,
                    "placeholder_expression": False,
                    "order": order,
                },
                f"prompt {key}",
            )
            for order, (key, label) in enumerate(
                (("password", "Password"), ("password_repeat", "Password (repeat)"))
            )
        ]
        stages = [
            self._named(
                "/stages/prompt/stages/",
                f"{PASSWORD_FLOW}-prompt",
                {"fields": prompts, "validation_policies": [policy]},
                "prompt stage",
            ),
            self._named(
                "/stages/user_write/",
                f"{PASSWORD_FLOW}-write",
                {"user_creation_mode": "never_create"},
                "user write stage",
            ),
            self._named("/stages/user_login/", f"{PASSWORD_FLOW}-login", {}, "user login stage"),
        ]
        found = self._one("/flows/instances/", slug=PASSWORD_FLOW)
        flow = self._ensure(
            "/flows/instances/",
            # Flows are addressed by slug, not by number.
            {**found, "pk": PASSWORD_FLOW} if found else None,
            {
                "name": "Choose your password",
                "slug": PASSWORD_FLOW,
                "title": "Choose your password",
                "designation": "recovery",
                "authentication": "none",
            },
            "password flow",
        )
        flow_pk = str(found["pk"] if found else flow["pk"])
        for order, stage in enumerate(stages):
            self._ensure(
                "/flows/bindings/",
                self._one("/flows/bindings/", target=flow_pk, order=str(order)),
                {"target": flow_pk, "stage": stage, "order": order},
                f"password flow binding {order}",
            )
        brand = self._default_brand()
        self._ensure(
            "/core/brands/", {**brand, "pk": brand["brand_uuid"]}, {"flow_recovery": flow_pk}, "brand"
        )
        return list(self.changes)

    def password_link(self, username: str, public_url: str, minutes: int = LINK_MINUTES) -> str:
        """A one-time link into the password flow for this person, on Authentik's public address. Authentik
        builds the link from the address the request came to, which for the installer is an internal one."""
        user = self._one("/core/users/", username=username)
        if user is None:
            raise InstallerError("AUTH_API_REFUSED", f"no user {username}")
        answer = self._call(
            "POST", f"/core/users/{user['pk']}/recovery/", json={"token_duration": f"minutes={minutes}"}
        )
        link = urlsplit(str((answer or {}).get("link", "")))
        public = urlsplit(public_url.rstrip("/"))
        # Authentik may serve under a path of the hub's name (decision 133); keep what follows that path.
        at = link.path.find(f"/if/flow/{PASSWORD_FLOW}/")
        if at < 0:
            raise InstallerError(
                "AUTH_API_REFUSED", "Authentik did not answer with a link into the password flow"
            )
        return urlunsplit((public.scheme, public.netloc, public.path + link.path[at:], link.query, ""))

    def add_to_group(self, username: str, group: str) -> None:
        user = self._one("/core/users/", username=username)
        if user is None:
            raise InstallerError("AUTH_API_REFUSED", f"no user {username}")
        group_pk = self.group(group)
        if group_pk not in [str(g) for g in user.get("groups", [])]:
            self.changes.append(f"{username} into {group}")
            self._call("POST", f"/core/groups/{group_pk}/add_user/", json={"pk": user["pk"]})


def _normal(value: Any) -> Any:
    """Compare what Authentik returns with what was sent: order of lists does not matter, and Authentik adds
    fields to each redirect address that the request did not carry."""
    if isinstance(value, list):
        items = [_normal(v) for v in value]
        if all(isinstance(i, dict) for i in items):
            return sorted(
                (tuple(sorted((k, v) for k, v in i.items() if k in ("url", "matching_mode")))) for i in items
            )
        return sorted(str(i) for i in items)
    return value


def discover(
    issuer_url: str, verify: Any = True, client: Callable[[], httpx.Client] | None = None
) -> dict[str, Any]:
    """Fetch the issuer's discovery document, as the hub will."""
    url = f"{issuer_url.rstrip('/')}/.well-known/openid-configuration"
    try:
        with client() if client else httpx.Client(timeout=15, verify=verify) as http:
            response = http.get(url)
    except httpx.HTTPError as exc:
        raise InstallerError("AUTH_UNREACHABLE", f"{url}: {type(exc).__name__}") from None
    if response.status_code == 404:
        raise InstallerError("AUTH_NOT_SET_UP", url)
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code != 200 or not isinstance(body, dict) or "authorization_endpoint" not in body:
        raise InstallerError("AUTH_NOT_SET_UP", f"{url} answered {response.status_code}")
    return body

"""Signing in to the hub with an Authentik the user already runs (V1-AUTH-01, V1-AUTH-03), and the check
that someone actually can (V1-AUTH-02).

With a token, the installer makes the provider, application and groups itself. Without one, it hands over
a blueprint that makes the same things. Either way the result is checked by fetching the issuer's discovery
document, as the hub will, and after installation by a person signing in.
"""

import secrets as random_secrets

from manager import authentik as ak
from manager import components as comp
from manager.errors import InstallerError
from manager.plan import Mode, Plan
from manager.steps.base import Act, Action, Field, StepContext, StepResult, Variant, step

AUTHENTIK_DOCS = "https://docs.goauthentik.io/docs/developer-docs/api/"


def client_secret(ctx: StepContext) -> str:
    """The hub's client secret: made once and kept, so running a step again never changes it."""
    if not ctx.secrets.has(comp.AUTH_CLIENT_SECRET):
        ctx.secrets.put(comp.AUTH_CLIENT_SECRET, random_secrets.token_urlsafe(48))
    return ctx.secrets.get(comp.AUTH_CLIENT_SECRET)


def _base(values: dict[str, str]) -> str:
    url = values["url"].strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise InstallerError("AUTH_UNREACHABLE", f"{url}: the address needs https://")
    return url


def _checked(base: str, ctx: StepContext) -> StepResult:
    issuer_url = ak.issuer(base)
    try:
        found = ak.discover(issuer_url, client=ctx.http)
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    if found.get("issuer", "").rstrip("/") != issuer_url.rstrip("/"):
        return StepResult.fail(
            "AUTH_NOT_SET_UP", f"the issuer is {found.get('issuer')}, expected {issuer_url}"
        )
    return StepResult.passed(detail=issuer_url, url=base, issuer=issuer_url)


@step(
    id="auth.connect",
    rerun_on=("hostname",),
    title="Connect your Authentik",
    explain=(
        "The hub signs people in through Authentik. Give the address of yours and an API token, and the "
        "installer sets up the hub's sign-in there: an OAuth2 provider, an application, and the groups "
        "hub-admins and hub-users. Create the token in Authentik's admin interface under Directory, Tokens "
        "and App passwords, for a user allowed to manage providers, applications and groups. The token is "
        "used for this step only and not kept. People in hub-admins can manage the hub; the first of them "
        "to sign in becomes its owner."
    ),
    act=Act(link=AUTHENTIK_DOCS, link_label="Authentik API tokens"),
    collect=(
        Field(name="url", label="Authentik address", kind="url", help="For example https://auth.example.org"),
        Field(name="token", label="API token", kind="secret", keep=False),
    ),
    verify_description=(
        "Creates or updates the provider, application and groups, changing nothing that is already right, "
        "then fetches the hub's issuer discovery document from Authentik."
    ),
    deferrable=False,
)
def connect(ctx: StepContext, values: dict[str, str]) -> StepResult:
    try:
        base = _base(values)
        factory = ctx.authentik or ak.Authentik
        with factory(base, values["token"]) as api:  # type: ignore[operator, union-attr]
            api.configure(ctx.hub_hostname or "", comp.OIDC_CLIENT_ID, client_secret(ctx))
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    return _checked(base, ctx)


@step(
    id="auth.blueprint",
    rerun_on=("hostname",),
    title="Set up sign-in in Authentik with a blueprint",
    explain=(
        "If you would rather not give the installer a token, download the blueprint below and import it in "
        "Authentik's admin interface: Customization, Blueprints, Import. It makes the hub's provider, "
        "application and groups. It holds the hub's client secret, so keep the file private. Then give the "
        "address of your Authentik."
    ),
    act=Act(
        link="https://docs.goauthentik.io/docs/customize/blueprints/",
        link_label="Authentik blueprints",
        download="auth-blueprint",
        download_label="Blueprint for Authentik",
    ),
    collect=(
        Field(name="url", label="Authentik address", kind="url", help="For example https://auth.example.org"),
    ),
    verify_description="Fetches the hub's issuer discovery document from Authentik.",
    deferrable=False,
)
def blueprint(ctx: StepContext, values: dict[str, str]) -> StepResult:
    try:
        base = _base(values)
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    return _checked(base, ctx)


PASSWORD_ACTION = Action(
    id="auth-password-link",
    label="Choose the administrator's password",
    path="auth/password-link",
    note="Forgot the password later? Use the same button again.",
)


def _signin_variant(plan: Plan) -> Variant | None:
    """With the Authentik the installer runs, the owner first chooses akadmin's password on Authentik's own
    page, from a one-time link the installer asks Authentik for (V1-AUTH-06). Its initial setup page stays
    closed, because Authentik started with a bootstrap token."""
    if comp.auth_mode(plan) is not Mode.MANAGED:
        return None
    auth = f"https://{plan.hostnames['auth']}/"
    return Variant(
        explain=(
            "First choose the administrator's password. The button below opens Authentik's own page for it, "
            f"so the installer never sees the password. The link works once, for {ak.LINK_MINUTES} minutes. "
            "Then open the hub and sign in as akadmin with that password. You become the hub's owner."
        ),
        act=Act(link=auth, link_label=f"Authentik at {plan.hostnames['auth']}"),
        action=PASSWORD_ACTION,
    )


@step(
    id="auth.signin",
    rerun_on=("hostname",),
    title="Sign in to the hub",
    explain=(
        "Open the hub and sign in with an Authentik account in the hub-admins group. The first such person "
        "to sign in becomes the hub's owner."
    ),
    variant=_signin_variant,
    rerun_note=(
        "The hub has a new name. Open it at its new name and sign in once more, with the same account and "
        "password as before, then verify. You do not need a new password."
    ),
    verify_description="Asks the hub whether its workspace has an owner who signed in through Authentik.",
    after_apply=True,
)
def signin(ctx: StepContext, values: dict[str, str]) -> StepResult:
    if ctx.plan is None or ctx.hub is None or not ctx.secrets.has(comp.HUB_API_KEY):
        return StepResult.fail("STEP_NOT_YET", "the hub has to be installed and set up first")
    try:
        members = ctx.hub.team_members(ctx.secrets.get(comp.HUB_API_KEY))  # type: ignore[union-attr]
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    owners = [m for m in members if m.get("role") == "owner"]
    if not owners:
        return StepResult.fail("AUTH_NOT_SIGNED_IN", "no one has signed in as the hub's owner yet")
    who = owners[0].get("name") or owners[0].get("username") or owners[0].get("email") or "someone"
    return StepResult.passed(detail=f"{who} signed in as the hub's owner")

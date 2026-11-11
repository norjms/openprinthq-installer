"""Signing in to the hub (V1-AUTH-02, V1-AUTH-06, round 29).

People sign in through the Authelia the installer runs, with LLDAP behind it holding their logins. The owner's
login is made by the installer without a password; the owner chooses it on the hub's own one-time page, from a
link the hub gives the installer, so the installer never sees it. The step passes once the hub has an owner
who signed in.
"""

from manager import authelia
from manager import components as comp
from manager.errors import InstallerError
from manager.plan import Plan
from manager.steps.base import Act, Action, StepContext, StepResult, Variant, step

LINK_MINUTES = 30

PASSWORD_ACTION = Action(
    id="auth-password-link",
    label="Choose the owner's password",
    path="auth/password-link",
    note="Forgot the password later? Use the same button again.",
)


def _signin_variant(plan: Plan) -> Variant | None:
    hub = f"https://{plan.hostnames['hub']}/"
    return Variant(
        explain=(
            f"First choose the password of the owner's login, {authelia.OWNER}. The button below opens the "
            "hub's own page for it, so the installer never sees the password. The link works once, for "
            f"{LINK_MINUTES} minutes. Then open the hub and sign in as {authelia.OWNER} with that password. "
            "You become the hub's owner."
        ),
        act=Act(link=hub, link_label=f"The hub at {hub}"),
        action=PASSWORD_ACTION,
    )


@step(
    id="auth.signin",
    rerun_on=("hostname",),
    title="Sign in to the hub",
    explain=(
        f"Open the hub and sign in as {authelia.OWNER}, the owner's login. The first person in the "
        "hub-admins "
        "group to sign in becomes the hub's owner."
    ),
    variant=_signin_variant,
    rerun_note=(
        "The hub has a new name. Open it at its new name and sign in once more, with the same login and "
        "password as before, then verify. You do not need a new password."
    ),
    verify_description="Asks the hub whether its workspace has an owner who signed in.",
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

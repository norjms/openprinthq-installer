"""Signing in to the hub (V1-AUTH-02, V1-AUTH-06, round 29, V2-OWNER-01).

People sign in through the Authelia the installer runs, with LLDAP behind it holding their logins. The
person's own login is made by the installer with the username and password they chose before the install; the
first member of hub-admins to sign in becomes the hub's owner, so the step passes once they have signed in. A
forgotten password is chosen again on the hub's own one-time page, from a link the hub gives the installer.
"""

from manager import components as comp
from manager.errors import InstallerError
from manager.plan import Plan
from manager.steps.base import Act, Action, StepContext, StepResult, Variant, step

LINK_MINUTES = 30

PASSWORD_ACTION = Action(
    id="auth-password-link",
    label="Forgot your password? Choose a new one",
    path="auth/password-link",
    note=f"Opens the hub's own page for a new password. The link works once, for {LINK_MINUTES} minutes.",
)


def _signin_variant(plan: Plan) -> Variant | None:
    hub = f"https://{plan.hostnames['hub']}/"
    who = comp.owner(plan)
    return Variant(
        explain=(
            f"Open the hub and sign in as {who} with the password you chose before the install. You become "
            f"the "
            "hub's owner, and the same login opens the print farm, the model library and the store's admin."
        ),
        act=Act(link=hub, link_label=f"The hub at {hub}"),
        action=PASSWORD_ACTION,
    )


@step(
    id="auth.signin",
    rerun_on=("hostname",),
    title="Sign in to the hub",
    explain=(
        "Open the hub and sign in with your login, the username and password you chose before the install. "
        "The first person in the hub-admins group to sign in becomes the hub's owner."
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

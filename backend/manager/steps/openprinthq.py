"""Adding the printers to the OpenPrintHQ the installer runs (decision 121, V1-OPHQ-05).

A printer is added in OpenPrintHQ itself, which asks for what only the person at the printer knows, such as
a Bambu Lab printer's access code. So this is a guide-and-verify step (invariant 10): it links to the page,
names the printer preflight recognised, and passes when OpenPrintHQ reports a printer, asked with the hub's
own key, the way the hub will see it.
"""

from manager import components as comp
from manager import ophq
from manager.errors import InstallerError
from manager.plan import Mode, Plan
from manager.steps.base import Act, StepContext, StepResult, Variant, step

EXPLAIN = (
    "OpenPrintHQ is installed and is this installation's print farm. Add your printers to it: open "
    "OpenPrintHQ, sign in as akadmin, and add each printer by its address. A Bambu Lab printer also "
    "needs LAN mode on and its access code, both on the printer's screen; a Klipper printer needs only "
    "its address. Then verify."
)


def _variant(plan: Plan) -> Variant | None:
    if comp.ophq_mode(plan) is not Mode.MANAGED:
        return None
    host = plan.hostnames["openprinthq"]
    found = plan.components["openprinthq"].options.get("printer")
    explain = EXPLAIN + (f" Preflight found {found}." if found else "")
    return Variant(
        explain=explain,
        act=Act(
            link=f"https://{host}/app/printers/add", link_label=f"Add a printer in OpenPrintHQ at {host}"
        ),
    )


@step(
    id="openprinthq.printers",
    title="Add your printers to OpenPrintHQ",
    explain=EXPLAIN,
    variant=_variant,
    verify_description="Asks OpenPrintHQ, with the hub's key, how many printers it has.",
    after_apply=True,
)
def printers(ctx: StepContext, values: dict[str, str]) -> StepResult:
    if ctx.plan is None or not ctx.secrets.has(comp.OPHQ_API_KEY):
        return StepResult.fail("STEP_NOT_YET", "OpenPrintHQ has to be installed first")
    try:
        found = ophq.printers(comp.ophq_internal_url(), ctx.secrets.get(comp.OPHQ_API_KEY), http=ctx.http)
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    if not found:
        return StepResult.fail("OPHQ_NO_PRINTERS")
    names = ", ".join(str(p.get("name") or p.get("id")) for p in found[:5])
    more = f" and {len(found) - 5} more" if len(found) > 5 else ""
    return StepResult.passed(detail=f"{len(found)} printer(s) in OpenPrintHQ: {names}{more}")

"""ArtisanHub Link: printers on another network (B33).

When the printers are not on this machine's network (the hub in the cloud, printers at home or in a second
shop), one machine at each printer site runs ArtisanHub Link. This step makes the one-time code the site pairs
with, shows the command for Docker and the download for Windows, and passes once a site is connected and
reports a printer, naming each printer it found and where it is. They are added from the Printers page. The
198.18 addresses the Link server gives them stay behind the scenes (B43). It is optional: printers on this
machine's network need none of it.
"""

from manager import components as comp
from manager import link
from manager.errors import InstallerError
from manager.plan import Mode, Plan
from manager.steps.base import Act, Action, StepContext, StepResult, Variant, step

EXPLAIN = (
    "Printers on another network from this hub, such as at home while the hub runs in the cloud, connect "
    "through ArtisanHub Link. Run it on one always-on machine at the printer site: with Docker, make a "
    "pairing code here and run the command it shows; on Windows, download the installer and give it the "
    "hub's address and the code. It connects out over HTTPS, so nothing changes on that network's router. "
    "This step passes when the site is connected and has found a printer; add them to ArtisanHub Farm from "
    "Printers. Skip it if your printers are on this machine's network."
)

ACTION = Action(
    id="link-code",
    label="Make a pairing code",
    path="link/pairing-code",
    note="The code works once, for 30 minutes. Making another does not stop a site already paired.",
)


def _variant(plan: Plan) -> Variant | None:
    if comp.link_mode(plan) is not Mode.MANAGED:
        return None
    return Variant(
        act=Act(link=comp.LINK_RELEASES_URL, link_label="Download ArtisanHub Link for Windows"),
        action=ACTION,
    )


@step(
    id="link.site",
    title="Connect printers on another network",
    explain=EXPLAIN,
    variant=_variant,
    verify_description="Asks ArtisanHub Link which printer sites are connected and what printers they found.",
    after_apply=True,
    optional=True,
)
def site(ctx: StepContext, values: dict[str, str]) -> StepResult:
    if (
        ctx.plan is None
        or comp.link_mode(ctx.plan) is not Mode.MANAGED
        or not ctx.secrets.has(comp.LINK_ADMIN_TOKEN)
    ):
        return StepResult.fail("STEP_NOT_YET", "ArtisanHub Link has to be installed first")
    try:
        found = link.status(ctx.http, ctx.secrets)
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    connected, printers = link.describe(found)
    if not connected:
        return StepResult.fail("LINK_NO_SITE")
    names = ", ".join(str(s.get("name")) for s in connected)
    if not printers:
        return StepResult.fail("LINK_NO_PRINTERS", f"connected: {names}")
    return StepResult.passed(detail=f"Connected: {names}. " + "; ".join(printers))

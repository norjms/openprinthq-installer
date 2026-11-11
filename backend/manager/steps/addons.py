"""The hub's companions, handed off from the summary (V2-ADD-01, V2-ADD-02, decision 19).

The OrcaSlicer add-on and the phone app each get a key the installer makes in the hub, with the scopes they
need, shown once with the hub's address. The browser add-on's key belongs to the person who clips, so it is
made on the hub's own Add-on page while signed in; the installer links there. Each step passes once the hub
reports the key's first use. Making a key again replaces the last one the installer made, which is revoked.
"""

from dataclasses import dataclass
from datetime import datetime

from manager import components as comp
from manager.errors import InstallerError
from manager.plan import Plan
from manager.steps.base import Act, Action, StepContext, StepResult, Variant, step


@dataclass(frozen=True)
class Companion:
    id: str
    key_name: str
    scopes: tuple[str, ...]
    # The phone app's key binds to the first install of the app that uses it.
    bind_instance: bool = False


COMPANIONS = {
    "orca": Companion(id="orca", key_name="OrcaSlicer add-on", scopes=("read", "write")),
    "phone": Companion(id="phone", key_name="Phone app", scopes=("read", "write"), bind_instance=True),
}
STEP_IDS = ("addon.orca", "addon.browser", "addon.phone")
CLIP_SCOPES = ["clip"]


def _when(text: str | None) -> str:
    if not text:
        return ""
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return text


def _keys(ctx: StepContext) -> list[dict] | StepResult:
    if ctx.plan is None or ctx.hub is None or not ctx.secrets.has(comp.HUB_API_KEY):
        return StepResult.fail("STEP_NOT_YET", "the hub has to be installed and set up first")
    try:
        return ctx.hub.keys(ctx.secrets.get(comp.HUB_API_KEY))  # type: ignore[union-attr]
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)


def _made_key_used(ctx: StepContext, who: str) -> StepResult:
    keys = _keys(ctx)
    if isinstance(keys, StepResult):
        return keys
    key_id = ctx.previous.get("key_id")
    found = next((k for k in keys if str(k.get("id")) == key_id and not k.get("revoked")), None)
    if found is None:
        return StepResult.fail("ADDON_KEY_NOT_MADE", f"make the key for {who} first")
    if not found.get("last_used_at"):
        return StepResult.fail("ADDON_NOT_USED_YET", f"{who} has not used its key yet", **ctx.previous)
    return StepResult.passed(
        detail=f"{who} first used its key {_when(found['last_used_at'])}".strip(), **ctx.previous
    )


def _key_action(companion: str) -> Action:
    return Action(
        id=f"addon-{companion}-key",
        label="Make the key",
        path=f"addons/{companion}/key",
        note="The key is shown once. Making another replaces this one, which then stops working.",
    )


def _hub(plan: Plan) -> str:
    return f"https://{plan.hostnames['hub']}"


@step(
    id="addon.orca",
    title="Connect the OrcaSlicer add-on",
    explain=(
        "The Legacy farm Print Queue add-on for OrcaSlicer shows the hub's plate checks and farm next to "
        "your slicer. Make its key here, then in the add-on's Artisan Hub settings enter the hub's address "
        "and the key. This step passes on its own once the add-on has used the key."
    ),
    variant=lambda plan: Variant(
        explain=(
            "The Legacy farm Print Queue add-on for OrcaSlicer shows the hub's plate checks and farm next to "
            f"your slicer. Make its key here, then in the add-on's Artisan Hub settings enter {_hub(plan)} "
            "and the key. This step passes on its own once the add-on has used the key."
        ),
        action=_key_action("orca"),
    ),
    verify_description="Asks the hub whether the add-on's key has been used.",
    after_apply=True,
    optional=True,
)
def orca(ctx: StepContext, values: dict[str, str]) -> StepResult:
    return _made_key_used(ctx, "the OrcaSlicer add-on")


@step(
    id="addon.phone",
    title="Connect the phone app",
    explain=(
        "The ArtisanHub phone app runs the farm, the queue and orders from your phone. Make its key here, "
        "then in the app enter the hub's address and the key. The key binds to the first phone that uses it. "
        "This step passes on its own once the app has signed in."
    ),
    variant=lambda plan: Variant(
        explain=(
            "The ArtisanHub phone app runs the farm, the queue and orders from your phone. Make its key "
            f"here, then in the app enter {_hub(plan)} and the key. The key binds to the first phone that "
            "uses it. This step passes on its own once the app has signed in."
        ),
        action=_key_action("phone"),
    ),
    verify_description="Asks the hub whether the app's key has been used.",
    after_apply=True,
    optional=True,
)
def phone(ctx: StepContext, values: dict[str, str]) -> StepResult:
    return _made_key_used(ctx, "the phone app")


@step(
    id="addon.browser",
    title="Connect the browser add-on",
    explain=(
        "The browser add-on adds models to the hub from the page you are on. Its key is yours, so it is made "
        "in the hub while you are signed in: open the hub's Add-on page and follow it. This step passes on "
        "its own once the add-on has used a key."
    ),
    variant=lambda plan: Variant(
        explain=(
            "The browser add-on adds models to the hub from the page you are on. Its key is yours, so it "
            f"is made in the hub while you are signed in: open {_hub(plan)}/add-on and follow it. This step "
            "passes on its own once the add-on has used a key."
        ),
        act=Act(link=f"{_hub(plan)}/add-on", link_label="The hub's Add-on page"),
    ),
    verify_description="Asks the hub whether a browser add-on key has been used.",
    after_apply=True,
    optional=True,
)
def browser(ctx: StepContext, values: dict[str, str]) -> StepResult:
    keys = _keys(ctx)
    if isinstance(keys, StepResult):
        return keys
    clips = [k for k in keys if list(k.get("scopes") or []) == CLIP_SCOPES and not k.get("revoked")]
    if not clips:
        return StepResult.fail("ADDON_KEY_NOT_MADE", "make the add-on's key on the hub's Add-on page")
    used = sorted((k["last_used_at"] for k in clips if k.get("last_used_at")), reverse=False)
    if not used:
        return StepResult.fail("ADDON_NOT_USED_YET", "the browser add-on has not used its key yet")
    return StepResult.passed(detail=f"the browser add-on first used a key {_when(used[0])}".strip())

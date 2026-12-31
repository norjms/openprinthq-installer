"""Checks of the hub's front door, made once the hub is running (V1-PROXY-02, V1-PROXY-07).

Both use the hub's reachability checks: the hub issues a one-time token, the request goes through the
address being checked, and the hub says whether it arrived. A token only this hub issued proves the request
reached this hub, not just something at that address.
"""

from datetime import UTC, datetime

import httpx

from manager import components as comp
from manager import reach
from manager.proxyconf import KINDS
from manager.steps.base import Act, StepContext, StepResult, step


def _hub_ready(ctx: StepContext) -> StepResult | None:
    if ctx.plan is None or ctx.hub is None or not ctx.secrets.has(comp.HUB_API_KEY):
        return StepResult.fail("STEP_NOT_YET", "the hub has to be installed and set up first")
    return None


@step(
    id="proxy.adopt",
    rerun_on=("hostname",),
    title="Point your reverse proxy at the hub",
    explain=(
        "You chose to keep the reverse proxy you already run. Add the hub to it with the configuration "
        "below for your proxy, or follow the steps for Nginx Proxy Manager or NPMplus, then check it here. "
        "The hub is listening on this machine's port shown in the configuration."
    ),
    act=Act(
        link="https://caddyserver.com/docs/quick-starts/reverse-proxy", link_label="Reverse proxy basics"
    ),
    downloads=tuple((label, f"proxy-config/{kind}") for kind, (label, _) in KINDS.items()),
    verify_description=(
        "Asks the hub for a one-time token, requests it at the hub's public address through your proxy, "
        "and checks that this hub received it and that it came through a proxy."
    ),
    after_apply=True,
)
def adopt(ctx: StepContext, values: dict[str, str]) -> StepResult:
    waiting = _hub_ready(ctx)
    if waiting:
        return waiting
    key = ctx.secrets.get(comp.HUB_API_KEY)
    check = ctx.hub.reach_new(key)  # type: ignore[union-attr]
    url = f"https://{ctx.plan.hostnames['hub']}{check['path']}"  # type: ignore[union-attr]
    response, warning, problem = _through_proxy(ctx, url)
    if response is None:
        return StepResult.fail("PROXY_NOT_REACHED", problem)
    # The Authelia the installer runs is served by the same proxy, at its path of the hub's name.
    auth_url = f"{comp.auth_public_url(ctx.plan)}/api/health"  # type: ignore[arg-type]
    auth_response, auth_warning, auth_problem = _through_proxy(ctx, auth_url)
    if auth_response is None or auth_response.status_code >= 400:
        return StepResult.fail(
            "PROXY_NOT_REACHED", auth_problem or f"Authelia answered {auth_response.status_code}"
        )
    warning = warning or auth_warning
    status = ctx.hub.reach_status(key, check["token"])  # type: ignore[union-attr]
    if response.status_code != 200 or not status["seen"]:
        return StepResult.fail(
            "PROXY_WRONG_TARGET", f"the address answered {response.status_code}, and this hub did not see it"
        )
    if status.get("via_proxy") is False:
        return StepResult.fail("PROXY_NOT_FORWARDING", "the request reached the hub without passing a proxy")
    # A setup made before /manage was in it still passes, and says what it lacks (V2-MANAGE-04).
    settings, _, _ = _through_proxy(ctx, f"{comp.manage_url(ctx.plan)}health")  # type: ignore[arg-type]
    if settings is None or "artisanhub-manager" not in settings.text:
        warning = "PROXY_MANAGE_MISSING"
    return StepResult.passed(detail=f"https://{ctx.plan.hostnames['hub']} reaches this hub", warning=warning)  # type: ignore[union-attr]


def _through_proxy(ctx: StepContext, url: str) -> tuple[httpx.Response | None, str | None, str]:
    """GET through the user's proxy: trusted certificate first, then untrusted with a warning."""
    site = url.split("/", 3)[2]
    try:
        with ctx.https(True) as client:
            return client.get(url), None, ""
    except httpx.ConnectError as exc:
        if "CERTIFICATE_VERIFY_FAILED" not in str(exc):
            return None, None, f"{site}: {type(exc).__name__}"
    except httpx.HTTPError as exc:
        return None, None, f"{site}: {type(exc).__name__}"
    try:
        with ctx.https(False) as client:
            return client.get(url), "PROXY_TLS_UNTRUSTED", ""
    except httpx.HTTPError as exc:
        return None, None, f"{site}: {type(exc).__name__}"


def _live(previous: dict[str, str], now: datetime) -> bool:
    try:
        expires = datetime.fromisoformat(previous["expires_at"].replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return False
    return expires.astimezone(UTC) > now


@step(
    id="reach.outside",
    rerun_on=("hostname",),
    title="Check the hub from outside your network",
    explain=(
        "The hub is meant to be used away from home, so check that it can be reached from the internet. "
        "From a device that is not on your network (a phone with Wi-Fi off works), run the command shown, "
        "or open its address in a browser, then check here. The command carries a one-time code that "
        "expires after 30 minutes."
    ),
    verify_description=(
        "Asks the hub whether the one-time code arrived. Until it has, checking again shows the command."
    ),
    after_apply=True,
)
def outside(ctx: StepContext, values: dict[str, str]) -> StepResult:
    waiting = _hub_ready(ctx)
    if waiting:
        return waiting
    key = ctx.secrets.get(comp.HUB_API_KEY)
    previous = ctx.previous
    if _live(previous, ctx.clock()):
        status = ctx.hub.reach_status(key, previous["token"])  # type: ignore[union-attr]
        if status["seen"]:
            return StepResult.passed(detail="the hub received the check from outside", **previous)
        if not status.get("expired"):
            detail = "run the command from outside your network"
            if ctx.reach_checker is not None and previous.get("url"):
                report = ctx.reach_checker(previous["url"])
                if report.get("answered") and ctx.hub.reach_status(key, previous["token"])["seen"]:  # type: ignore[union-attr]
                    warning = None if report.get("tls_valid") else "PROXY_TLS_UNTRUSTED"
                    return StepResult.passed(detail=reach.describe(report), warning=warning, **previous)
                detail = f"{reach.describe(report)}; or run the command from outside your network"
            return StepResult.fail("REACH_NOT_SEEN", detail, **previous)
    check = ctx.hub.reach_new(key)  # type: ignore[union-attr]
    url = f"https://{ctx.plan.hostnames['hub']}{check['path']}"  # type: ignore[union-attr]
    detail = "run the command from outside your network"
    if ctx.reach_checker is not None:
        report = ctx.reach_checker(url)
        status = ctx.hub.reach_status(key, check["token"])  # type: ignore[union-attr]
        if report.get("answered") and status["seen"]:
            warning = None if report.get("tls_valid") else "PROXY_TLS_UNTRUSTED"
            return StepResult.passed(detail=reach.describe(report), warning=warning)
        detail = f"{reach.describe(report)}; or run the command from outside your network"
    return StepResult.fail(
        "REACH_NOT_SEEN",
        detail,
        token=check["token"],
        expires_at=check["expires_at"],
        command=f"curl -fsS {url}",
        url=url,
    )

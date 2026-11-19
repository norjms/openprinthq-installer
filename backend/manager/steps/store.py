"""The store's steps (V2-STORE-07, V2-STORE-08, V2-STORE-12).

``store.connect`` connects a WooCommerce the user already runs: its address and a REST key made in it,
verified
with a real call. ``store.owner`` follows the store the installer runs: the owner chooses the administrator's
account is the owner's OpenPrintHQ login, signed in through OpenPrintHQ (B36), and the step passes once the
hub's connection to the store tests.
``reach.store`` checks that customers reach that store from the internet, with a one-time code in its address.
"""

import secrets as random_secrets
from datetime import timedelta

from manager import components as comp
from manager import store
from manager.errors import InstallerError
from manager.plan import Mode, Plan
from manager.steps.base import Act, Field, StepContext, StepResult, Variant, step

KEYS_PAGE = "/wp-admin/admin.php?page=wc-settings&tab=advanced&section=keys&create-key=1"


@step(
    id="store.connect",
    title="Connect your WooCommerce store",
    explain=(
        "The hub publishes products to your store and takes its orders into the print queue. In your store's "
        "admin, open WooCommerce, Settings, Advanced, REST API, and add a key for the hub with Read/Write "
        "permission. Paste its consumer key and consumer secret here. The installer then adds the order "
        "webhook to the hub, and offers the hub's connector to put in your store's mu-plugins folder."
    ),
    act=Act(
        link="https://woocommerce.com/document/woocommerce-rest-api/",
        link_label="WooCommerce's guide to REST API keys",
        download="store-connector",
        download_label="The hub's connector for your store (artisanhub-connector.php)",
    ),
    collect=(
        Field(
            name="url",
            label="Store address",
            kind="url",
            help="The address your shop opens at, with https://, for example https://shop.example.com.",
        ),
        Field(name="key", label="Consumer key", kind="secret", help="Starts with ck_."),
        Field(name="secret", label="Consumer secret", kind="secret", help="Starts with cs_."),
    ),
    verify_description="Asks the store's WooCommerce REST API for its system status with the key.",
    deferrable=False,
)
def connect(ctx: StepContext, values: dict[str, str]) -> StepResult:
    url = values["url"].strip().rstrip("/")
    if not url.startswith("https://"):
        return StepResult.fail("STORE_UNREACHABLE", f"{url}: the store's address needs https://")
    try:
        version = store.Woo(url, values["key"].strip(), values["secret"].strip(), ctx.http).version()
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    return StepResult.passed(
        detail=f"WooCommerce {version} at {url}" if version else f"WooCommerce at {url}", url=url
    )


def _owner_variant(plan: Plan) -> Variant | None:
    if comp.store_mode(plan) is not Mode.MANAGED:
        return None
    url = store.public_url(plan)
    # B36: the administrator is the owner's OpenPrintHQ login and signs in through OpenPrintHQ, so the one
    # password is the hub's, changed there. No WordPress password to choose or reset.
    return Variant(
        explain=(
            f"Your store is at {url}. Open {url}/wp-admin and choose Sign in with OpenPrintHQ: you are "
            f"{store.admin_user(plan)}, with the same password as the hub. Choose a theme and payments "
            "there; "
            "the hub already publishes products to it."
        ),
        act=Act(link=f"{url}/wp-admin/", link_label=f"The store's admin at {url}/wp-admin"),
    )


@step(
    id="store.owner",
    title="Open your store",
    explain="Sign in to the store's admin with your OpenPrintHQ login.",
    variant=_owner_variant,
    verify_description="Asks the hub to test its connection to the store.",
    after_apply=True,
)
def owner(ctx: StepContext, values: dict[str, str]) -> StepResult:
    if ctx.plan is None or ctx.hub is None or not ctx.secrets.has(comp.HUB_API_KEY):
        return StepResult.fail("STEP_NOT_YET", "the hub has to be installed and set up first")
    try:
        ok, message = ctx.hub.test_connection(ctx.secrets.get(comp.HUB_API_KEY), "woo")  # type: ignore[union-attr]
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    if not ok:
        return StepResult.fail("HUB_CONNECTION_TEST_FAILED", f"woo: {message}")
    return StepResult.passed(detail=f"The hub reaches the store at {store.public_url(ctx.plan)}")


REACH_MINUTES = 30


def _reached(cli, ctx: StepContext, token: str) -> str | None:
    """How a request with ``token`` reached the store ("cloudflare" or "direct"), or None if none has."""
    seen = store.reach_seen(cli, ctx.secrets)
    return seen[1] if seen and seen[0] == token else None


def _passed(via: str, **outputs: str) -> StepResult:
    how = "through Cloudflare" if via == "cloudflare" else "directly"
    return StepResult.passed(
        detail=f"The store received the check from outside your network, {how}", **outputs
    )


@step(
    id="reach.store",
    title="Check the store from outside your network",
    explain=(
        "Customers reach the store from the internet, so check that they can. From a device that is not on "
        "your network (a phone with Wi-Fi off works), open the address shown, or run the command, then "
        "check here. The address carries a one-time code that expires after 30 minutes."
    ),
    verify_description=(
        "Asks the store whether the one-time code arrived. Until it has, checking again shows the address."
    ),
    after_apply=True,
)
def outside(ctx: StepContext, values: dict[str, str]) -> StepResult:
    from manager.steps.proxy import _live

    plan = ctx.plan
    if plan is None or ctx.driver is None or ctx.wp_cli is None or store.mode(plan) is not Mode.MANAGED:
        return StepResult.fail("STEP_NOT_YET", "the store has to be installed first")
    try:
        cli = ctx.wp_cli(plan, ctx.driver())
        previous = ctx.previous
        if _live(previous, ctx.clock()):
            via = _reached(cli, ctx, previous["token"])
            if via:
                return _passed(via, **previous)
            detail = "open the address from outside your network"
            if ctx.reach_checker is not None:
                report = ctx.reach_checker(previous["url"])
                via = _reached(cli, ctx, previous["token"])
                if via:
                    return _passed(via, **previous)
                detail = f"{_describe(report)}; or open the address from outside your network"
            return StepResult.fail(_not_seen(ctx, plan), detail, **previous)
        token = random_secrets.token_urlsafe(24)
        expires = ctx.clock() + timedelta(minutes=REACH_MINUTES)
        store.reach_new(cli, ctx.secrets, token, int(expires.timestamp()))
        url = f"{store.public_url(plan)}/?{store.REACH_PARAM}={token}"
        outputs = {
            "token": token,
            "expires_at": expires.isoformat(),
            "command": f"curl -fsS '{url}'",
            "url": url,
        }
        detail = "open the address from outside your network"
        if ctx.reach_checker is not None:
            report = ctx.reach_checker(url)
            via = _reached(cli, ctx, token)
            if via:
                return _passed(via, **outputs)
            detail = f"{_describe(report)}; or open the address from outside your network"
    except InstallerError as exc:
        return StepResult.fail(exc.code, exc.detail)
    return StepResult.fail(_not_seen(ctx, plan), detail, **outputs)


def _not_seen(ctx: StepContext, plan: Plan) -> str:
    """The store behind a Cloudflare Tunnel needs no forwarded ports, so its advice is the tunnel's."""
    name = plan.hostnames.get("store", "")
    return "REACH_STORE_TUNNEL_NOT_SEEN" if name and name in (ctx.tunnel_names or ()) else "REACH_NOT_SEEN"


def _describe(report: dict) -> str:
    from manager import reach

    return reach.describe(report).replace("the hub", "the store").replace("this hub's", "the store's")

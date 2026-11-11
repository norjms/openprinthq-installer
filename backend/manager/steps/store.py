"""The store's steps (V2-STORE-07, V2-STORE-08).

``store.connect`` connects a WooCommerce the user already runs: its address and a REST key made in it,
verified
with a real call. ``store.owner`` follows the store the installer runs: the owner chooses the administrator's
password from a one-time link, and the step passes once the hub's connection to the store tests.
"""

from manager import components as comp
from manager import store
from manager.errors import InstallerError
from manager.plan import Mode, Plan
from manager.steps.base import Act, Action, Field, StepContext, StepResult, Variant, step

KEYS_PAGE = "/wp-admin/admin.php?page=wc-settings&tab=advanced&section=keys&create-key=1"


@step(
    id="store.connect",
    title="Connect your WooCommerce store",
    explain=(
        "The hub publishes products to your store and takes its orders into the print queue. In your store's "
        "admin, open WooCommerce, Settings, Advanced, REST API, and add a key for ArtisanHub with Read/Write "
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


OWNER_ACTION = Action(
    id="store-password-link",
    label="Choose the store administrator's password",
    path="store/password-link",
    note="Forgot it later? Use the same button again.",
)


def _owner_variant(plan: Plan) -> Variant | None:
    if comp.store_mode(plan) is not Mode.MANAGED:
        return None
    url = store.public_url(plan)
    return Variant(
        explain=(
            f"Your store is at {url}. Choose the password of its administrator, {store.ADMIN_USER}: the "
            "button "
            "opens WordPress's own page for it, so the installer never sees the password. Then sign in at "
            f"{url}/wp-admin to choose a theme and payments. The hub already publishes products to it."
        ),
        act=Act(link=f"{url}/wp-admin/", link_label=f"The store's admin at {url}/wp-admin"),
        action=OWNER_ACTION,
    )


@step(
    id="store.owner",
    title="Open your store",
    explain="Choose the store administrator's password, then sign in to the store's admin.",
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

"""Example steps that prove the step type's shape (V0-STEP-04).

They are placeholders for the real v1 steps: one purely local check, one with a deep link and a
collected address checked with a real HTTP call, and one that collects a secret.
"""

import re
import uuid

import httpx

from manager.steps.base import Act, Field, StepContext, StepResult, step

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")


@step(
    id="local.data_dir_writable",
    title="Data folder is writable",
    explain=(
        "The installer keeps its plan, backups and logs in its data folder. "
        "This checks that it can write there before anything else happens."
    ),
    verify_description="Writes a small test file in the data folder and deletes it again.",
    deferrable=False,
)
def data_dir_writable(ctx: StepContext, values: dict[str, str]) -> StepResult:
    probe = ctx.data_dir / f".write-test-{uuid.uuid4().hex}"
    try:
        ctx.data_dir.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return StepResult.fail("CHECK_DATA_DIR_NOT_WRITABLE", f"{ctx.data_dir}: {exc}")
    return StepResult.passed()


@step(
    id="example.service_health",
    title="Existing service answers",
    explain=(
        "If you already run this service, the installer connects to it instead of installing another "
        "copy. Give the address you use to open it."
    ),
    act=Act(link="https://example.com/admin/status", link_label="Open the service's status page"),
    collect=(
        Field(
            name="url",
            label="Service address",
            kind="url",
            help="Include http:// or https:// and the port if it is not the default.",
        ),
    ),
    verify_description="Requests the address followed by /health and expects a 200 answer with status ok.",
    rerun_on=("hostname",),
)
def service_health(ctx: StepContext, values: dict[str, str]) -> StepResult:
    url = values["url"].strip().rstrip("/")
    try:
        with ctx.http() as client:
            response = client.get(f"{url}/health")
    except httpx.HTTPError as exc:
        return StepResult.fail("CHECK_HTTP_UNREACHABLE", f"{url}: {exc}")
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code != 200 or not isinstance(body, dict) or body.get("status") != "ok":
        return StepResult.fail("CHECK_HTTP_BAD_RESPONSE", f"{url}/health answered {response.status_code}")
    return StepResult.passed()


@step(
    id="example.api_token",
    title="Service API token",
    explain=(
        "The installer needs a token to talk to the service. Create one in the service's admin page "
        "and paste it here. It is stored encrypted and never written into the plan."
    ),
    act=Act(link="https://example.com/admin/tokens", link_label="Open the token page"),
    collect=(Field(name="token", label="API token", kind="secret"),),
    verify_description="Checks the token has the expected length and characters.",
)
def api_token(ctx: StepContext, values: dict[str, str]) -> StepResult:
    if not TOKEN_RE.match(values["token"].strip()):
        return StepResult.fail("CHECK_TOKEN_FORMAT")
    return StepResult.passed()

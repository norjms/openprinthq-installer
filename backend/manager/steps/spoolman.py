"""Connecting a Spoolman the user already runs (V1-SPOOL-02)."""

import httpx

from manager.steps.base import Act, Field, StepContext, StepResult, step

SPOOLMAN_DOCS = "https://github.com/Donkie/Spoolman/wiki/Installation"


@step(
    id="spoolman.connect",
    title="Connect your Spoolman",
    explain=(
        "The hub keeps its filament inventory in Spoolman. Give the address you open Spoolman at. The hub "
        "must be able to reach it too, so use an address that works from this machine, not localhost."
    ),
    act=Act(link=SPOOLMAN_DOCS, link_label="Spoolman installation guide"),
    collect=(
        Field(
            name="url",
            label="Spoolman address",
            kind="url",
            help="Include http:// and the port, for example http://192.0.2.10:7912.",
        ),
    ),
    verify_description="Asks Spoolman's API for its version at the address followed by /api/v1/info.",
    deferrable=False,
)
def connect(ctx: StepContext, values: dict[str, str]) -> StepResult:
    url = values["url"].strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        return StepResult.fail("SPOOL_UNREACHABLE", f"{url}: the address needs http:// or https://")
    try:
        with ctx.http() as client:
            response = client.get(f"{url}/api/v1/info")
    except httpx.HTTPError as exc:
        return StepResult.fail("SPOOL_UNREACHABLE", f"{url}: {exc}")
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code != 200 or not isinstance(body, dict) or "version" not in body:
        return StepResult.fail("SPOOL_NOT_SPOOLMAN", f"{url}/api/v1/info answered {response.status_code}")
    return StepResult.passed(detail=f"Spoolman {body['version']}", url=url)

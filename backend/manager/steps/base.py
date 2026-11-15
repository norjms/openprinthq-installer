"""The step type (decision 18).

Every user-facing step has five parts:

- explain: what the step is, in plain language
- act: a deep link to the exact page, plus any file to download (decision 20)
- collect: the fields to paste back
- verify: a real check that returns pass or a catalogue error code
- record: the result written into the plan

Steps register themselves with the ``@step`` decorator. Steps can be deferred, so an install can finish
with items pending rather than blocking.
"""

import importlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx

from manager.errors import InstallerError, lookup
from manager.plan.models import Plan, StepStatus, Verification
from manager.secrets import SecretStore

# Modules that define steps. They are imported by name, so nothing imports them directly; a compiled
# build has to be told to include them, which V0-BUILD-04 checks.
STEP_MODULES: tuple[str, ...] = (
    "manager.steps.examples",
    "manager.steps.owner",
    "manager.steps.database",
    "manager.steps.spoolman",
    "manager.steps.proxy",
    "manager.steps.auth",
    "manager.steps.backup",
    "manager.steps.link",
    "manager.steps.openprinthq",
    "manager.steps.store",
    "manager.steps.dns",
    "manager.steps.mail",
    "manager.steps.addons",
)

FieldKind = Literal["text", "url", "secret", "bool"]


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: FieldKind = "text"
    required: bool = True
    help: str = ""
    # A secret with keep=False is used during verify and then dropped, never stored: the privileged
    # database credential of V1-DB-02 is the case it exists for.
    keep: bool = True
    default: str = ""


@dataclass(frozen=True)
class Act:
    link: str | None = None
    link_label: str = ""
    download: str | None = None
    download_label: str = ""


@dataclass(frozen=True)
class Action:
    """A button the screen shows on a step. It posts to a path under the install API, and what comes back
    carries a ``link`` the screen opens in a new tab and also shows, since a browser can block the tab."""

    id: str
    label: str
    path: str
    note: str = ""


@dataclass(frozen=True)
class Variant:
    """How a step reads for one plan, where it differs from its definition, such as the sign-in step for
    the Authelia the installer runs. Anything left as None keeps the definition's own."""

    explain: str | None = None
    act: Act | None = None
    action: Action | None = None


@dataclass(frozen=True)
class StepResult:
    ok: bool
    error_code: str | None = None
    detail: str = ""
    # Non-secret facts a step established, such as the address of a database it set up. The interview
    # writes them into the plan's component.
    outputs: tuple[tuple[str, str], ...] = ()
    # Passed, but short of the best result, such as a proxy whose certificate this machine does not trust.
    warning_code: str | None = None

    @classmethod
    def passed(cls, detail: str = "", warning: str | None = None, **outputs: str) -> "StepResult":
        if warning is not None:
            lookup(warning)
        return cls(ok=True, detail=detail, outputs=tuple(sorted(outputs.items())), warning_code=warning)

    @classmethod
    def fail(cls, code: str, detail: str = "", **outputs: str) -> "StepResult":
        lookup(code)  # an unknown code fails loudly here, not silently in the plan
        return cls(ok=False, error_code=code, detail=detail, outputs=tuple(sorted(outputs.items())))


def _default_http() -> httpx.Client:
    return httpx.Client(timeout=10, follow_redirects=False)


def _default_pg(**kwargs: object) -> object:
    from manager.pg import connect

    return connect(**kwargs)


def _default_smtp(host: str, port: int) -> Any:
    import smtplib

    return smtplib.SMTP(host, port, timeout=20)


def _default_https(verify: bool) -> httpx.Client:
    return httpx.Client(timeout=15, follow_redirects=False, verify=verify)


@dataclass
class StepContext:
    data_dir: Path
    secrets: SecretStore = field(default_factory=SecretStore)
    http: Callable[[], httpx.Client] = _default_http
    pg: Callable[..., object] = _default_pg
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    # For steps that run after apply: the plan, the hub's API as the installer reaches it, and what this
    # step recorded last time it ran (such as a check token it is waiting on).
    plan: Plan | None = None
    install_id: str | None = None
    hub_hostname: str | None = None
    hub: object | None = None
    previous: dict[str, str] = field(default_factory=dict)
    https: Callable[[bool], httpx.Client] = _default_https
    # The Docker driver, for steps that run a helper container, such as checking the backup folder.
    driver: Callable[[], object] | None = None
    # The names this installation serves on the internet, for steps about DNS (V2-CF-01), and those it
    # serves through a Cloudflare Tunnel the installer makes (V2-CF-07).
    public_names: list[str] = field(default_factory=list)
    tunnel_names: list[str] = field(default_factory=list)
    # Asks the public reachability checker to fetch a URL (V2-CF-05); None when none is configured.
    reach_checker: Callable[[str], dict[str, Any]] | None = None
    # Runs WP-CLI against the store the installer runs: (plan, driver) to a runner (manager.store.wp_cli).
    wp_cli: Callable[[Plan, Any], Any] | None = None
    # Opens an SMTP session, (host, port) to a client; tests give a fake (V2-MAIL-03).
    smtp: Callable[[str, int], Any] = field(default_factory=lambda: _default_smtp)


Verify = Callable[[StepContext, dict[str, str]], StepResult]


@dataclass(frozen=True)
class Step:
    id: str
    title: str
    explain: str
    verify: Verify
    verify_description: str
    act: Act = Act()
    collect: tuple[Field, ...] = ()
    deferrable: bool = True
    # Changes after which the step must be verified again, such as "hostname" on restore (decision 38).
    rerun_on: frozenset[str] = frozenset()
    # Checked once the hub is running, from the summary, rather than before apply.
    after_apply: bool = False
    # Optional: until it passes it neither holds up the installation nor waits on the summary, such as
    # letting the installer manage DNS at Cloudflare (V2-CF-01).
    optional: bool = False
    # Files the installer generates for this step, as (label, path under the install API).
    downloads: tuple[tuple[str, str], ...] = ()
    # How the step reads for a given plan, where that differs from the above.
    variant: Callable[[Plan], Variant | None] | None = None
    # Shown above the explanation while the step waits to be checked again after a change in rerun_on,
    # such as a restore onto a new name. Without it the step would read as on a first install.
    rerun_note: str = ""

    def for_plan(self, plan: Plan | None) -> tuple[str, Act, Action | None]:
        """The explanation, deep link and action the screen shows for this plan."""
        found = self.variant(plan) if self.variant is not None and plan is not None else None
        if found is None:
            return self.explain, self.act, None
        return found.explain or self.explain, found.act or self.act, found.action


NO_ACT = Act()

_REGISTRY: dict[str, Step] = {}


def register(new: Step) -> Step:
    if new.id in _REGISTRY:
        raise InstallerError("STEP_DUPLICATE_ID", new.id)
    _REGISTRY[new.id] = new
    return new


def step(
    *,
    id: str,
    title: str,
    explain: str,
    verify_description: str,
    act: Act = NO_ACT,
    collect: tuple[Field, ...] = (),
    deferrable: bool = True,
    rerun_on: tuple[str, ...] = (),
    after_apply: bool = False,
    optional: bool = False,
    downloads: tuple[tuple[str, str], ...] = (),
    variant: Callable[[Plan], Variant | None] | None = None,
    rerun_note: str = "",
) -> Callable[[Verify], Verify]:
    def decorate(fn: Verify) -> Verify:
        register(
            Step(
                id=id,
                title=title,
                explain=explain,
                verify=fn,
                verify_description=verify_description,
                act=act,
                collect=collect,
                deferrable=deferrable,
                rerun_on=frozenset(rerun_on),
                after_apply=after_apply,
                optional=optional,
                downloads=downloads,
                variant=variant,
                rerun_note=rerun_note,
            )
        )
        return fn

    return decorate


def load_steps(modules: tuple[str, ...] = STEP_MODULES) -> dict[str, Step]:
    for name in modules:
        importlib.import_module(name)
    return dict(_REGISTRY)


def registry() -> dict[str, Step]:
    return dict(_REGISTRY)


def get_step(step_id: str) -> Step:
    try:
        return _REGISTRY[step_id]
    except KeyError:
        raise InstallerError("STEP_UNKNOWN", step_id) from None


def _record(
    plan: Plan, step_id: str, status: StepStatus, at: datetime, code: str | None, detail: str = ""
) -> Plan:
    verifications = dict(plan.verifications)
    verifications[step_id] = Verification(status=status, at=at, error_code=code, detail=detail)
    return plan.model_copy(update={"verifications": verifications})


def run_step(plan: Plan, step_id: str, values: dict[str, str], ctx: StepContext) -> tuple[Plan, StepResult]:
    """Collect, verify and record one step. Running a deferred step later is how it is resumed."""
    result = evaluate_step(step_id, values, ctx)
    status = StepStatus.PASSED if result.ok else StepStatus.FAILED
    return _record(plan, step_id, status, ctx.clock(), result.error_code, result.detail), result


def evaluate_step(step_id: str, values: dict[str, str], ctx: StepContext) -> StepResult:
    """Collect and verify one step without recording it."""
    current = get_step(step_id)
    missing = [f.name for f in current.collect if f.required and not str(values.get(f.name, "")).strip()]
    if missing:
        result = StepResult.fail("STEP_FIELD_MISSING", ", ".join(missing))
    else:
        values = {f.name: str(values.get(f.name) or f.default) for f in current.collect}
        for f in current.collect:
            if f.kind == "secret" and f.keep and values.get(f.name):
                ctx.secrets.put(f"secret:{step_id}.{f.name}".lower(), values[f.name])
        result = current.verify(ctx, values)
    return result


def defer_step(plan: Plan, step_id: str, ctx: StepContext) -> Plan:
    current = get_step(step_id)
    if not current.deferrable:
        raise InstallerError("STEP_NOT_DEFERRABLE", step_id)
    return _record(plan, step_id, StepStatus.DEFERRED, ctx.clock(), None)


@dataclass(frozen=True)
class InstallSummary:
    complete: bool
    passed: tuple[str, ...]
    pending: tuple[str, ...]
    blocking: tuple[str, ...]


def summarise_install(plan: Plan, step_ids: tuple[str, ...]) -> InstallSummary:
    """An install is complete when every step has passed or, if deferrable, is deferred.

    Deferred and failed deferrable steps are listed as pending; anything else blocks completion.
    """
    passed, pending, blocking = [], [], []
    for step_id in step_ids:
        current = get_step(step_id)
        record = plan.verifications.get(step_id)
        status = record.status if record else StepStatus.PENDING
        if status is StepStatus.PASSED:
            passed.append(step_id)
        elif current.deferrable and status in (StepStatus.DEFERRED, StepStatus.FAILED):
            pending.append(step_id)
        else:
            blocking.append(step_id)
    return InstallSummary(not blocking, tuple(passed), tuple(pending), tuple(blocking))


def finish_install(plan: Plan, step_ids: tuple[str, ...]) -> InstallSummary:
    summary = summarise_install(plan, step_ids)
    if not summary.complete:
        raise InstallerError("STEP_REQUIRED_NOT_PASSED", ", ".join(summary.blocking))
    return summary

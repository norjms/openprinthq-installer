"""The plan document: models, schema migrations, serialisation and interview answers."""

import json

from pydantic import ValidationError

from manager.errors import InstallerError
from manager.plan.migrations import migrate
from manager.plan.models import (
    SCHEMA_VERSION,
    Component,
    Farm,
    Mode,
    Plan,
    StepStatus,
    Verification,
    valid_hostname,
)

__all__ = [
    "SCHEMA_VERSION",
    "Component",
    "Farm",
    "Mode",
    "Plan",
    "StepStatus",
    "Verification",
    "dump_plan",
    "load_plan",
    "summarise_validation",
    "valid_hostname",
]


def dump_plan(plan: Plan) -> str:
    """Serialise a plan as one stable JSON document: sorted keys, two-space indent, trailing newline."""
    return json.dumps(plan.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"


def summarise_validation(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        where = ".".join(str(p) for p in err["loc"]) or "plan"
        parts.append(f"{where}: {err['msg']}")
    return "; ".join(parts)


def load_plan(source: str | bytes | dict) -> Plan:
    """Load a plan from JSON text or a parsed dict, migrating older schemas forward."""
    if isinstance(source, (str, bytes)):
        try:
            raw = json.loads(source)
        except json.JSONDecodeError as exc:
            raise InstallerError("PLAN_INVALID", f"not valid JSON: {exc}") from exc
    else:
        raw = source
    migrated = migrate(raw)
    try:
        return Plan.model_validate(migrated)
    except ValidationError as exc:
        raise InstallerError("PLAN_INVALID", summarise_validation(exc)) from exc

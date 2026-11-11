"""Forward migrations for the plan schema.

Every schema change adds one function here, from version N to N + 1. Loading always migrates forward to
the current version; a plan newer than the code understands is refused rather than guessed at.
"""

from collections.abc import Callable
from typing import Any

from manager.errors import InstallerError
from manager.plan.models import SCHEMA_VERSION

Raw = dict[str, Any]


def _v0_to_v1(raw: Raw) -> Raw:
    """Version 0 is the draft shape used before the schema carried a version.

    It named the farm "farm_choice" and had a single "hostname". Version 1 renames the farm and moves to
    hostnames by role, with the old single name becoming the hub's.
    """
    out = {k: v for k, v in raw.items() if k != "schema_version"}
    if "farm_choice" in out:
        out["farm"] = out.pop("farm_choice")
    if "hostname" in out:
        out["hostnames"] = {"hub": out.pop("hostname")}
    out["schema_version"] = 1
    return out


def _v1_to_v2(raw: Raw) -> Raw:
    """Version 2 adds fields only: the workspace name, a warning code and detail on verifications, and plain
    options on components.

    Every version 1 plan is a valid version 2 plan once its version number moves on.
    """
    return {**raw, "schema_version": 2}


MIGRATIONS: dict[int, Callable[[Raw], Raw]] = {0: _v0_to_v1, 1: _v1_to_v2}


def migrate(raw: object) -> Raw:
    if not isinstance(raw, dict):
        raise InstallerError("PLAN_INVALID", "the plan is not a JSON object")
    version = raw.get("schema_version", 0)
    if not isinstance(version, int) or isinstance(version, bool) or version < 0:
        raise InstallerError("PLAN_INVALID", f"schema_version {version!r} is not a version number")
    if version > SCHEMA_VERSION:
        raise InstallerError(
            "PLAN_SCHEMA_TOO_NEW", f"plan schema {version}, this installer understands up to {SCHEMA_VERSION}"
        )
    while version < SCHEMA_VERSION:
        step = MIGRATIONS.get(version)
        if step is None:
            raise InstallerError("PLAN_MIGRATION_MISSING", f"no migration from schema {version}")
        raw = step(raw)
        version = raw["schema_version"]
    return raw

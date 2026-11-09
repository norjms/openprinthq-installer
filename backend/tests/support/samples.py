import os
from datetime import UTC, datetime
from pathlib import Path

from manager.plan import Component, Farm, Mode, Plan

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
FIXED_TIME = datetime(2026, 11, 9, 12, 0, tzinfo=UTC)


def sample_plan(install_id: str = "sample-1", hub: str = "hub.example.test") -> Plan:
    return Plan(
        install_id=install_id,
        farm=Farm.OPENPRINTHQ,
        hostnames={"hub": hub, "store": "shop.example.test"},
        components={
            "demo": Component(mode=Mode.MANAGED),
            "spoolman": Component(mode=Mode.CONNECT, url=f"http://{hub}:7912"),
            "authentik": Component(mode=Mode.SKIP),
        },
        features={"telemetry": False},
    )


def check_golden(relative: str, actual: str) -> None:
    """Compare against a golden file. AHI_UPDATE_GOLDEN=1 rewrites it; review the diff before committing."""
    path = GOLDEN / relative
    if os.environ.get("AHI_UPDATE_GOLDEN") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(actual, encoding="utf-8")
        return
    assert path.exists(), f"missing golden file {relative}: run with AHI_UPDATE_GOLDEN=1 and review it"
    assert actual == path.read_text(encoding="utf-8"), f"output differs from golden file {relative}"

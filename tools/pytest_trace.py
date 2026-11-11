"""Pytest plugin for requirement traceability.

Tests declare the requirements they prove with ``@pytest.mark.req("V0-DRV-01", ...)``. An ID that is not
in the requirement list fails the run before any test executes. When AHI_TRACE_OUT is set, each test's
IDs and outcome are written there for the traceability report.
"""

import os
from pathlib import Path

import pytest

from traceability import parse_requirements, write_results

DOCS = Path(__file__).resolve().parents[1] / "docs"
# Every release's list is in force at once: v1 builds on v0 (requirements-v1.md, scope).
DEFAULT_REQUIREMENTS = (DOCS / "requirements-v0.md", DOCS / "requirements-v1.md", DOCS / "requirements-v2.md")

_ids_by_test: dict[str, tuple[str, ...]] = {}
_outcomes: dict[str, str] = {}


def _requirements_paths() -> tuple[Path, ...]:
    configured = os.environ.get("AHI_REQUIREMENTS")
    if configured:
        return tuple(Path(p) for p in configured.split(os.pathsep) if p)
    return DEFAULT_REQUIREMENTS


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "req(*ids): requirement IDs this test proves")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    known = {}
    for path in _requirements_paths():
        known.update(parse_requirements(path))
    unknown = []
    for item in items:
        ids: list[str] = []
        for marker in item.iter_markers("req"):
            ids.extend(marker.args)
        for rid in ids:
            if rid not in known:
                unknown.append(f"{item.nodeid}: {rid}")
        if ids:
            _ids_by_test[item.nodeid] = tuple(sorted(set(ids)))
    if unknown:
        raise pytest.UsageError("tests reference unknown requirement IDs:\n  " + "\n  ".join(unknown))


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.nodeid not in _ids_by_test:
        return
    if report.when == "call" or report.outcome != "passed":
        previous = _outcomes.get(report.nodeid)
        if previous != "failed":
            _outcomes[report.nodeid] = report.outcome


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    out = os.environ.get("AHI_TRACE_OUT")
    if not out:
        return
    results = [
        {"name": nodeid, "reqs": list(_ids_by_test[nodeid]), "outcome": outcome}
        for nodeid, outcome in sorted(_outcomes.items())
    ]
    write_results(Path(out), results)

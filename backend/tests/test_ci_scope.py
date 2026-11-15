"""CI's jobs side by side (decision 159): which slow jobs a change needs, and the end to end shards."""

import json
import re
from pathlib import Path

import ci_scope
import pytest
import yaml

from tests.conftest import E2E_WEIGHTS, e2e_shard_of

REPO = Path(__file__).resolve().parents[2]
TESTS = Path(__file__).resolve().parent
# A module's tests, or one of its fixture's parameters, marked to need real Docker.
MARKED = r"^(pytestmark = |@)pytest\.mark\.e2e_docker|marks=pytest\.mark\.e2e_docker"


@pytest.mark.req("V0-SCAF-05")
@pytest.mark.parametrize(
    ("paths", "ui", "e2e"),
    [
        (["docs/running-the-manager.md"], False, False),
        (["README.md", "docs/hand-install-2026-11-10.md"], False, False),
        # The requirement lists decide what the traceability report requires: everything runs.
        (["docs/requirements-v2.md"], True, True),
        (["frontend/src/lib/Express.svelte"], True, False),
        (["frontend/src/lib/Express.svelte", "docs/x.md"], True, False),
        (["backend/manager/desktops.py"], True, True),
        (["backend/manager/legal/license.md"], True, True),
        (["frontend/src/a.js", "scripts/ci/ui.sh"], True, True),
        ([], True, True),
    ],
)
def test_only_documentation_or_only_the_frontend_skips_what_it_cannot_break(paths, ui, e2e):
    assert ci_scope.scope_for(paths) == {"ui": ui, "e2e": e2e}


@pytest.mark.req("V0-SCAF-05")
def test_a_scheduled_or_manual_run_runs_everything():
    assert ci_scope.decide("schedule")[0] == {"ui": True, "e2e": True}
    assert ci_scope.decide("workflow_dispatch")[0] == {"ui": True, "e2e": True}


def _e2e_modules() -> list[str]:
    found = []
    for path in sorted(TESTS.glob("test_*.py")):
        text = path.read_text(encoding="utf-8")
        if re.search(MARKED, text, re.MULTILINE):
            found.append(f"tests/{path.name}")
    return found


@pytest.mark.req("V0-SCAF-05")
def test_every_end_to_end_module_has_a_measured_weight_and_lands_in_exactly_one_shard():
    weights = json.loads(E2E_WEIGHTS.read_text(encoding="utf-8"))
    modules = _e2e_modules()
    assert set(modules) == set(weights), "keep tests/e2e-weights.json to the end to end modules, in seconds"
    plan = e2e_shard_of(modules, 3, weights)
    assert sorted(plan) == sorted(modules) and set(plan.values()) == {0, 1, 2}
    loads = [sum(weights[m] for m in modules if plan[m] == k) for k in range(3)]
    assert max(loads) - min(loads) <= max(weights.values()), loads


@pytest.mark.req("V0-SCAF-08")
def test_the_end_to_end_job_runs_every_shard_and_the_report_needs_every_job():
    workflow = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    assert jobs["e2e"]["strategy"]["matrix"]["shard"] == [1, 2, 3]
    assert jobs["e2e"]["env"]["AHI_E2E_SHARD"] == "${{ matrix.shard }}/3"
    assert set(jobs["trace"]["needs"]) == set(jobs) - {"trace"}
    tags = [job["env"]["AHI_JOB"] for job in jobs.values()]
    assert len(tags) == len(set(tags)), "each job's tag goes into its run ID, so they must differ"

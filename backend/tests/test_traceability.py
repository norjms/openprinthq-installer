import json
from pathlib import Path

import pytest

import traceability

REPO = Path(__file__).resolve().parents[2]
TOOLS = REPO / "tools"
REQS = (
    "| ID | Requirement | Verified by |\n|---|---|---|\n"
    "| V0-ABC-01 | One. | unit |\n| V0-ABC-02 | Two. | ui |\n"
)


@pytest.mark.req("V0-TRACE-01")
def test_the_requirement_file_is_the_source_of_ids():
    reqs = traceability.parse_requirements(REPO / "docs" / "requirements-v0.md")
    assert len(reqs) == 49
    assert {r.split("-")[1] for r in reqs} == {
        "SCAF", "CON", "DRV", "PLAN", "STEP", "ERR", "TRACE", "TEST", "FLAG", "BUILD",
    }  # fmt: skip


@pytest.mark.req("V0-TRACE-01")
def test_an_unknown_requirement_id_fails_the_run(pytester, tmp_path, monkeypatch):
    requirements = tmp_path / "reqs.md"
    requirements.write_text(REQS, encoding="utf-8")
    monkeypatch.setenv("AHI_REQUIREMENTS", str(requirements))
    monkeypatch.setenv("PYTHONPATH", str(TOOLS))
    monkeypatch.delenv("AHI_TRACE_OUT", raising=False)
    pytester.makeconftest('pytest_plugins = ["pytest_trace"]')
    pytester.makepyfile('import pytest\n\n@pytest.mark.req("V0-NOPE-01")\ndef test_x():\n    pass\n')
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    assert result.ret != 0
    assert "unknown requirement IDs" in result.stdout.str() + result.stderr.str()


@pytest.mark.req("V0-TRACE-01")
def test_known_ids_are_recorded_with_outcomes(pytester, tmp_path, monkeypatch):
    requirements = tmp_path / "reqs.md"
    requirements.write_text(REQS, encoding="utf-8")
    out = tmp_path / "trace.json"
    monkeypatch.setenv("AHI_REQUIREMENTS", str(requirements))
    monkeypatch.setenv("PYTHONPATH", str(TOOLS))
    monkeypatch.setenv("AHI_TRACE_OUT", str(out))
    pytester.makeconftest('pytest_plugins = ["pytest_trace"]')
    pytester.makepyfile(
        'import pytest\n\n@pytest.mark.req("V0-ABC-01")\ndef test_ok():\n    pass\n\n'
        '@pytest.mark.req("V0-ABC-02")\ndef test_bad():\n    assert False\n'
    )
    pytester.runpytest_subprocess("-p", "no:cacheprovider")
    results = {r["reqs"][0]: r["outcome"] for r in json.loads(out.read_text())["results"]}
    assert results == {"V0-ABC-01": "passed", "V0-ABC-02": "failed"}


@pytest.mark.req("V0-TRACE-02")
def test_playwright_title_tags_are_read_from_its_json_report(tmp_path):
    report = {
        "config": {},
        "suites": [
            {
                "title": "health.spec.js",
                "specs": [
                    {
                        "title": "page shows health @V0-ABC-02",
                        "tags": ["@V0-ABC-02"],
                        "tests": [{"results": [{"status": "passed"}]}],
                    }
                ],
                "suites": [],
            }
        ],
    }
    (tmp_path / "trace-ui.json").write_text(json.dumps(report), encoding="utf-8")
    results = traceability.load_results(tmp_path)
    assert [(r.reqs, r.outcome) for r in results] == [(("V0-ABC-02",), "passed")]


@pytest.mark.req("V0-TRACE-03")
def test_the_report_lists_covered_and_uncovered_requirements_and_gates_on_gaps(tmp_path):
    (tmp_path / "reqs.md").write_text(REQS, encoding="utf-8")
    results = tmp_path / "results"
    traceability.write_results(
        results / "unit.json", [{"name": "t1", "reqs": ["V0-ABC-01"], "outcome": "passed"}]
    )
    out = tmp_path / "report.md"
    args = [
        "report",
        "--requirements",
        str(tmp_path / "reqs.md"),
        "--results",
        str(results),
        "--out",
        str(out),
    ]
    assert traceability.main(args) == 0
    assert traceability.main([*args, "--require-all"]) == 1
    report = out.read_text(encoding="utf-8")
    assert "| V0-ABC-01 | covered | t1 |" in report
    assert "| V0-ABC-02 | NOT COVERED | none |" in report

    assert traceability.main(["record", "--out", str(results / "ci.json"), "--name", "ci step",
                              "--outcome", "passed", "V0-ABC-02"]) == 0  # fmt: skip
    assert traceability.main([*args, "--require-all"]) == 0


@pytest.mark.req("V0-TRACE-03")
def test_failing_tests_and_unknown_ids_fail_the_gate(tmp_path):
    (tmp_path / "reqs.md").write_text(REQS, encoding="utf-8")
    results = tmp_path / "results"
    traceability.write_results(
        results / "unit.json",
        [
            {"name": "t1", "reqs": ["V0-ABC-01"], "outcome": "passed"},
            {"name": "t2", "reqs": ["V0-ABC-02"], "outcome": "passed"},
            {"name": "t3", "reqs": ["V0-ABC-02"], "outcome": "failed"},
        ],
    )
    args = ["report", "--requirements", str(tmp_path / "reqs.md"), "--results", str(results)]
    assert traceability.main([*args, "--out", str(tmp_path / "r.md"), "--require-all"]) == 1
    traceability.write_results(
        results / "unit.json", [{"name": "t", "reqs": ["V0-ZZZ-09"], "outcome": "passed"}]
    )
    assert traceability.main([*args, "--out", str(tmp_path / "r2.md"), "--require-all"]) == 1


@pytest.mark.req("V0-TRACE-03")
def test_several_requirement_lists_report_together_and_require_gates_on_a_subset(tmp_path):
    (tmp_path / "v0.md").write_text(REQS, encoding="utf-8")
    (tmp_path / "v1.md").write_text(
        "| ID | Requirement | Verified by |\n|---|---|---|\n"
        "| V1-NEW-01 | Done. | unit |\n| V1-LATER-01 | Later. | ui |\n",
        encoding="utf-8",
    )
    results = tmp_path / "results"
    traceability.write_results(
        results / "unit.json",
        [{"name": "t", "reqs": ["V0-ABC-01", "V0-ABC-02", "V1-NEW-01"], "outcome": "passed"}],
    )
    args = [
        "report",
        "--requirements",
        str(tmp_path / "v0.md"),
        str(tmp_path / "v1.md"),
        "--results",
        str(results),
    ]
    out = tmp_path / "r.md"
    assert traceability.main([*args, "--out", str(out), "--require-all"]) == 1
    assert traceability.main([*args, "--out", str(out), "--require", "V0-", "V1-NEW-"]) == 0
    assert traceability.main([*args, "--out", str(out), "--require", "V0-", "V1-LATER-01"]) == 1
    assert "3 of 4 requirements covered" in out.read_text(encoding="utf-8")


@pytest.mark.req("V0-TRACE-03")
def test_a_known_list_lets_tests_use_its_ids_without_requiring_them(tmp_path):
    (tmp_path / "v0.md").write_text(REQS, encoding="utf-8")
    (tmp_path / "v2.md").write_text(
        "| ID | Requirement | Verified by |\n|---|---|---|\n"
        "| V2-NEW-01 | Done. | unit |\n| V2-LIVE-01 | Needs keys. | e2e |\n",
        encoding="utf-8",
    )
    results = tmp_path / "results"
    traceability.write_results(
        results / "unit.json",
        [{"name": "t", "reqs": ["V0-ABC-01", "V0-ABC-02", "V2-NEW-01"], "outcome": "passed"}],
    )
    out = tmp_path / "r.md"
    base = ["report", "--requirements", str(tmp_path / "v0.md"), "--results", str(results), "--out", str(out)]
    assert traceability.main([*base, "--require-all"]) == 1, "V2-NEW-01 is unknown without the list"
    assert traceability.main([*base, "--known", str(tmp_path / "v2.md"), "--require-all"]) == 0
    assert "| V2-LIVE-01 | NOT COVERED | none |" in out.read_text(encoding="utf-8")


@pytest.mark.req("V0-TRACE-03")
def test_the_hub_contract_runs_inside_the_pinned_image_before_the_report_and_every_requirement_is_required():
    workflow = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert workflow.index("scripts/ci/hub.sh") < workflow.index("scripts/ci/trace.sh")
    hub = (REPO / "scripts" / "ci" / "hub.sh").read_text(encoding="utf-8")
    assert "from manager.components import HUB_IMAGE" in hub and '"$hub_image"' in hub
    assert "--network none" in hub and "AHI_TRACE_OUT" in hub and "tools/hub_contract" in hub
    contract = (TOOLS / "hub_contract" / "test_hub_contract.py").read_text(encoding="utf-8")
    assert '@pytest.mark.req("V1-HUB-02")' in contract and '@pytest.mark.req("V1-HUB-04")' in contract
    trace = (REPO / "scripts" / "ci" / "trace.sh").read_text(encoding="utf-8")
    assert "--require-all" in trace

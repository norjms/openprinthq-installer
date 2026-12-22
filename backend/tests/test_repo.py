"""Checks on the repository itself: compose files, the CI workflow, and project rules."""

import json
import re
from pathlib import Path

import pytest
import yaml
from check_em_dash import find_em_dashes

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"
RUNNER = "ubuntu-latest"  # GitHub's own machines: this repository is public (decision 218)
SKIP = {"node_modules", ".git", ".svelte-kit"}


def _compose_files() -> list[Path]:
    found = [
        p
        for pattern in ("compose*.y*ml", "docker-compose*.y*ml")
        for p in REPO.rglob(pattern)
        if not SKIP & set(p.relative_to(REPO).parts)
    ]
    return sorted(set(found))


def _workflow() -> dict:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    data["on"] = data.pop(True, data.get("on"))  # YAML 1.1 reads a bare "on" key as true
    return data


@pytest.mark.req("V0-CON-02")
def test_only_the_manager_service_mounts_the_docker_socket():
    files = _compose_files()
    assert files, "no compose files found"
    for path in files:
        services = yaml.safe_load(path.read_text(encoding="utf-8")).get("services", {})
        mounting = {
            name
            for name, service in services.items()
            for volume in service.get("volumes", [])
            if "docker.sock" in (volume if isinstance(volume, str) else volume.get("source", ""))
        }
        assert mounting <= {"manager"}, f"{path.name}: {sorted(mounting)} mount the Docker socket"


@pytest.mark.req("V0-CON-01")
def test_nothing_routes_the_manager_through_a_reverse_proxy():
    for path in _compose_files():
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"traefik\.|caddy|VIRTUAL_HOST|LETSENCRYPT_HOST", text), path.name
        services = yaml.safe_load(text).get("services", {})
        for port in services.get("manager", {}).get("ports", []):
            assert str(port).startswith("127.0.0.1:"), (
                f"{path.name}: dev manager port {port} is not local only"
            )


@pytest.mark.req("V0-SCAF-03")
def test_the_dev_environment_needs_no_manual_setup():
    compose = REPO / "compose.yaml"
    text = compose.read_text(encoding="utf-8")
    assert "env_file" not in text
    assert not re.search(r"\$\{[A-Z_]+\}", text), "variables without defaults need manual setup"
    services = yaml.safe_load(text)["services"]
    assert set(services) == {"manager", "web"}
    assert all("build" in s and "healthcheck" in s for s in services.values())


@pytest.mark.req("V0-SCAF-04")
def test_lint_and_format_are_configured_for_both_halves():
    assert re.search(r"^line-length\s*=", (REPO / "ruff.toml").read_text(encoding="utf-8"), re.MULTILINE)
    scripts = json.loads((REPO / "frontend" / "package.json").read_text(encoding="utf-8"))["scripts"]
    assert "svelte-check" in scripts["check"] and "prettier --check" in scripts["format:check"]
    lint = (REPO / "scripts" / "ci" / "lint.sh").read_text(encoding="utf-8")
    for command in ("ruff check", "ruff format --check", "npm run check", "npm run format:check"):
        assert command in lint
    pinned = (REPO / "backend" / "requirements.txt").read_text(encoding="utf-8").split()
    assert pinned and all("==" in line for line in pinned)


@pytest.mark.req("V0-SCAF-05")
def test_one_pipeline_runs_every_stage_on_pull_requests_and_main():
    workflow = _workflow()
    assert "pull_request" in workflow["on"]
    assert workflow["on"]["push"]["branches"] == ["main"]
    runs = [step.get("run", "") for job in workflow["jobs"].values() for step in job["steps"]]
    stages = ["lint.sh", "secrets.sh", "unit.sh", "ui.sh", "e2e.sh", "build.sh", "trace.sh"]
    positions = [next(i for i, run in enumerate(runs) if stage in run) for stage in stages]
    assert positions == sorted(positions), "stages run out of order"


@pytest.mark.req("V0-SCAF-08")
def test_ci_runs_on_githubs_machines_and_cleans_up():
    for path in sorted((REPO / ".github" / "workflows").glob("*.y*ml")):
        text = path.read_text(encoding="utf-8")
        assert "pull_request_target" not in text, path.name
        assert "self-hosted" not in text, path.name
    workflow = _workflow()
    for job in workflow["jobs"].values():
        assert job["runs-on"] == RUNNER
        cleanup = [s for s in job["steps"] if "cleanup.sh" in s.get("run", "")]
        assert cleanup and cleanup[-1].get("if") == "always()"
    cleanup_script = (REPO / "scripts" / "ci" / "cleanup.sh").read_text(encoding="utf-8")
    assert "label=artisanhub.managed" in cleanup_script


@pytest.mark.req("V0-SCAF-06")
def test_secret_scanning_runs_before_commit_and_in_ci_over_full_history():
    hooks = yaml.safe_load((REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    assert any("gitleaks" in repo["repo"] for repo in hooks["repos"])
    script = (REPO / "scripts" / "ci" / "secrets.sh").read_text(encoding="utf-8")
    lib = (REPO / "scripts" / "ci" / "lib.sh").read_text(encoding="utf-8")
    assert re.search(r'GITLEAKS_IMAGE="zricethezav/gitleaks:v[0-9.]+"', lib)
    assert '"$GITLEAKS_IMAGE" git /repo' in script
    # A scan that reads no commits must fail, not pass: on a mounted checkout with another owner, git refuses
    # the repository and gitleaks scanned nothing yet reported no leaks.
    assert "GIT_CONFIG_KEY_0=safe.directory" in script
    assert "commits scanned" in script and "scanned no commits" in script
    checkout = next(
        s
        for job in _workflow()["jobs"].values()
        for s in job["steps"]
        if "actions/checkout" in s.get("uses", "")
    )
    assert checkout["with"]["fetch-depth"] == 0


@pytest.mark.req("V0-SCAF-07")
def test_no_em_dashes_anywhere_and_the_check_catches_one(tmp_path):
    assert find_em_dashes(REPO) == []
    (tmp_path / "notes.md").write_text("fine\nnot fine \u2014 here\n", encoding="utf-8")
    assert find_em_dashes(tmp_path) == ["notes.md:2"]

#!/usr/bin/env python3
"""Which of CI's slower jobs a change needs (decision 205).

The lint, secret scan, unit, hub contract and build jobs always run. The UI and end to end jobs run unless:

- the change touches only documentation (``docs/`` other than the requirement lists, or a top-level
  Markdown file): neither runs;
- the change touches only the frontend (and documentation): the end to end suite, which never loads the
  frontend, does not run;
- it is a push to ``main`` whose code is exactly that of a pull request head on which CI passed: that run
  proved it, so neither runs again (V0-SCAF-05). A pull request is merged only when it is up to date with
  ``main`` (tools/merge_when_green.py in artisan-hub-deploy), so a squash merge's tree is its head's.

A scheduled or manual run runs everything. The traceability report requires full coverage only when both
ran (scripts/ci/trace.sh).

In a workflow it reads GITHUB_EVENT_NAME, GITHUB_REPOSITORY, BASE_SHA (a pull request's base), BEFORE_SHA (a
push's previous head) and GH_TOKEN, and writes ``ui``, ``e2e`` and ``full`` to GITHUB_OUTPUT.
"""

import json
import os
import subprocess
import sys
import urllib.request

ALL = {"ui": True, "e2e": True}


def is_docs(path: str) -> bool:
    if path.startswith("docs/"):
        return not path.startswith("docs/requirements-")
    return "/" not in path and path.endswith(".md")


def scope_for(paths: list[str]) -> dict[str, bool]:
    code = [p for p in paths if not is_docs(p)]
    if not paths:
        return dict(ALL)
    if not code:
        return {"ui": False, "e2e": False}
    if all(p.startswith("frontend/") for p in code):
        return {"ui": True, "e2e": False}
    return dict(ALL)


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def _changed(base: str) -> list[str] | None:
    try:
        return [p for p in _git("diff", "--name-only", base, "HEAD").splitlines() if p]
    except subprocess.CalledProcessError:
        return None  # the base is not here (a force push, a first push): run everything


def _api(path: str) -> dict | list:
    repo = os.environ["GITHUB_REPOSITORY"]
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/{path}",
        headers={
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(request, timeout=20) as answer:
        return json.load(answer)


def proven_by_pull_request(sha: str) -> str | None:
    """The pull request whose head has exactly this commit's code and passed CI, if there is one."""
    try:
        tree = _git("rev-parse", f"{sha}^{{tree}}").strip()
        for pull in _api(f"commits/{sha}/pulls"):
            if not pull.get("merged_at"):
                continue
            head = pull["head"]["sha"]
            _git("fetch", "--quiet", "--no-tags", "origin", f"pull/{pull['number']}/head")
            if _git("rev-parse", f"{head}^{{tree}}").strip() != tree:
                continue
            runs = _api(f"actions/runs?head_sha={head}&event=pull_request&per_page=20")["workflow_runs"]
            if any(r["name"] == "ci" and r["conclusion"] == "success" for r in runs):
                return f"#{pull['number']}"
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"could not check the pull request ({exc}); running everything", file=sys.stderr)
    return None


def decide(event: str) -> tuple[dict[str, bool], str]:
    if event == "pull_request":
        paths = _changed(os.environ.get("BASE_SHA", ""))
        if paths is None:
            return dict(ALL), "pull request; its base is not here"
        return scope_for(paths), f"pull request changing {len(paths)} files"
    if event == "push":
        sha = _git("rev-parse", "HEAD").strip()
        pull = proven_by_pull_request(sha)
        if pull:
            return {"ui": False, "e2e": False}, f"push of the code {pull} passed CI on"
        paths = _changed(os.environ.get("BEFORE_SHA", ""))
        if paths is None:
            return dict(ALL), "push; the previous head is not here"
        return scope_for(paths), f"push changing {len(paths)} files"
    return dict(ALL), f"{event}: everything"


def main() -> int:
    scope, why = decide(os.environ.get("GITHUB_EVENT_NAME", ""))
    scope["full"] = scope["ui"] and scope["e2e"]
    print(f"{why}: " + ", ".join(f"{k} {'yes' if v else 'no'}" for k, v in scope.items()))
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            for key, value in scope.items():
                f.write(f"{key}={'true' if value else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

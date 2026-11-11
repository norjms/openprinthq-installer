"""Requirement traceability (decision 41).

The requirement list in docs/requirements-v0.md is the source of IDs. Tests reference IDs; this tool
reads their results and reports which requirements are covered by passing tests and which are not.

Subcommands:
  record  write a result for a CI step that proves requirements, in the same format the tests produce
  report  merge every results file and write the coverage report; --require-all fails on any gap

Standard library only, so it runs anywhere CI does.
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ID_RE = re.compile(r"V\d+-[A-Z]+-\d{2}")
ROW_RE = re.compile(r"^\|\s*(V\d+-[A-Z]+-\d{2})\s*\|")
TAG_RE = re.compile(r"@(V\d+-[A-Z]+-\d{2})\b")
FORMAT = "ahi-trace-1"


@dataclass(frozen=True)
class Requirement:
    id: str
    text: str
    verified_by: str
    withdrawn: bool


@dataclass
class Result:
    source: str
    name: str
    reqs: tuple[str, ...]
    outcome: str


@dataclass
class Coverage:
    covered: dict[str, list[str]] = field(default_factory=dict)
    failing: dict[str, list[str]] = field(default_factory=dict)
    uncovered: list[str] = field(default_factory=list)
    unknown: list[tuple[str, str]] = field(default_factory=list)


def parse_requirements(path: Path) -> dict[str, Requirement]:
    reqs: dict[str, Requirement] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not ROW_RE.match(line):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            raise ValueError(f"requirement row has too few cells: {line}")
        rid, text, verified = cells[0], " | ".join(cells[1:-1]), cells[-1]
        if rid in reqs:
            raise ValueError(f"duplicate requirement ID {rid}")
        reqs[rid] = Requirement(rid, text, verified, text.lower().startswith("withdrawn"))
    if not reqs:
        raise ValueError(f"no requirements found in {path}")
    return reqs


def _playwright_results(data: dict, source: str) -> list[Result]:
    out: list[Result] = []

    def walk(suite: dict, trail: list[str]) -> None:
        for spec in suite.get("specs", []):
            ids = set(TAG_RE.findall(spec.get("title", "")))
            ids.update(t.lstrip("@") for t in spec.get("tags", []) if ID_RE.fullmatch(t.lstrip("@")))
            statuses = [r.get("status") for t in spec.get("tests", []) for r in t.get("results", [])]
            outcome = "passed" if statuses and all(s == "passed" for s in statuses) else "failed"
            name = " > ".join([*trail, spec.get("title", "")])
            out.append(Result(source, name, tuple(sorted(ids)), outcome))
        for child in suite.get("suites", []):
            walk(child, [*trail, child.get("title", "")])

    for suite in data.get("suites", []):
        walk(suite, [suite.get("title", "")])
    return out


def load_results(results_dir: Path) -> list[Result]:
    results: list[Result] = []
    for path in sorted(results_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("format") == FORMAT:
            for item in data.get("results", []):
                results.append(Result(path.name, item["name"], tuple(item["reqs"]), item["outcome"]))
        elif isinstance(data, dict) and "suites" in data and "config" in data:
            results.extend(_playwright_results(data, path.name))
    return results


def coverage(reqs: dict[str, Requirement], results: list[Result]) -> Coverage:
    cov = Coverage()
    for result in results:
        for rid in result.reqs:
            if rid not in reqs:
                cov.unknown.append((result.name, rid))
            elif result.outcome == "passed":
                cov.covered.setdefault(rid, []).append(result.name)
            elif result.outcome == "failed":
                cov.failing.setdefault(rid, []).append(result.name)
    cov.uncovered = [rid for rid, r in reqs.items() if not r.withdrawn and rid not in cov.covered]
    return cov


def render(reqs: dict[str, Requirement], cov: Coverage) -> str:
    active = [r for r in reqs.values() if not r.withdrawn]
    lines = [
        "# Requirement traceability",
        "",
        f"{len(active) - len(cov.uncovered)} of {len(active)} requirements covered by passing tests.",
        "",
        "| ID | Status | Passing tests |",
        "|---|---|---|",
    ]
    for rid, req in reqs.items():
        if req.withdrawn:
            status = "withdrawn"
        elif rid in cov.failing:
            status = "FAILING"
        elif rid in cov.covered:
            status = "covered"
        else:
            status = "NOT COVERED"
        tests = "<br>".join(sorted(set(cov.covered.get(rid, [])))) or "none"
        lines.append(f"| {rid} | {status} | {tests} |")
    if cov.unknown:
        lines += ["", "## Unknown IDs referenced by tests", ""]
        lines += [f"- `{rid}` in {name}" for name, rid in cov.unknown]
    return "\n".join(lines) + "\n"


def write_results(out: Path, results: list[dict]) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"format": FORMAT, "results": results}, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record")
    rec.add_argument("--out", type=Path, required=True)
    rec.add_argument("--name", required=True)
    rec.add_argument("--outcome", choices=["passed", "failed"], required=True)
    rec.add_argument("ids", nargs="+")
    rep = sub.add_parser("report")
    rep.add_argument("--requirements", type=Path, nargs="+", required=True)
    rep.add_argument("--results", type=Path, required=True)
    rep.add_argument("--out", type=Path, required=True)
    rep.add_argument("--require-all", action="store_true")
    rep.add_argument(
        "--known",
        type=Path,
        nargs="+",
        default=[],
        help="requirement lists whose IDs tests may use and the report shows, but no gate requires yet",
    )
    rep.add_argument(
        "--require",
        nargs="+",
        default=[],
        metavar="ID_OR_PREFIX",
        help="gate only on these requirements, by ID or prefix, while a release is still being built",
    )
    args = parser.parse_args(argv)

    if args.command == "record":
        bad = [i for i in args.ids if not ID_RE.fullmatch(i)]
        if bad:
            parser.error(f"not requirement IDs: {bad}")
        write_results(args.out, [{"name": args.name, "reqs": sorted(args.ids), "outcome": args.outcome}])
        return 0

    reqs: dict[str, Requirement] = {}
    known_only: set[str] = set()
    for path in [*args.requirements, *args.known]:
        for rid, req in parse_requirements(path).items():
            if rid in reqs:
                raise ValueError(f"duplicate requirement ID {rid}")
            reqs[rid] = req
            if path in args.known:
                known_only.add(rid)
    cov = coverage(reqs, load_results(args.results))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(reqs, cov), encoding="utf-8")
    active = sum(1 for r in reqs.values() if not r.withdrawn)
    print(f"traceability: {active - len(cov.uncovered)}/{active} covered, report in {args.out}")
    for rid in cov.uncovered:
        print(f"  not covered: {rid}")
    for rid, names in sorted(cov.failing.items()):
        print(f"  failing: {rid} ({', '.join(names)})")
    for name, rid in cov.unknown:
        print(f"  unknown ID {rid} in {name}")
    gaps = [rid for rid in cov.uncovered if rid not in known_only]
    if args.require_all and (gaps or cov.unknown or cov.failing):
        return 1
    if args.require:
        required = [rid for rid in gaps if any(rid.startswith(p) for p in args.require)]
        for rid in required:
            print(f"  required now and not covered: {rid}")
        if required or cov.unknown or cov.failing:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

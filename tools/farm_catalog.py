#!/usr/bin/env python3
"""Copy OpenPrintHQ Farm's printer catalog into the installer (B23).

    python tools/farm_catalog.py <norjms/openprinthq checkout>

The catalog (``farm/db/control-framework/ctl_framework.sql`` in norjms/openprinthq: every OrcaSlicer printer
model, its manufacturer, command dialect and connection) is generated in the farm repository from OrcaSlicer's
model list, and changes when OrcaSlicer moves (round 30). The installer loads its copy into the farm engine's
database on every apply (``manager/farm_catalog.py``), so run this whenever the farm's catalog changes, with
the farm checkout at the commit the installer pins, and commit the result. The copy names the farm commit it
came from on its first line.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SOURCE = Path("farm/db/control-framework/ctl_framework.sql")
TARGET = Path(__file__).resolve().parent.parent / "backend/manager/farm/ctl_framework.sql"
HEADER = (
    "-- Copied by tools/farm_catalog.py from norjms/openprinthq {commit}, {source}. Do not edit here. "
    "License: GNU AGPL-3.0 (legal/third-party-notices.md).\n"
)


def head_commit(farm: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(farm), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


def copy(farm: Path, target: Path = TARGET, commit: str | None = None) -> str:
    text = (farm / SOURCE).read_text(encoding="utf-8")
    if "CREATE TABLE IF NOT EXISTS ctl_printer_type" not in text or not text.rstrip().endswith("COMMIT;"):
        raise SystemExit(f"{farm / SOURCE} does not look like the printer catalog")
    commit = commit or head_commit(farm)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(HEADER.format(commit=commit, source=SOURCE) + text, encoding="utf-8")
    return commit


def main(argv: list[str]) -> None:
    if len(argv) != 2:
        raise SystemExit(__doc__.splitlines()[2].strip())
    commit = copy(Path(argv[1]))
    print(f"copied the printer catalog from norjms/openprinthq {commit[:7]}")


if __name__ == "__main__":
    main(sys.argv)

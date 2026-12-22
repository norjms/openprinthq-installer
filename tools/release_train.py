"""Write and check a release train's record (docs/release-trains.md, V2-TRAIN-01).

The release pipeline runs this from a checkout of this repository at the release's commit, once every build
and test of the release has passed. The checks are the installer's own (manager.trains), so a record it writes
is one an installation can read.

    python tools/release_train.py write --train nightly --commit <40 hex> \
        --installer ghcr.io/norjms/openprinthq-installer:sha-<7>@sha256:<64 hex> \
        --built-at 2026-12-22T03:40:00+00:00 --change "Printer pages load faster" > nightly.json
    python tools/release_train.py promote --train stable beta.json > stable.json
    python tools/release_train.py check beta.json

``write`` counts the commit itself, so the number cannot be mistyped, and names every part this checkout pins.
``promote`` moves a release to another train as it is: only the train's name and the time change.
"""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from manager import trains  # noqa: E402


def number_of(commit: str) -> int:
    root = Path(__file__).resolve().parent.parent
    out = subprocess.run(
        ["git", "-C", str(root), "rev-list", "--count", commit], check=True, capture_output=True, text=True
    )
    return int(out.stdout.strip())


def version_of(number: int, built_at: str) -> str:
    return f"{datetime.fromisoformat(built_at).astimezone(UTC):%Y.%m.%d}-{number}"


def now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def checked(record: dict) -> trains.Release:
    release = trains.Release.model_validate(record)
    if not trains.is_installer_image(release.installer):
        raise ValueError(f"not the installer's image by digest: {release.installer}")
    return release


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    write = commands.add_parser("write")
    write.add_argument("--train", required=True, choices=trains.TRAINS)
    write.add_argument("--commit", required=True)
    write.add_argument("--installer", required=True)
    write.add_argument("--built-at", required=True)
    write.add_argument("--number", type=int, help="only when git cannot count it here")
    write.add_argument("--change", action="append", default=[])
    promote = commands.add_parser("promote")
    promote.add_argument("--train", required=True, choices=trains.TRAINS)
    promote.add_argument("record", type=Path)
    check = commands.add_parser("check")
    check.add_argument("record", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "write":
            number = args.number or number_of(args.commit)
            record = {
                "schema": trains.SCHEMA,
                "train": args.train,
                "number": number,
                "version": version_of(number, args.built_at),
                "commit": args.commit,
                "built_at": args.built_at,
                "published_at": now(),
                "installer": args.installer,
                "parts": trains.parts(),
                "changes": args.change,
            }
            record = checked(record).record()
        else:
            # What this version does not know, such as the apps, is kept as it is.
            record = json.loads(args.record.read_text(encoding="utf-8"))
            if args.command == "promote":
                record.update(train=args.train, published_at=now())
            checked(record)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"not a release: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(record, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

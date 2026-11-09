"""Fail if any Markdown file or script contains an em dash (V0-SCAF-07).

The project rule is no em dashes in documents or scripts. This makes it enforced rather than remembered.
"""

import sys
from pathlib import Path

EM_DASH = "\u2014"
SUFFIXES = {
    ".md", ".py", ".sh", ".js", ".ts", ".svelte", ".html", ".css",
    ".yml", ".yaml", ".toml", ".json", ".txt", ".cfg", ".ini",
}  # fmt: skip
NAMES = {"Dockerfile", "Dockerfile.dev", "Dockerfile.compiled", ".gitignore", ".prettierrc"}
SKIP_DIRS = {".git", "node_modules", ".svelte-kit", "build", "reports", "test-results", "__pycache__",
             ".pytest_cache", ".ruff_cache", ".venv"}  # fmt: skip


def find_em_dashes(root: Path) -> list[str]:
    hits = []
    for path in sorted(root.rglob("*")):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        if not path.is_file() or (path.suffix not in SUFFIXES and path.name not in NAMES):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if EM_DASH in line:
                hits.append(f"{path.relative_to(root)}:{number}")
    return hits


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else ".").resolve()
    hits = find_em_dashes(root)
    for hit in hits:
        print(f"em dash: {hit}")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

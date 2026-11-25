"""Keep the installer's two OrcaSlicer images at one version (round 30).

OpenPrintHQ Farm's slicing service and the optional OrcaSlicer desktop (norjms/openprinthq-orcaslicer,
linuxserver.io's image in the OpenPrintHQ look) must run the same OrcaSlicer. The farm records its version in
slicer/orcaslicer.env and moves to a new release only once the desktop is published at that release too: the
desktop is tagged <version>-ls<build>, after the linuxserver.io release it is built from. This tool reads the
farm's version, looks up the digest of both images at that version (the desktop's newest build of it), and
rewrites the pins in backend/manager/components.py together:

  python3 tools/orcaslicer_bump.py            say what would change, and exit 1 if anything would
  python3 tools/orcaslicer_bump.py --write    rewrite components.py
  python3 tools/orcaslicer_bump.py --version 2.5.0 --write

It refuses a version either image lacks, so the two never drift. Standard library only.
"""

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPONENTS = ROOT / "backend" / "manager" / "components.py"
FARM_ENV = "https://raw.githubusercontent.com/norjms/openprinthq/main/farm/slicer/orcaslicer.env"
# Both images are on GitHub's registry.
FARM_REPO = "norjms/openprinthq-farm-slicer"
DESKTOP_REPO = "norjms/openprinthq-orcaslicer"
INDEX_TYPES = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)
VERSION_RE = re.compile(r'^ORCASLICER_VERSION = "([0-9][0-9.]*)"$', re.M)
FARM_PIN_RE = re.compile(r"(openprinthq-farm-slicer:\{ORCASLICER_VERSION\}@sha256:)([0-9a-fA-Z_]+)")
DESKTOP_PIN_RE = re.compile(
    r"(openprinthq-orcaslicer:\{ORCASLICER_VERSION\}-ls)([0-9]+)(@sha256:)([0-9a-fA-Z_]+)"
)


def _get(url: str, headers: dict[str, str] | None = None, method: str = "GET") -> urllib.request.addinfourl:
    request = urllib.request.Request(url, headers=headers or {}, method=method)
    return urllib.request.urlopen(request, timeout=30)  # noqa: S310 - fixed https addresses


def farm_version() -> str:
    """The OrcaSlicer version OpenPrintHQ Farm runs, from its main branch."""
    text = _get(FARM_ENV).read().decode()
    match = re.search(r"^ORCASLICER_VERSION=([0-9][0-9.]*)\s*$", text, re.M)
    if not match:
        raise SystemExit(f"no ORCASLICER_VERSION in {FARM_ENV}")
    return match.group(1)


def _token(repo: str) -> str:
    return json.load(_get(f"https://ghcr.io/token?scope=repository:{repo}:pull"))["token"]


def desktop_build(version: str) -> str | None:
    """The desktop's newest linuxserver.io build of ``version`` (the N of <version>-lsN), or None."""
    try:
        token = _token(DESKTOP_REPO)
        tags = (
            json.load(
                _get(
                    f"https://ghcr.io/v2/{DESKTOP_REPO}/tags/list?n=1000",
                    {"Authorization": f"Bearer {token}"},
                )
            ).get("tags")
            or []
        )
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            return None
        raise
    builds = [int(m.group(1)) for t in tags if (m := re.fullmatch(re.escape(version) + r"-ls([0-9]+)", t))]
    return str(max(builds)) if builds else None


def digest(repo: str, tag: str) -> str | None:
    """The digest of ghcr.io/<repo>:<tag>, or None when there is no such tag."""
    token = _token(repo)
    try:
        answer = _get(
            f"https://ghcr.io/v2/{repo}/manifests/{tag}",
            {"Authorization": f"Bearer {token}", "Accept": INDEX_TYPES},
            method="HEAD",
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    found = answer.headers.get("Docker-Content-Digest", "")
    return found.removeprefix("sha256:") or None


def rewrite(text: str, version: str, farm: str, desktop: str, build: str) -> str:
    """components.py with both images at ``version`` (the desktop at linuxserver.io's build ``build``),
    pinned to these digests."""
    for pattern in (VERSION_RE, FARM_PIN_RE, DESKTOP_PIN_RE):
        if len(pattern.findall(text)) != 1:
            raise SystemExit(f"components.py does not have exactly one match for {pattern.pattern}")
    text = VERSION_RE.sub(f'ORCASLICER_VERSION = "{version}"', text)
    text = FARM_PIN_RE.sub(lambda m: m.group(1) + farm, text)
    return DESKTOP_PIN_RE.sub(lambda m: m.group(1) + build + m.group(3) + desktop, text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", help="the OrcaSlicer version; default: the one OpenPrintHQ Farm runs")
    parser.add_argument("--write", action="store_true", help="rewrite components.py")
    args = parser.parse_args(argv)
    version = args.version or farm_version()
    build = desktop_build(version)
    farm = digest(FARM_REPO, version)
    desktop = digest(DESKTOP_REPO, f"{version}-ls{build}") if build else None
    missing = [name for name, found in ((FARM_REPO, farm), (DESKTOP_REPO, desktop)) if not found]
    if missing:
        print(
            f"OrcaSlicer {version}: not published yet for {', '.join(missing)}; nothing changes",
            file=sys.stderr,
        )
        return 2
    before = COMPONENTS.read_text(encoding="utf-8")
    after = rewrite(before, version, farm, desktop, build)
    if after == before:
        print(f"OrcaSlicer {version}: both images already pinned")
        return 0
    print(f"OrcaSlicer {version}: farm slicer sha256:{farm}, desktop {version}-ls{build} sha256:{desktop}")
    if args.write:
        COMPONENTS.write_text(after, encoding="utf-8")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())

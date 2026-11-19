"""Repository rules for v1 environments (decision 79): no deployment addresses in the repository
(V1-ENV-02), and CI that never touches the shared hub tree or the production host (V1-ENV-03)."""

import hashlib
import ipaddress
import re
from pathlib import Path

import pytest

from manager import components as comp

REPO = Path(__file__).resolve().parents[2]
SKIP_DIRS = {".git", "node_modules", "reports", ".svelte-kit", "build", "dist", "__pycache__", ".venv"}
TEXT_SUFFIXES = {
    ".py",
    ".md",
    ".sh",
    ".yml",
    ".yaml",
    ".toml",
    ".json",
    ".txt",
    ".js",
    ".ts",
    ".svelte",
    ".html",
    ".css",
    ".cfg",
    ".ini",
    "",
}

# The deployment's own domains, as SHA-256 hashes, so that this test does not itself put them in the
# repository. A host name matches when its last two labels hash to one of these.
DEPLOYMENT_DOMAIN_HASHES = {
    "aff25253f59888e8dca138a44b434c7fc7660b058f29d59697cb40c3aef5e28e",
    "4a1fb98dbfaa6046775c23a2729fe33428de15c6ca7fb90dabe56319672c33d9",
}

IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
HOST_RE = re.compile(r"\b((?:[a-z0-9-]+\.)+[a-z]{2,})\b", re.IGNORECASE)

# Documentation examples that are allowed: loopback, unspecified, and Docker's in-container addresses
# used in comments. Private ranges in examples should use 192.0.2.0/24 (RFC 5737) instead.
ALLOWED_IPS = {"127.0.0.1", "0.0.0.0"}


def _files(root: Path):
    for path in root.rglob("*"):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        if path.is_file() and path.suffix in TEXT_SUFFIXES and path.stat().st_size < 2_000_000:
            yield path


def scan(root: Path, domain_hashes: set[str] = DEPLOYMENT_DOMAIN_HASHES) -> list[str]:
    hits = []
    for path in _files(root):
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        rel = path.relative_to(root)
        for lineno, line in enumerate(text.splitlines(), 1):
            for match in IPV4_RE.finditer(line):
                try:
                    ip = ipaddress.ip_address(match.group(1))
                except ValueError:
                    continue
                if ip.is_private and not ip.is_loopback and str(ip) not in ALLOWED_IPS:
                    # 192.0.2.0/24 and the other documentation ranges count as private to Python;
                    # they are what examples should use, so they pass. So does 198.18.0.0/15, the
                    # benchmarking range OpenPrintHQ Link gives printers at other sites (B33): no home or
                    # deployment network uses it.
                    if any(
                        ip in ipaddress.ip_network(n)
                        for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "198.18.0.0/15")
                    ):
                        continue
                    hits.append(f"{rel}:{lineno}: private address {ip}")
            for match in HOST_RE.finditer(line):
                labels = match.group(1).lower().split(".")
                domain = ".".join(labels[-2:])
                if hashlib.sha256(domain.encode()).hexdigest() in domain_hashes:
                    hits.append(f"{rel}:{lineno}: a deployment domain")
    return hits


@pytest.mark.req("V1-ENV-02")
def test_the_repository_holds_no_private_addresses_or_deployment_domains():
    assert scan(REPO) == []


@pytest.mark.req("V1-ENV-02")
def test_the_scan_catches_a_planted_address_and_domain(tmp_path):
    # Built from parts, so this file does not trip the scan it tests.
    first, second = ".".join(["10", "20", "30", "40"]), ".".join(["172", "16", "5", "5"])
    (tmp_path / "notes.md").write_text(
        f"server at {first} and {second}\nexample 192.0.2.10 is fine\nsee hub.example-deploy.test\n",
        encoding="utf-8",
    )
    planted = hashlib.sha256(b"example-deploy.test").hexdigest()
    hits = scan(tmp_path, {planted})
    assert hits == [
        f"notes.md:1: private address {first}",
        f"notes.md:1: private address {second}",
        "notes.md:3: a deployment domain",
    ]


CI_FILES = [REPO / ".github" / "workflows" / "ci.yml", *sorted((REPO / "scripts" / "ci").glob("*.sh"))]
FORBIDDEN = {
    "OpenPrintHQ/src": "the shared hub working tree",
    "hub-sync": "the hub's deploy command",
    "/opt/artisan-hub": "the production hub's install folder",
    "ssh ": "a remote shell to another host",
}


@pytest.mark.req("V1-ENV-03")
def test_ci_never_builds_from_deploys_to_or_reads_the_shared_hub_tree_or_production():
    assert len(CI_FILES) >= 5
    for path in CI_FILES:
        text = path.read_text(encoding="utf-8")
        for needle, what in FORBIDDEN.items():
            assert needle not in text, f"{path.name} refers to {what}"


@pytest.mark.req("V1-ENV-03")
def test_the_hub_comes_only_from_its_published_image():
    assert comp.HUB_IMAGE.startswith("ghcr.io/") and "@sha256:" in comp.HUB_IMAGE
    for path in CI_FILES:
        text = path.read_text(encoding="utf-8")
        assert "artisan-hub.git" not in text and "git clone" not in text, f"{path.name} clones a repository"

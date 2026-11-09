import re
import subprocess
import sys
from pathlib import Path

import pytest

MANAGER = Path(__file__).resolve().parents[1] / "manager"
DOCKER_IMPORT = re.compile(r"^\s*(import docker\b|from docker\b)", re.MULTILINE)


@pytest.mark.req("V0-DRV-04")
def test_only_the_real_driver_imports_docker_or_touches_the_socket():
    offenders = []
    for path in sorted(MANAGER.rglob("*.py")):
        relative = path.relative_to(MANAGER).as_posix()
        if relative == "driver/real.py":
            continue
        text = path.read_text(encoding="utf-8")
        if DOCKER_IMPORT.search(text) or "docker.sock" in text or "/var/run/docker" in text:
            offenders.append(relative)
    assert offenders == []
    assert DOCKER_IMPORT.search((MANAGER / "driver" / "real.py").read_text(encoding="utf-8"))


@pytest.mark.req("V0-DRV-04")
def test_starting_the_manager_does_not_load_the_docker_client():
    code = "import sys, manager.main; print('docker' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"

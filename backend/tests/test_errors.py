import re
from pathlib import Path

import pytest

from manager.errors import CatalogueError, InstallerError, catalogue, parse_catalogue
from manager.steps.base import StepResult
from tests.support.samples import GOLDEN

MANAGER = Path(__file__).resolve().parents[1] / "manager"
ENTRY = 'message = "m"\ncheck = ["c"]\ntelemetry = true\n'


@pytest.mark.req("V0-ERR-01")
def test_catalogue_is_a_data_file_with_complete_entries():
    entries = catalogue()
    assert len(entries) >= 10
    for entry in entries.values():
        assert entry.message and entry.check, entry.code


@pytest.mark.req("V0-ERR-01")
@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (f"[codes.A_B]\n{ENTRY}[codes.A_B]\n{ENTRY}", "not valid TOML"),
        ('[codes.ABC]\ncheck = ["c"]\ntelemetry = true\n', "message is required"),
        ('[codes.ABC]\nmessage = "m"\ncheck = []\ntelemetry = true\n', "check must be"),
        ("[codes.abc]\n" + ENTRY, "upper case"),
        ("[codes.ABC]\n" + ENTRY + "surprise = 1\n", "unknown fields"),
        ("", "no \\[codes\\] entries"),
    ],
    ids=["duplicate", "no-message", "empty-check", "lower-case", "unknown-field", "empty"],
)
def test_a_malformed_catalogue_is_rejected(text, problem):
    with pytest.raises(CatalogueError, match=problem):
        parse_catalogue(text)


@pytest.mark.req("V0-ERR-01")
def test_installer_errors_carry_their_catalogue_entry_and_unknown_codes_fail():
    error = InstallerError("PLAN_INVALID", "farm: field required")
    assert error.to_dict()["code"] == "PLAN_INVALID"
    assert error.to_dict()["check"] == list(catalogue()["PLAN_INVALID"].check)
    assert error.to_dict()["detail"] == "farm: field required"
    with pytest.raises(KeyError):
        InstallerError("NO_SUCH_CODE")


@pytest.mark.req("V0-ERR-02")
def test_codes_are_never_removed_or_renamed():
    lines = (GOLDEN / "error_codes.txt").read_text(encoding="utf-8").splitlines()
    snapshot = [line.strip() for line in lines if line.strip() and not line.startswith("#")]
    current = set(catalogue())
    missing = [code for code in snapshot if code not in current]
    assert not missing, f"codes removed or renamed: {missing}; mark them retired instead"
    new = sorted(current - set(snapshot))
    assert not new, f"new codes {new}: append them to tests/golden/error_codes.txt"


@pytest.mark.req("V0-ERR-03")
def test_every_code_referenced_in_the_source_exists():
    pattern = re.compile(r'(?:InstallerError|fail)\(\s*"([A-Z][A-Z0-9_]+)"|\bcode\s*=\s*"([A-Z][A-Z0-9_]+)"')
    referenced = set()
    for path in MANAGER.rglob("*.py"):
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            referenced.add(match.group(1) or match.group(2))
    assert len(referenced) >= 10, "the scan found almost no codes, so the scan itself is broken"
    assert sorted(referenced - set(catalogue())) == []


@pytest.mark.req("V0-ERR-03")
def test_step_results_refuse_unknown_codes():
    with pytest.raises(KeyError):
        StepResult.fail("NOT_A_REAL_CODE")


@pytest.mark.req("V0-ERR-04")
def test_every_entry_declares_whether_it_may_go_to_telemetry():
    assert all(isinstance(entry.telemetry, bool) for entry in catalogue().values())
    with pytest.raises(CatalogueError, match="telemetry must be"):
        parse_catalogue('[codes.ABC]\nmessage = "m"\ncheck = ["c"]\n')
    # Failures around secrets and user input are never sent.
    for code in ("BACKUP_BAD_PASSPHRASE", "SECRET_NOT_FOUND", "CHECK_TOKEN_FORMAT"):
        assert catalogue()[code].telemetry is False

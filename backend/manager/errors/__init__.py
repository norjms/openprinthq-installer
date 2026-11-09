"""The error catalogue.

Every failure the installer reports has a stable code with a plain-language message and a list of things
to check. The catalogue is data (catalogue.toml), not strings in the code, so the same file serves the
user-facing messages now and telemetry later. Codes are never renamed or removed, only added or retired.
"""

import re
import tomllib
from dataclasses import dataclass
from functools import cache
from importlib import resources

CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
_ALLOWED_FIELDS = {"message", "check", "telemetry", "retired"}


@dataclass(frozen=True)
class ErrorEntry:
    code: str
    message: str
    check: tuple[str, ...]
    telemetry: bool
    retired: bool = False


class CatalogueError(ValueError):
    """The catalogue file itself is malformed."""


def parse_catalogue(text: str) -> dict[str, ErrorEntry]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        # A duplicated code is a duplicated TOML table, which the parser rejects here.
        raise CatalogueError(f"the catalogue is not valid TOML: {exc}") from exc
    codes = data.get("codes")
    if not isinstance(codes, dict) or not codes:
        raise CatalogueError("the catalogue has no [codes] entries")
    entries: dict[str, ErrorEntry] = {}
    for code, raw in codes.items():
        if not CODE_RE.match(code):
            raise CatalogueError(f"{code}: codes are upper case letters, digits and underscores")
        if not isinstance(raw, dict):
            raise CatalogueError(f"{code}: each code is a table")
        unknown = set(raw) - _ALLOWED_FIELDS
        if unknown:
            raise CatalogueError(f"{code}: unknown fields {sorted(unknown)}")
        message = raw.get("message")
        if not isinstance(message, str) or not message.strip():
            raise CatalogueError(f"{code}: message is required")
        check = raw.get("check")
        if (
            not isinstance(check, list)
            or not check
            or not all(isinstance(c, str) and c.strip() for c in check)
        ):
            raise CatalogueError(f"{code}: check must be a non-empty list of things to check")
        telemetry = raw.get("telemetry")
        if not isinstance(telemetry, bool):
            raise CatalogueError(f"{code}: telemetry must be true or false")
        retired = raw.get("retired", False)
        if not isinstance(retired, bool):
            raise CatalogueError(f"{code}: retired must be true or false")
        entries[code] = ErrorEntry(
            code=code,
            message=message.strip(),
            check=tuple(c.strip() for c in check),
            telemetry=telemetry,
            retired=retired,
        )
    return entries


def catalogue_text() -> str:
    return resources.files(__name__).joinpath("catalogue.toml").read_text(encoding="utf-8")


@cache
def catalogue() -> dict[str, ErrorEntry]:
    return parse_catalogue(catalogue_text())


def lookup(code: str) -> ErrorEntry:
    try:
        return catalogue()[code]
    except KeyError:
        raise KeyError(f"unknown error code {code!r}; add it to manager/errors/catalogue.toml") from None


class InstallerError(Exception):
    """An error with a catalogue code. Constructing one with an unknown code fails immediately."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.entry = lookup(code)
        self.code = code
        self.detail = detail
        suffix = f" ({detail})" if detail else ""
        super().__init__(f"{code}: {self.entry.message}{suffix}")

    def to_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "message": self.entry.message,
            "check": list(self.entry.check),
            "detail": self.detail,
        }

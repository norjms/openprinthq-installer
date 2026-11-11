"""The secret store.

Secrets live here, never in the plan; the plan holds references of the form ``secret:<id>``. Backups keep
the plan and the secrets as separate layers, with the secrets encrypted by a passphrase (decision 36).
"""

from manager.errors import InstallerError
from manager.plan.models import SECRET_REF_RE


class SecretStore:
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self._values: dict[str, str] = {}
        for ref, value in (values or {}).items():
            self.put(ref, value)

    def put(self, ref: str, value: str) -> str:
        if not SECRET_REF_RE.match(ref):
            raise ValueError(f"{ref!r} is not a secret reference like secret:<id>")
        self._values[ref] = value
        return ref

    def get(self, ref: str) -> str:
        try:
            return self._values[ref]
        except KeyError:
            raise InstallerError("SECRET_NOT_FOUND", ref) from None

    def has(self, ref: str) -> bool:
        return ref in self._values

    def discard(self, ref: str) -> None:
        self._values.pop(ref, None)

    def refs(self) -> list[str]:
        return sorted(self._values)

    def to_dict(self) -> dict[str, str]:
        return dict(sorted(self._values.items()))

    def __len__(self) -> int:
        return len(self._values)

    def __repr__(self) -> str:
        # Never show values, so a stray log line or traceback cannot leak one.
        return f"SecretStore({len(self._values)} secrets)"

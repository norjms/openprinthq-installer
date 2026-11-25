"""OpenPrintHQ Farm's printer catalog (B23): every OrcaSlicer printer model, its manufacturer, command dialect
and connection, which the farm's Add a printer lists.

The catalog is generated in norjms/openprinthq (``farm/db/control-framework/ctl_framework.sql``; before
November 2026 in norjms/openprinthq-farm) and copied
here by ``tools/farm_catalog.py``. It creates its own ``ctl_`` tables when missing and refills their rows in
one transaction, so loading it again is safe. Apply loads it into the farm engine's database, as the farm's
own role so the engine can read what it makes, every time the farm is applied: a new installation has it,
and an update brings a new one.
"""

import re
from collections.abc import Callable
from importlib import resources
from typing import Any

from manager import components as comp
from manager.secrets import SecretStore

FILE = ("farm", "ctl_framework.sql")


def text() -> str:
    return resources.files("manager").joinpath(*FILE).read_text(encoding="utf-8")


def source_commit() -> str:
    """The farm commit this copy came from, from its first line (openprinthq, or openprinthq-farm before)."""
    pattern = r"-- Copied by tools/farm_catalog\.py from norjms/openprinthq(?:-farm)? ([0-9a-f]{40}),"
    m = re.match(pattern, text())
    return m.group(1) if m else ""


def load(connect: Callable[..., Any], secrets: SecretStore) -> None:
    conn = connect(
        host=comp.POSTGRES_HOST, port=5432, user=comp.OPHQ_DB_USER,
        password=secrets.get(comp.OPHQ_DB_PASSWORD), database=comp.OPHQ_ENGINE_DB, timeout=30,
    )  # fmt: skip
    try:
        conn.script(text())
    finally:
        conn.close()

"""A small PostgreSQL client for the database steps (V1-DB-01 to 03).

pg8000 is pure Python, so it compiles cleanly with the rest of the manager and needs no system library.
Its errors are translated into catalogue codes here, so no driver exception reaches a step result. Error
details carry PostgreSQL's own message, which never contains the password.
"""

from typing import Any, Protocol

import pg8000.native
from pg8000 import exceptions as pg_errors

from manager.errors import InstallerError

# PostgreSQL error classes that mean something specific to the user.
AUTH_FAILED = {"28P01", "28000"}
NOT_PRIVILEGED = {"42501"}
NO_DATABASE = {"3D000"}


class Connection(Protocol):
    def run(self, sql: str, **params: Any) -> list[list[Any]] | None: ...

    def script(self, sql: str) -> None: ...

    def close(self) -> None: ...


def _sqlstate(exc: Exception) -> str:
    if exc.args and isinstance(exc.args[0], dict):
        return str(exc.args[0].get("C", ""))
    return ""


def _message(exc: Exception) -> str:
    if exc.args and isinstance(exc.args[0], dict):
        return str(exc.args[0].get("M", "")) or type(exc).__name__
    return str(exc) or type(exc).__name__


def translate(exc: Exception, where: str) -> InstallerError:
    state = _sqlstate(exc)
    if state in AUTH_FAILED:
        return InstallerError("DB_AUTH_FAILED", where)
    if state in NOT_PRIVILEGED:
        return InstallerError("DB_NOT_PRIVILEGED", f"{where}: {_message(exc)}")
    if state in NO_DATABASE:
        return InstallerError("DB_NOT_FOUND", f"{where}: {_message(exc)}")
    if isinstance(exc, pg_errors.DatabaseError):
        return InstallerError("DB_CHECK_FAILED", f"{where}: {_message(exc)}")
    return InstallerError("DB_UNREACHABLE", f"{where}: {_message(exc)}")


class _Wrapped:
    def __init__(self, conn: pg8000.native.Connection, where: str) -> None:
        self._conn = conn
        self._where = where

    def run(self, sql: str, **params: Any) -> list[list[Any]] | None:
        try:
            return self._conn.run(sql, **params)
        except (pg_errors.Error, OSError) as exc:
            raise translate(exc, self._where) from None

    def script(self, sql: str) -> None:
        """Run a whole SQL script, several statements and its own transaction, as one simple query. Statements
        are never split here: a script's strings may hold semicolons (the printer catalog's G-code does)."""
        try:
            self._conn.execute_simple(sql)
        except (pg_errors.Error, OSError) as exc:
            raise translate(exc, self._where) from None

    def close(self) -> None:
        try:
            self._conn.close()
        except (pg_errors.Error, OSError):
            pass


def connect(
    *, host: str, port: int, user: str, password: str, database: str, timeout: float = 10
) -> Connection:
    where = f"{user}@{host}:{port}/{database}"
    try:
        conn = pg8000.native.Connection(
            user=user, host=host, port=int(port), password=password, database=database, timeout=timeout
        )
    except (pg_errors.Error, OSError) as exc:
        # "from None" so the original exception, which holds the connection arguments, is not chained.
        raise translate(exc, where) from None
    return _Wrapped(conn, where)

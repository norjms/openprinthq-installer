"""The hub's database when the user already runs PostgreSQL (decision 12).

Two ways in, both ending with the same check: connect as the hub's own user and write and read a table.

- ``database.adopt`` (V1-DB-02): a privileged credential is used once to create the hub's database, user and
  password. That credential is a ``keep=False`` field, so it is never stored, never in the plan and never
  in a backup.
- ``database.manual`` (V1-DB-03): the user creates the database and user by hand, following the commands
  shown, and gives the installer the result.

Either way the hub's own password goes to the secret store under one reference, and the plan's database
component records only a password-free address.
"""

import re
import secrets as random_secrets
from contextlib import closing
from typing import Any

from manager.components import DATABASE_PASSWORD, POSTGRES_MIN_MAJOR
from manager.errors import InstallerError
from manager.steps.base import Act, Field, StepContext, StepResult, step

IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
DEFAULT_NAME = "artisanhub"
CHECK_TABLE = "artisanhub_install_check"

POSTGRES_DOCS = "https://www.postgresql.org/docs/16/sql-createrole.html"


def _ident(name: str, what: str) -> str:
    if not IDENT_RE.match(name):
        raise InstallerError("DB_NAME_INVALID", f"{what} {name!r}")
    return f'"{name}"'


def _port(text: str) -> int:
    try:
        port = int(text or 5432)
    except ValueError:
        raise InstallerError("DB_NAME_INVALID", f"port {text!r}") from None
    if not 0 < port < 65536:
        raise InstallerError("DB_NAME_INVALID", f"port {text!r}")
    return port


def address(host: str, port: int, user: str, database: str) -> str:
    """The password-free address the plan records."""
    return f"postgresql://{user}@{host}:{port}/{database}"


def check_version(conn: Any) -> None:
    """The server must be PostgreSQL POSTGRES_MIN_MAJOR or newer (B28, round 39): the version the hub is
    built and tested on, the major of the PostgreSQL the installer runs."""
    rows = conn.run("SHOW server_version_num") or []
    try:
        num = int(list(rows[0])[0])
    except (IndexError, TypeError, ValueError):
        return  # a server that does not say is checked by the read and write that follow
    if num // 10000 < POSTGRES_MIN_MAJOR:
        raise InstallerError(
            "DB_VERSION_TOO_OLD", f"PostgreSQL {num // 10000} found; {POSTGRES_MIN_MAJOR} or newer is needed"
        )


def check_read_write(ctx: StepContext, host: str, port: int, user: str, password: str, database: str) -> None:
    """Connect as the hub's user, create a table, write a row, read it back, and drop the table."""
    conn: Any = ctx.pg(host=host, port=port, user=user, password=password, database=database)
    with closing(conn):
        check_version(conn)
        token = random_secrets.token_hex(8)
        conn.run(f"CREATE TABLE IF NOT EXISTS {CHECK_TABLE} (token text NOT NULL)")
        conn.run(f"INSERT INTO {CHECK_TABLE} (token) VALUES (:token)", token=token)
        rows = conn.run(f"SELECT token FROM {CHECK_TABLE} WHERE token = :token", token=token) or []
        conn.run(f"DROP TABLE {CHECK_TABLE}")
    if [list(r) for r in rows] != [[token]]:
        raise InstallerError("DB_CHECK_FAILED", "the row written was not read back")


def _fail(exc: InstallerError) -> StepResult:
    return StepResult.fail(exc.code, exc.detail)


@step(
    id="database.adopt",
    title="Set up the hub's database on your PostgreSQL",
    explain=(
        "The installer creates a database and a user for the hub on the PostgreSQL server you already run. "
        "It needs an administrator login for that, once. The administrator password is used for this "
        "step only: it is not saved, not written into the plan and not included in backups. The hub gets "
        "its own user with a new password that only it knows."
    ),
    act=Act(link=POSTGRES_DOCS, link_label="PostgreSQL documentation on roles"),
    collect=(
        Field(
            name="host", label="Server address", help="The host name or IP address of the PostgreSQL server."
        ),
        Field(name="port", label="Port", required=False, default="5432"),
        Field(
            name="admin_user",
            label="Administrator user",
            help="A user allowed to create databases and roles, often postgres.",
        ),
        Field(name="admin_password", label="Administrator password", kind="secret", keep=False),
        Field(name="database", label="Database name for the hub", required=False, default=DEFAULT_NAME),
        Field(name="user", label="User name for the hub", required=False, default=DEFAULT_NAME),
    ),
    verify_description=(
        "Signs in as the administrator, creates the hub's user and database if they do not exist, then signs "
        "in as the hub's user and writes and reads a table. The administrator password is then discarded."
    ),
    deferrable=False,
)
def adopt(ctx: StepContext, values: dict[str, str]) -> StepResult:
    try:
        host, port = values["host"].strip(), _port(values["port"])
        db_name, user = values["database"].strip(), values["user"].strip()
        db_ident, user_ident = _ident(db_name, "database"), _ident(user, "user")
        password = ctx.secrets.get(DATABASE_PASSWORD) if ctx.secrets.has(DATABASE_PASSWORD) else None
        password = password or random_secrets.token_urlsafe(32)
        admin: Any = ctx.pg(
            host=host,
            port=port,
            user=values["admin_user"].strip(),
            password=values["admin_password"],
            database="postgres",
        )
        with closing(admin):
            # token_urlsafe gives only letters, digits, - and _, so the literal below cannot break out of
            # its quotes. Role statements take no bind parameters, which is why it is a literal at all.
            literal = f"'{password}'"
            exists = admin.run("SELECT 1 FROM pg_roles WHERE rolname = :name", name=user)
            verb = "ALTER" if exists else "CREATE"
            admin.run(f"{verb} ROLE {user_ident} WITH LOGIN PASSWORD {literal}")
            if not admin.run("SELECT 1 FROM pg_database WHERE datname = :name", name=db_name):
                admin.run(f"CREATE DATABASE {db_ident} OWNER {user_ident}")
        check_read_write(ctx, host, port, user, password, db_name)
    except InstallerError as exc:
        return _fail(exc)
    ctx.secrets.put(DATABASE_PASSWORD, password)
    return StepResult.passed(
        detail=address(host, port, user, db_name), url=address(host, port, user, db_name)
    )


MANUAL_SQL = (
    "CREATE ROLE artisanhub WITH LOGIN PASSWORD 'choose-a-long-password';\n"
    "CREATE DATABASE artisanhub OWNER artisanhub;"
)


@step(
    id="database.manual",
    title="Create the hub's database by hand",
    explain=(
        "If you would rather not give the installer an administrator login, create the database and user "
        "yourself, signed in to your PostgreSQL server as an administrator (for example with psql):\n\n"
        f"{MANUAL_SQL}\n\n"
        "Use your own password. Then give the installer the details below."
    ),
    act=Act(link=POSTGRES_DOCS, link_label="PostgreSQL documentation on roles"),
    collect=(
        Field(name="host", label="Server address"),
        Field(name="port", label="Port", required=False, default="5432"),
        Field(name="database", label="Database name", required=False, default=DEFAULT_NAME),
        Field(name="user", label="User name", required=False, default=DEFAULT_NAME),
        Field(name="password", label="Password", kind="secret", keep=False),
    ),
    verify_description="Signs in as that user and writes and reads a table.",
    deferrable=False,
)
def manual(ctx: StepContext, values: dict[str, str]) -> StepResult:
    try:
        host, port = values["host"].strip(), _port(values["port"])
        db_name, user = values["database"].strip(), values["user"].strip()
        _ident(db_name, "database"), _ident(user, "user")
        check_read_write(ctx, host, port, user, values["password"], db_name)
    except InstallerError as exc:
        return _fail(exc)
    # Stored only once it is known to work.
    ctx.secrets.put(DATABASE_PASSWORD, values["password"])
    return StepResult.passed(
        detail=address(host, port, user, db_name), url=address(host, port, user, db_name)
    )

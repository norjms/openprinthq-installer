"""Apply, step by step, with a journal (V1-MGR-05).

The engine makes Docker match a plan. The runner puts that in order for a real install: secrets, images,
the database, Spoolman, the hub, the hub's first setup, then the connections. Each phase is recorded in the
apply journal as it starts and finishes. If the manager restarts partway, the next run skips every phase
already done and carries on from the first that is not, so finished work is never repeated, and the one
thing that cannot be repeated, the hub's one-time setup, is never attempted twice.

A changed plan starts a fresh journal. Each phase is also safe to run again on its own, so a phase that
was cut off in the middle simply runs again.
"""

import hashlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from manager import components as comp
from manager.apply.engine import apply_plan, desired_stack, network_name
from manager.driver.base import COMPONENT_LABEL, INSTALL_LABEL, Driver
from manager.errors import InstallerError
from manager.hubclient import HubClient
from manager.plan import Mode, Plan, dump_plan
from manager.secrets import SecretStore

log = logging.getLogger("manager.apply")

PHASES: tuple[tuple[str, str], ...] = (
    ("secrets", "Generate passwords and keys"),
    ("images", "Download the components"),
    ("network", "Create the private network"),
    ("database", "Start the database"),
    ("spoolman", "Start Spoolman"),
    ("hub", "Start the hub and wait for it to be ready"),
    ("hub_setup", "Set up the hub: workspace, print farm and installer key"),
    ("connections", "Connect the hub to the other components"),
)


def plan_digest(plan: Plan) -> str:
    return hashlib.sha256(dump_plan(plan).encode()).hexdigest()[:16]


def new_journal(plan: Plan) -> dict[str, Any]:
    return {
        "plan_digest": plan_digest(plan),
        "state": "pending",
        "phases": [{"id": pid, "title": title, "status": "pending"} for pid, title in PHASES],
    }


@dataclass
class ApplyEnv:
    driver: Driver
    secrets: SecretStore
    save_secrets: Callable[[SecretStore], None]
    save_journal: Callable[[dict[str, Any]], None]
    hub: HubClient = field(default_factory=lambda: HubClient(comp.hub_url()))
    # The manager's own container, joined to the stack network so it can reach the hub and the database.
    self_container: str | None = None
    pg: Callable[..., Any] | None = None
    http_get: Callable[[str], int] | None = None
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    wait_seconds: float = 180
    poll_seconds: float = 2


def _now(env: ApplyEnv) -> str:
    return env.clock().isoformat()


def _wait(env: ApplyEnv, what: str, check: Callable[[], None]) -> None:
    """Retry ``check`` until it stops raising, or fail with SERVICE_NOT_READY carrying the last reason."""
    deadline = env.wait_seconds
    waited = 0.0
    while True:
        try:
            check()
            return
        except InstallerError as exc:
            if waited >= deadline:
                raise InstallerError("SERVICE_NOT_READY", f"{what}: {exc.code} {exc.detail}") from None
        env.sleep(env.poll_seconds)
        waited += env.poll_seconds


def _http_status(url: str) -> int:
    import httpx

    try:
        with httpx.Client(timeout=5) as client:
            return client.get(url).status_code
    except httpx.HTTPError:
        return 0


def _mode(plan: Plan, name: str) -> Mode | None:
    component = plan.components.get(name)
    return component.mode if component else None


# Phases. Each takes the plan and the environment and is safe to run more than once.


def _secrets(plan: Plan, env: ApplyEnv) -> None:
    if comp.ensure_generated_secrets(plan, env.secrets):
        env.save_secrets(env.secrets)


def _images(plan: Plan, env: ApplyEnv) -> None:
    for image in sorted({c.image for c in desired_stack(plan, comp.CATALOGUE, env.secrets).containers}):
        if not env.driver.image_present(image):
            env.driver.pull(image)


def _network(plan: Plan, env: ApplyEnv) -> None:
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset())
    # A component that was managed and is now connected or skipped loses its containers here. Its
    # volumes are data and stay until an explicit teardown removes them.
    managed = set(plan.managed())
    for container in env.driver.list_containers({INSTALL_LABEL: plan.install_id}):
        component = container.labels.get(COMPONENT_LABEL)
        if component and component not in managed:
            env.driver.remove(container.name)
    join_network(plan, env)


def join_network(plan: Plan, env: ApplyEnv) -> None:
    if not env.self_container:
        return
    me = env.driver.inspect(env.self_container)
    network = network_name(plan)
    if me is not None and network not in me.networks:
        env.driver.connect(network, env.self_container)


def _database(plan: Plan, env: ApplyEnv) -> None:
    mode = _mode(plan, "database")
    if mode is Mode.MANAGED:
        apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"database"}))
        host, port, user, database = comp.POSTGRES_HOST, 5432, comp.MANAGED_DB_USER, comp.MANAGED_DB_NAME
    else:
        from urllib.parse import urlsplit

        parts = urlsplit(plan.components["database"].url or "")
        host, port = parts.hostname or "", parts.port or 5432
        user, database = parts.username or "", parts.path.lstrip("/")
    password = env.secrets.get(comp.DATABASE_PASSWORD)
    connect = env.pg
    if connect is None:
        from manager.pg import connect

    def ready() -> None:
        conn = connect(host=host, port=port, user=user, password=password, database=database, timeout=5)
        try:
            conn.run("SELECT 1")
        finally:
            conn.close()

    _wait(env, "database", ready)


def _spoolman(plan: Plan, env: ApplyEnv) -> None:
    if _mode(plan, "spoolman") is not Mode.MANAGED:
        return
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"spoolman"}))
    get = env.http_get or _http_status
    url = f"{comp.spoolman_url(plan)}/api/v1/info"

    def ready() -> None:
        status = get(url)
        if status != 200:
            raise InstallerError("SPOOL_UNREACHABLE", f"{url} answered {status}")

    _wait(env, "Spoolman", ready)


def _hub(plan: Plan, env: ApplyEnv) -> None:
    apply_plan(plan, env.driver, comp.CATALOGUE, env.secrets, scope=frozenset({"hub"}))
    _wait(env, "hub", lambda: env.hub.health())


def _hub_setup(plan: Plan, env: ApplyEnv) -> None:
    status = env.hub.setup_status()
    if status.complete:
        if status.farm and status.farm != plan.farm.value:
            raise InstallerError(
                "FARM_LOCKED", f"the hub runs {status.farm}; the plan says {plan.farm.value}"
            )
        if not env.secrets.has(comp.HUB_API_KEY):
            raise InstallerError("HUB_SETUP_KEY_LOST")
        return
    result = env.hub.initialize(
        env.secrets.get(comp.HUB_SETUP_TOKEN), plan.farm.value, plan.workspace_name or "My workshop"
    )
    # Saved before anything else happens: the hub shows this key once.
    env.secrets.put(comp.HUB_API_KEY, result.api_key)
    env.save_secrets(env.secrets)


def _connections(plan: Plan, env: ApplyEnv) -> None:
    url = comp.spoolman_url(plan)
    if url is None:
        return
    key = env.secrets.get(comp.HUB_API_KEY)
    env.hub.set_connection(key, "spoolman", {"url": url})

    def passes() -> None:
        ok, message = env.hub.test_connection(key, "spoolman")
        if not ok:
            raise InstallerError("HUB_CONNECTION_TEST_FAILED", f"spoolman: {message}")

    _wait(env, "Spoolman connection test", passes)


RUNNERS: dict[str, Callable[[Plan, ApplyEnv], None]] = {
    "secrets": _secrets,
    "images": _images,
    "network": _network,
    "database": _database,
    "spoolman": _spoolman,
    "hub": _hub,
    "hub_setup": _hub_setup,
    "connections": _connections,
}


def check_applicable(plan: Plan) -> None:
    if _mode(plan, "hub") is not Mode.MANAGED:
        raise InstallerError("PLAN_INVALID", "the hub is always installed by the installer")
    if _mode(plan, "database") not in (Mode.MANAGED, Mode.CONNECT):
        raise InstallerError("COMPONENT_NOT_SKIPPABLE", "database")
    for name in plan.managed():
        if name not in comp.CATALOGUE:
            raise InstallerError("APPLY_UNKNOWN_COMPONENT", name)


def run_apply(plan: Plan, env: ApplyEnv, journal: dict[str, Any] | None) -> dict[str, Any]:
    """Run, or resume, an apply. Returns the final journal; raises nothing a user could see uncatalogued."""
    check_applicable(plan)
    if journal is None or journal.get("plan_digest") != plan_digest(plan):
        journal = new_journal(plan)
    journal["state"] = "running"
    journal.pop("error", None)
    env.save_journal(journal)
    if any(p["status"] == "done" for p in journal["phases"]):
        # Resuming. The manager may be a new container, so it rejoins the stack network first.
        join_network(plan, env)
    for phase in journal["phases"]:
        if phase["status"] == "done":
            continue
        phase.update(status="running", started=_now(env))
        phase.pop("error", None)
        env.save_journal(journal)
        log.info("apply %s: %s", plan.install_id, phase["id"])
        try:
            RUNNERS[phase["id"]](plan, env)
        except Exception as raw:  # noqa: BLE001 - anything uncatalogued is wrapped, never shown raw
            exc = (
                raw
                if isinstance(raw, InstallerError)
                else InstallerError("APPLY_INTERNAL_ERROR", type(raw).__name__)
            )
            if not isinstance(raw, InstallerError):
                # Only the type: an exception's message could quote a value, and logs never hold secrets.
                log.error("apply %s: %s raised %s", plan.install_id, phase["id"], type(raw).__name__)
            phase.update(status="failed", finished=_now(env), error=exc.to_dict())
            journal.update(state="failed", error=exc.to_dict())
            env.save_journal(journal)
            log.warning("apply %s: %s failed with %s", plan.install_id, phase["id"], exc.code)
            return journal
        phase.update(status="done", finished=_now(env))
        env.save_journal(journal)
    journal["state"] = "done"
    env.save_journal(journal)
    return journal

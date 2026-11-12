"""Updates for the store the installer runs (V2-UPD-01 to V2-UPD-03, decisions 24 and 25).

WordPress, and the plugins the installer installed (WooCommerce), are checked for updates. Minor and
security releases apply on their own, at night after the backup; major ones wait on the summary for the
owner. Before any update the store's database and files are snapshotted into a volume of their own; an update
that fails, or leaves the shop's home page not answering, is rolled back to that snapshot at once, and the
summary offers a one-click rollback to the last snapshot.

A release is major when its first two numbers change: WordPress 6.9 to 7.0, WooCommerce 11.2 to 11.3. While
a major release waits, the newest release of the branch installed still applies on its own: WooCommerce 11.2.2
goes to 11.2.5 while 11.3.0 waits. A store the installer did not install is never touched (decision 25).
"""

from dataclasses import asdict, dataclass
from typing import Any

from manager import components as comp
from manager import store
from manager.errors import InstallerError
from manager.plan import Mode, Plan

# The plugins the installer installed, and so keeps up to date. The owner's own plugins are theirs.
PLUGINS = ("woocommerce",)
KEEP_SNAPSHOTS = 2
SCRIPT = store._data("updates.sh")  # noqa: SLF001


@dataclass(frozen=True)
class Update:
    what: str  # "wordpress" or a plugin's name
    current: str
    to: str
    major: bool


def is_major(current: str, to: str) -> bool:
    def head(version: str) -> tuple[str, ...]:
        parts = version.split(".")
        return tuple((parts + ["0", "0"])[:2])

    return head(current) != head(to)


def managed(plan: Plan | None) -> Plan:
    if plan is None or comp.store_mode(plan) is not Mode.MANAGED:
        raise InstallerError("STORE_NOT_MANAGED", "the installer updates only a store it installed")
    return plan


def _env(plan: Plan, secrets: Any, action: str, **extra: str) -> dict[str, str]:
    return {
        "WORDPRESS_DB_PASSWORD": secrets.get(comp.STORE_DB_PASSWORD),
        "AHI_DO": action,
        "AHI_PLUGINS": "|".join(PLUGINS),
        "AHI_KEEP": str(KEEP_SNAPSHOTS),
        **extra,
    }


def _run(cli: store.WpCli, plan: Plan, secrets: Any, action: str, code: str, **extra: str) -> list[str]:
    result = cli(SCRIPT, _env(plan, secrets, action, **extra))
    if result.code != 0:
        raise InstallerError(code, store._last_lines(result.output))  # noqa: SLF001
    return result.output.splitlines()


def check(plan: Plan, cli: store.WpCli, secrets: Any) -> list[Update]:
    lines = _run(cli, managed(plan), secrets, "check", "STORE_UPDATE_CHECK_FAILED")
    core = next((line.split(" ", 1)[1].strip() for line in lines if line.startswith("AHI-CORE ")), "")
    found: list[Update] = []
    core_updates = [line.split(" ", 1)[1].split(",") for line in lines if line.startswith("AHI-CORE-UPDATE ")]
    if core and core_updates:
        # The newest release WP-CLI offers: the minor one for this branch when there is one, else the major.
        minors = [v for v, kind in core_updates if kind.strip() == "minor"]
        to = minors[0] if minors else core_updates[0][0]
        found.append(Update("wordpress", core, to.strip(), is_major(core, to.strip())))
    branch = dict(
        (line.split(" ", 1)[1].split(",", 1) + [""])[:2]
        for line in lines
        if line.startswith("AHI-PLUGIN-BRANCH ")
    )
    for line in lines:
        if line.startswith("AHI-PLUGIN "):
            name, current, newer = (line.split(" ", 1)[1].split(",") + ["", ""])[:3]
            current, newer = current.strip(), newer.strip()
            patch = branch.get(name, "").strip()
            if (
                newer
                and is_major(current, newer)
                and patch
                and patch != current
                and not is_major(current, patch)
            ):
                # The branch's own newest release, offered beside the major one that waits.
                found.append(Update(name, current, patch, False))
            if newer:
                found.append(Update(name, current, newer, is_major(current, newer)))
    return found


def snapshot(plan: Plan, cli: store.WpCli, secrets: Any, name: str) -> str:
    _run(cli, managed(plan), secrets, "snapshot", "STORE_SNAPSHOT_FAILED", AHI_SNAP=name)
    return name


def apply(plan: Plan, cli: store.WpCli, secrets: Any, updates: list[Update]) -> None:
    """Applies the updates; raises STORE_UPDATE_FAILED when WordPress does not come back whole."""
    core = next((u.to for u in updates if u.what == "wordpress"), "")
    plugins = " ".join(f"{u.what}={u.to}" for u in updates if u.what != "wordpress")
    lines = _run(
        cli, managed(plan), secrets, "update", "STORE_UPDATE_FAILED", AHI_CORE_TO=core, AHI_PLUGIN_TO=plugins
    )
    home = next((line.split(" ", 1)[1].strip() for line in lines if line.startswith("AHI-HOME ")), "")
    if "AHI-UPDATED" not in lines or home not in ("200", "301", "302"):
        raise InstallerError("STORE_UPDATE_FAILED", f"the shop's home page answered {home or 'nothing'}")


def rollback(plan: Plan, cli: store.WpCli, secrets: Any, name: str) -> None:
    _run(cli, managed(plan), secrets, "rollback", "STORE_ROLLBACK_FAILED", AHI_SNAP=name)


def run(
    plan: Plan,
    cli: store.WpCli,
    secrets: Any,
    snapshot_name: str,
    include_major: bool = False,
) -> dict[str, Any]:
    """Check, then apply what is due: minor ones always, major ones only when the owner asks. A failed update
    is rolled back to the snapshot taken just before it. Returns what happened, for the summary."""
    available = check(plan, cli, secrets)
    due = [u for u in available if include_major or not u.major]
    # Taking a major release makes its branch's patch beside it needless.
    majors = {u.what for u in due if u.major}
    due = [u for u in due if u.major or u.what not in majors]
    held = [u for u in available if u.major and not include_major]
    outcome: dict[str, Any] = {
        "available": [asdict(u) for u in available],
        "held": [asdict(u) for u in held],
        "applied": [],
    }
    if not due:
        outcome["state"] = "up_to_date" if not available else "held"
        return outcome
    snapshot(plan, cli, secrets, snapshot_name)
    outcome["snapshot"] = snapshot_name
    try:
        apply(plan, cli, secrets, due)
    except InstallerError as exc:
        rollback(plan, cli, secrets, snapshot_name)
        outcome.update(state="rolled_back", error=exc.to_dict(), tried=[asdict(u) for u in due])
        return outcome
    outcome.update(state="updated", applied=[asdict(u) for u in due])
    return outcome

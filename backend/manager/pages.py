"""The pages the proxy shows when the hub does not answer (retheme, V2-LOOK-02 and V2-LOOK-03).

Both are plain files in Caddy's config volume, served by Caddy itself from the Caddyfile the installer writes
(manager.caddy), so they show even when nothing behind the proxy is running:

- `error.html`, for 502, 503 and 504 from the hub's name: the hub is not answering. A Caddy template, so it
  can say which status, which name and when. For a name used only at home it links to the installer on the
  same machine; away from home the installer is never reachable (decision 74), so it says where to open it.
- `starting.html`, while an apply runs on an installation whose proxy is already up (an update or a
  change): which parts are ready, starting or waiting, refreshing on its own. The manager writes it as the
  apply moves and removes it when the apply ends, so the error page shows again if something stays down.
"""

import base64
import html
import logging
from collections.abc import Callable
from typing import Any

from manager import components as comp
from manager.config import DEFAULT_PORT
from manager.look import BRAND, WARNING, document
from manager.plan import Mode, Plan

log = logging.getLogger(__name__)

ERROR_PAGE = "error.html"
STARTING_PAGE = "starting.html"
# How often the starting page reloads, in seconds.
REFRESH_SECONDS = 5

_CENTRED = """
main { min-height: 100vh; display: grid; place-items: center; padding: 24px; }
.wrap { width: min(520px, 100%); display: flex; flex-direction: column; gap: 18px; }
.wrap .brand { justify-content: center; }
.rows { display: flex; flex-direction: column; gap: 10px; }
"""


def error_page() -> str:
    """The proxy's page for 502, 503 and 504, as a Caddy template. Caddy fills in the status, the name, the
    time and, for a name used at home, the installer's address (the `ahi_installer` variable)."""
    body = f"""<main>
<div class="wrap">
{BRAND}
<section class="card" aria-labelledby="title">
<span class="tile attention">{WARNING}</span>
<h1 class="title" id="title" style="font-size:28px">The hub is not answering</h1>
<p class="sec">The proxy reached this machine, but ArtisanHub did not reply. It may be restarting. If it keeps
happening, open the installer on this machine and check the install.</p>
<div class="actions"><a class="btn" href="">Try again</a>{{{{with placeholder "http.vars.ahi_installer"}}}}<a
class="btn secondary" href="{{{{.}}}}">Open the installer</a>{{{{end}}}}</div>
{{{{if not (placeholder "http.vars.ahi_installer")}}}}<p class="muted">The installer is at port
{DEFAULT_PORT} of
this machine, from your home network.</p>{{{{end}}}}
<p class="muted" style="font-family:var(--font-mono)">{{{{placeholder "http.error.status_code"}}}},
{{{{.Host}}}},
{{{{now | date "15:04 MST"}}}}</p>
</section>
</div>
</main>"""
    return document("The hub is not answering", body, _CENTRED)


# What the starting page lists, and the apply phases each one waits on.
_PARTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Database", ("database",)),
    ("Sign-in", ("auth", "auth_config")),
    ("Hub", ("hub", "hub_setup")),
    ("Farm", ("openprinthq",)),
)

_CHIPS = {"ready": ("ok", "Ready"), "starting": ("live", "Starting"), "waiting": ("", "Waiting")}


def parts(plan: Plan, journal: dict[str, Any]) -> list[tuple[str, str]]:
    """(part, state) for each part this installation has: ready, starting or waiting."""
    status = {p.get("id"): p.get("status") for p in journal.get("phases", [])}
    out = []
    for name, phases in _PARTS:
        if name == "Farm" and comp.ophq_mode(plan) is not Mode.MANAGED:
            continue
        states = [status.get(p, "pending") for p in phases]
        if all(s == "done" for s in states):
            out.append((name, "ready"))
        elif any(s in ("running", "failed") for s in states) or "done" in states:
            out.append((name, "starting"))
        else:
            out.append((name, "waiting"))
    return out


def progress(journal: dict[str, Any]) -> int:
    phases = journal.get("phases", [])
    done = sum(1 for p in phases if p.get("status") == "done")
    return round(100 * done / len(phases)) if phases else 0


def starting_page(plan: Plan, journal: dict[str, Any]) -> str:
    rows = "\n".join(
        f'<div class="panel"><span>{html.escape(name)}</span>'
        f'<span class="chip {_CHIPS[state][0]}">{_CHIPS[state][1]}</span></div>'
        for name, state in parts(plan, journal)
    )
    percent = progress(journal)
    body = f"""<main>
<div class="wrap" style="width:min(480px,100%)">
{BRAND}
<section class="card" aria-labelledby="title">
<h1 class="title" id="title" style="font-size:28px">Starting up</h1>
<p class="sec">ArtisanHub is starting after an update or a change. This page refreshes on its own.</p>
<div class="bar" role="progressbar" aria-label="Starting up" aria-valuemin="0" aria-valuemax="100"
aria-valuenow="{percent}"><span style="width:{percent}%"></span></div>
<div class="rows">
{rows}
</div>
</section>
</div>
</main>"""
    head = f'<meta http-equiv="refresh" content="{REFRESH_SECONDS}">\n'
    return document("Starting up", body, _CENTRED, head)


def write_command(content: str) -> tuple[str, ...]:
    """Writes the starting page into the proxy's config volume at /seed, leaving every other file there.
    It is written beside the page and moved over it, so Caddy never reads half a page."""
    data = base64.b64encode(content.encode()).decode()
    tmp = f"/seed/.{STARTING_PAGE}.tmp"
    return ("sh", "-c", f"set -e && echo {data} | base64 -d > {tmp} && mv {tmp} /seed/{STARTING_PAGE}")


def clear_command() -> tuple[str, ...]:
    return ("sh", "-c", f"rm -f /seed/{STARTING_PAGE} /seed/.{STARTING_PAGE}.tmp")


def proxy_running(plan: Plan, driver: Any) -> bool:
    if comp.proxy_mode(plan) is not Mode.MANAGED:
        return False
    state = driver.inspect(f"ahi-{plan.install_id}-proxy-{comp.CADDY_HOST}")
    return bool(state and state.running)


def announcing(plan: Plan, env: Any) -> Callable[[dict[str, Any]], None]:
    """Wraps ``env.save_journal`` so the starting page follows the apply, when the proxy was already up as
    the apply began. The page is written only when a part changes state, and removed once the apply has
    ended. Nothing here can fail an apply: a page that cannot be written is logged and left."""
    save = env.save_journal
    if not proxy_running(plan, env.driver):
        return save
    from manager.apply.runner import seed_volume

    last: dict[str, Any] = {"shown": None}

    def put(command: tuple[str, ...]) -> None:
        try:
            seed_volume(plan, env, "proxy-config", "/seed", command)
        except Exception as exc:  # noqa: BLE001 - the page is a courtesy; the apply goes on
            log.warning("starting page for %s not written: %s", plan.install_id, type(exc).__name__)

    def saved(journal: dict[str, Any]) -> None:
        save(journal)
        if journal.get("state") == "running":
            shown = (tuple(parts(plan, journal)), progress(journal) // 10)
            if shown != last["shown"]:
                last["shown"] = shown
                put(write_command(starting_page(plan, journal)))
        elif last["shown"] is not None:
            last["shown"] = None
            put(clear_command())

    return saved

"""The gate: the manager's second port, where the proxy asks for a person's OrcaSlicer desktop (V2-ORCA-09).

It listens only on the manager's address on the gate network, which nothing but the proxy shares with it
(manager.desktops says why that makes the login it is given Authelia's). Every call answers for the login in
``Remote-User`` alone, checked again in LLDAP, and does one of: show the "Starting your desktop" page, start
or describe that person's desktop, stop it (or, for an owner, anyone's), or, for an owner, list and remove
people's desktop files (V2-ORCA-10). Calls that change something need the ``X-AHI-Desktop`` header, which a
page on another site cannot send without asking first, and are refused from another site.
"""

import html
import logging
import secrets as random_secrets
import threading
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from manager.errors import InstallerError
from manager.look import BRAND, WARNING, document

log = logging.getLogger("manager.desktop_gate")

HEADER = "x-ahi-desktop"
STATUS = {
    "ORCASLICER_DESKTOP_NOT_ALLOWED": 403,
    "ORCASLICER_DESKTOP_NOT_PER_PERSON": 404,
    "ORCASLICER_DESKTOP_NOT_FOUND": 404,
    "AUTH_NOT_FROM_SCREENS": 403,
}
POLL_MS = 2000

_CSS = """
main { min-height: 100vh; display: grid; place-items: center; padding: 24px; }
.wrap { width: min(520px, 100%); display: flex; flex-direction: column; gap: 18px; }
.wrap .brand { justify-content: center; }
.rows { display: flex; flex-direction: column; gap: 10px; }
.bar.moving > span { width: 40%; animation: slide 1.4s ease-in-out infinite; }
@keyframes slide { from { transform: translateX(-100%); } to { transform: translateX(250%); } }
@media (prefers-reduced-motion: reduce) { .bar.moving > span { animation: none; width: 100%; opacity: .5; } }
[hidden] { display: none !important; }
.panel .btn { height: 30px; padding: 0 12px; margin-left: 8px; }
"""

_SCRIPT = """
const base = %(base)s;
const ask = (path, method) => fetch(base + path, {method: method || 'GET', credentials: 'same-origin',
  headers: {'X-AHI-Desktop': '1', 'Accept': 'application/json'}});
const show = (id) => { for (const s of document.querySelectorAll('[data-state]')) s.hidden = s.id !== id; };
let started = false;
async function step() {
  let body;
  try {
    const r = await ask(started ? '/status' : '/start', started ? 'GET' : 'POST');
    started = true;
    body = await r.json();
    if (!r.ok) {
      document.getElementById('why').textContent = body.error ? body.error.message : '';
      show('refused');
      return;
    }
  } catch (e) { setTimeout(step, %(poll)d); return; }
  if (body.state === 'ready') { location.reload(); return; }
  if (body.state === 'busy') { busy(body); return; }
  if (body.state === 'stopped') started = false;
  show('starting');
  setTimeout(step, %(poll)d);
}
function busy(body) {
  const rows = document.getElementById('people');
  rows.replaceChildren();
  for (const p of body.running || []) {
    const row = document.createElement('div'); row.className = 'panel';
    const name = document.createElement('span'); name.textContent = p.name; row.append(name);
    const chip = document.createElement('span'); chip.className = 'chip';
    chip.textContent = p.idle_minutes > 0 ? 'Idle ' + p.idle_minutes + ' min' : 'In use'; row.append(chip);
    if (body.owner) {
      const b = document.createElement('button'); b.className = 'btn secondary'; b.type = 'button';
      b.textContent = 'Stop'; b.setAttribute('aria-label', 'Stop the desktop of ' + p.name);
      b.onclick = async () => { b.disabled = true; await ask('/stop/' + encodeURIComponent(p.person), 'POST');
        started = false; step(); };
      row.append(b);
    }
    rows.append(row);
  }
  document.getElementById('owner-note').hidden = !body.owner;
  show('busy');
}
document.getElementById('again').onclick = () => { started = false; show('starting'); step(); };
step();
"""


def page(nonce: str, app: Any = None) -> str:
    """The starting page, for OrcaSlicer or another desktop app (manager.desktop_apps)."""
    from html import escape

    from manager.desktop_apps import CATALOG

    app = app or CATALOG["orcaslicer"]
    title = escape(app.title)
    base = app.gate_path
    script = _SCRIPT % {"base": f'"{base}"', "poll": POLL_MS}
    body = f"""<main>
<div class="wrap">
{BRAND}
<section class="card" id="starting" data-state aria-labelledby="t-start" aria-live="polite">
<h1 class="title" id="t-start" style="font-size:28px">Starting your desktop</h1>
<p class="sec">{title} is starting for you. The first start takes about 20 seconds; this page opens it
when it is ready.</p>
<div class="bar moving" role="progressbar" aria-label="Starting your desktop"><span></span></div>
<p class="muted">Your desktop keeps your printers, filaments and files between visits. When you leave it, it
is parked as it is and wakes when you come back; it stops a day after you last used it.</p>
</section>
<section class="card" id="busy" data-state hidden aria-labelledby="t-busy">
<span class="tile attention">{WARNING}</span>
<h1 class="title" id="t-busy" style="font-size:28px">All desktops are in use</h1>
<p class="sec">This machine runs this many desktops at once. A desktop nobody is using is parked and
leaves room; one in use stops when its person is done, or they can ask the hub's owner to stop it.</p>
<div class="rows" id="people"></div>
<p class="muted" id="owner-note" hidden>As the hub's owner, you can stop a desktop to make room. Its person
keeps their files; anything not saved in {title} is lost.</p>
<div class="actions"><button class="btn" type="button" id="again">Try again</button></div>
</section>
<section class="card" id="refused" data-state hidden aria-labelledby="t-refused">
<span class="tile attention">{WARNING}</span>
<h1 class="title" id="t-refused" style="font-size:28px">Your desktop could not start</h1>
<p class="sec" id="why"></p>
<p class="muted">Ask the hub's owner to check {title} in the browser on People.</p>
</section>
</div>
</main>
<script nonce="{nonce}">{script}</script>"""
    return document("Starting your desktop", body, _CSS)


def _login(request: Request) -> str:
    return request.headers.get("remote-user", "")


def _changing(request: Request) -> None:
    """A call that changes something: from this site's own pages only."""
    site = request.headers.get("sec-fetch-site")
    if request.headers.get(HEADER) != "1" or (site is not None and site not in ("same-origin", "none")):
        raise InstallerError("AUTH_NOT_FROM_SCREENS", request.url.path)


def create_gate_app(desktops: Any) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    # Each app's desktops have a gate of their own, under that app's path.
    desktop = desktops.app
    base = desktop.gate_path

    @app.exception_handler(InstallerError)
    async def refused(request: Request, exc: InstallerError) -> JSONResponse:
        return JSONResponse(status_code=STATUS.get(exc.code, 400), content={"error": exc.to_dict()})

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> JSONResponse:
        log.error("gate %s %s raised %s", request.method, request.url.path, type(exc).__name__)
        error = InstallerError("APPLY_INTERNAL_ERROR", type(exc).__name__)
        return JSONResponse(status_code=500, content={"error": error.to_dict()})

    @app.middleware("http")
    async def headers(request: Request, call_next: Any) -> Response:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        return response

    @app.get(f"{base}/status")
    def status(request: Request) -> dict[str, Any]:
        return desktops.status(_login(request))

    @app.post(f"{base}/start")
    def start(request: Request) -> dict[str, Any]:
        _changing(request)
        return desktops.start(_login(request))

    @app.post(base + "/stop/{uid}")
    def stop(uid: str, request: Request) -> dict[str, Any]:
        _changing(request)
        return desktops.stop(uid, by=_login(request))

    @app.get(f"{base}/homes")
    def list_homes(request: Request) -> list[dict[str, Any]]:
        return desktops.list_homes(_login(request))

    @app.delete(base + "/homes/{uid}")
    def remove_home(uid: str, request: Request) -> list[dict[str, Any]]:
        _changing(request)
        return desktops.remove_home(uid, by=_login(request))

    @app.get("/{rest:path}")
    def start_page(rest: str, request: Request) -> Response:
        """The page, for any address under the desktop's path that the proxy sends here because the person's
        desktop is not running. Asked for by its own address, it goes to the desktop."""
        if f"/{rest}".rstrip("/") == base:
            return RedirectResponse(f"{desktop.path}/", status_code=303)
        nonce = random_secrets.token_urlsafe(16)
        csp = (
            "default-src 'none'; style-src 'unsafe-inline'; "
            f"script-src 'nonce-{nonce}'; connect-src 'self'; frame-ancestors 'self'"
        )
        return HTMLResponse(page(nonce, desktop), headers={"Content-Security-Policy": csp})

    return app


class GateServer:
    """The gate's web server, in a thread of its own, on one address."""

    def __init__(self, desktops: Any, address: str, port: int) -> None:
        import uvicorn

        self.address = address
        config = uvicorn.Config(
            create_gate_app(desktops), host=address, port=port, log_level="warning", access_log=False
        )
        self._server = uvicorn.Server(config)
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._server.run, name="desktop-gate", daemon=True)
        self._thread.start()
        log.info("the desktop gate listens on %s", html.escape(self.address))

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=10)

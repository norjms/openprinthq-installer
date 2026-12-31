"""The manager's FastAPI application."""

import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from manager import __version__, caddy, manage
from manager import components as comp
from manager import interview as iv
from manager.api import auth, health, install, meta, plans
from manager.config import PRODUCT_NAME, Settings
from manager.entitlement import check_entitlement
from manager.errors import InstallerError
from manager.installer import Installer
from manager.plan import Mode
from manager.signin import COOKIE, Attempts, SignIn, link_line
from manager.steps.base import load_steps
from manager.ui import UiFiles, is_ui_path

log = logging.getLogger("manager.api")

# The only calls open without signing in (V1-MGR-06). Everything else under /api, and any route added
# later, needs a session or the API token. The screens themselves load without one, so the sign-in screen
# can show.
OPEN = {
    ("GET", "/health"),
    ("HEAD", "/health"),
    ("POST", "/api/v1/auth/signin"),
    ("GET", "/api/v1/auth/status"),
}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
SIGNIN_HEADER = "X-Installer-Signin"
STATUS = {
    "AUTH_REQUIRED": 401,
    "AUTH_CODE_INVALID": 401,
    "AUTH_NOT_FROM_SCREENS": 403,
    "AUTH_TOO_MANY_TRIES": 429,
    "LICENSE_NOT_ACCEPTED": 403,
    "LICENSE_VERSION_CHANGED": 409,
    "LICENSE_NOT_RECORDED": 503,
    "INSTALLER_MOVED": 403,
    "FIRST_OWNER_ONLY": 403,
}
# How long the hub's yes to "is this still an owner" is used: a screen asks for several things at once.
OWNER_SECONDS = 2


def _refuse(code: str, request: Request) -> JSONResponse:
    error = InstallerError(code, f"{request.method} {request.url.path}")
    return JSONResponse(status_code=STATUS[code], content={"error": error.to_dict()})


def create_app(settings: Settings | None = None, installer: Installer | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    check_entitlement()
    load_steps()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            # The service account is made on the first start. While no browser is signed in, every start
            # writes a new one-time sign-in link to the log.
            code = app.state.signin.on_start()
            if code:
                print(link_line(code, settings.port, settings.host_address), flush=True)
        except InstallerError as exc:
            log.error("could not set up the installer's sign-in: %s", exc.code)
        try:
            # Another server may have taken this hub over while this machine was off (V2-STBY-06).
            app.state.installer.standby.on_start()
        except InstallerError as exc:
            log.error("could not look for another server that runs this hub: %s", exc.code)
        elsewhere = app.state.installer.standby.stopped()
        try:
            app.state.installer.rejoin_stack_network()
        except InstallerError:
            pass  # the calls that need the network say so in their own errors
        updating = False
        try:
            # An update this manager is part of carries on; it applies the plan itself (V2-TRAIN-05).
            updating = app.state.installer.updater.on_start()
        except InstallerError as exc:
            log.error("could not carry on with the update: %s", exc.code)
        if settings.resume_apply and not updating and not elsewhere:
            try:
                app.state.installer.resume_if_interrupted()
            except InstallerError:
                pass  # shown through the state and the apply journal, not by failing to start
        try:
            # A backup the last run did not finish would otherwise hold up every nightly backup.
            app.state.installer.recover_interrupted_backup()
        except InstallerError:
            pass
        if settings.backup_schedule:
            app.state.installer.start_scheduler()
            app.state.installer.standby.start_ticker()
        if settings.updates:
            app.state.installer.updater.start_ticker()
        # People's OrcaSlicer desktops: the gate up when they have one each, and idle ones stopped
        # (V2-ORCA-09).
        for desktops in app.state.installer.all_desktops() if not elsewhere else []:
            try:
                desktops.reconcile()
            except InstallerError as exc:
                log.warning("%s desktops not set up at start: %s", desktops.app.title, exc.code)
        if settings.desktop_tick_seconds > 0:
            for desktops in app.state.installer.all_desktops():
                desktops.start_ticker(settings.desktop_tick_seconds)
            # The farm's routes to OpenPrintHQ Link, on the same beat (B33).
            app.state.installer.link.start_ticker(settings.desktop_tick_seconds)
            # Desktops nobody has open parked, and woken when someone opens them (V2-APPS-07).
            app.state.installer.parking.start()
        yield
        app.state.installer.stop_scheduler()
        app.state.installer.standby.stop_ticker()
        app.state.installer.updater.stop_ticker()
        for desktops in app.state.installer.all_desktops():
            desktops.stop_ticker()
        app.state.installer.link.stop_ticker()
        app.state.installer.parking.stop()

    app = FastAPI(
        title=PRODUCT_NAME,
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        # FastAPI would add these pages outside /api, where nothing needs signing in, and over the
        # installer's own screens. The API docs stay at /api/docs; they do not use OAuth.
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.installer = installer or Installer(settings)
    app.state.signin = SignIn(settings.data_dir)
    app.state.signin_attempts = Attempts()
    app.state.authelia_transport = None  # a test's stand-in for Authelia
    app.state.hub_transport = None  # and for the hub
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(meta.router)
    app.include_router(plans.router)
    app.include_router(install.router)
    ui = UiFiles.load(settings.ui_dir)
    secret_cache: dict[str, str | None] = {"value": None}

    def manage_secret(sent: bool) -> str | None:
        """The proxy's secret (B45), read once and again when a request carries one not yet known."""
        if secret_cache["value"] is None or sent:
            try:
                secrets = app.state.installer.store.load_secrets()
                if secrets.has(comp.MANAGE_PROXY_SECRET):
                    secret_cache["value"] = secrets.get(comp.MANAGE_PROXY_SECRET)
            except Exception:  # noqa: BLE001 - no secret store yet: nothing comes through the proxy
                pass
        return secret_cache["value"]

    owners_until: dict[str, float] = {}

    async def still_owner(login: str) -> bool:
        """Whether someone made an owner on People still is one: the hub's answer (V2-MANAGE-05)."""
        now = time.monotonic()
        if owners_until.get(login, 0) > now:
            return True
        try:
            key = app.state.installer.store.load_secrets().get(comp.HUB_API_KEY)
        except InstallerError:
            return False
        if not await manage.still_owner(login, key, app.state.hub_transport):
            owners_until.pop(login, None)
            return False
        owners_until[login] = now + OWNER_SECONDS
        return True

    def sent_away(request: Request, path: str, location: str) -> Response:
        """A screen goes to the hub's sign-in, or to its page that says no; a call answers so that the screens
        load again, which leads there."""
        if request.method in SAFE_METHODS and is_ui_path(path):
            return RedirectResponse(location, 302)
        refused = _refuse("AUTH_REQUIRED", request)
        refused.headers[SIGNIN_HEADER] = "hub"
        return refused

    async def own_proxy(request: Request, path: str) -> manage.Owner | Response | None:
        """A request to the hub's name through the user's own proxy (V2-MANAGE-04): Authelia says whether
        this is an owner. An owner is let in, an answer sends the browser to sign in, and None is any other
        request."""
        if not settings.lock_after_install or path == "/health" or "authorization" in request.headers:
            return None
        state = app.state.installer.load()
        if state.plan is None or not (state.installed or state.stage is iv.Stage.SUMMARY):
            return None
        host = state.plan.hostnames["hub"]
        named = request.headers.get("host", "").partition(":")[0].lower()
        if comp.proxy_mode(state.plan) is Mode.MANAGED or named != host.lower():
            return None
        uri = manage.PREFIX + path + (f"?{request.url.query}" if request.url.query else "")
        asked = await manage.ask_authelia(
            host, request.method, uri, dict(request.headers), app.state.authelia_transport
        )
        if asked.owner is not None or asked.location is None:
            return asked.owner
        return sent_away(request, path, asked.location)

    def moved(request: Request) -> Response | None:
        """After the install, the installer's own port answers this machine only (B45)."""
        if not settings.lock_after_install or request.state.via_hub:
            return None
        if manage.from_this_machine(request.client.host if request.client else None):
            return None
        if manage.open_until(settings.data_dir) > time.time():
            return None
        if app.state.installer.standby.stopped():
            return None  # the hub is stopped here, so its own address leads to another server
        state = app.state.installer.load()
        if state.plan is None or not (state.installed or state.stage is iv.Stage.SUMMARY):
            return None
        url = comp.manage_url(state.plan)
        if request.scope["path"].startswith("/api/"):
            error = InstallerError("INSTALLER_MOVED", url)
            return JSONResponse(status_code=403, content={"error": error.to_dict()})
        return HTMLResponse(
            status_code=403,
            content=(
                "<!doctype html><meta charset=utf-8><title>The installer has moved</title>"
                f'<p>This installation is run from <a href="{url}">{url}</a>, signed in to the hub.</p>'
            ),
        )

    @app.middleware("http")
    async def require_signin(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        method, path = request.method, request.scope["path"]
        # The screens and the API are under /manage, on this port and through the hub's proxy alike (B45).
        inner = manage.strip(path)
        if inner is not None:
            path = inner
            request.scope["path"] = inner
            request.scope["raw_path"] = inner.encode()
        elif method in SAFE_METHODS and path != "/health" and is_ui_path(path):
            return RedirectResponse(f"{manage.PREFIX}{path}" if path != "/" else f"{manage.PREFIX}/", 307)
        headers = {k.decode().lower(): v.decode() for k, v in request.scope["headers"]}
        sent = caddy.MANAGE_HEADER.lower() in headers
        owner = manage.via_hub(headers, manage_secret(sent)) if sent else None
        if inner is not None and owner is None:
            through = await own_proxy(request, path)
            if isinstance(through, Response):
                return through
            owner = through
        if owner is not None and not owner.first and not await still_owner(owner.login):
            return sent_away(request, path, manage.denied())
        request.state.via_hub = owner is not None
        if path != "/health":
            refused = moved(request)
            if refused is not None:
                return refused
        # /health answers any method itself (405 for all but GET and HEAD), so it is never refused here.
        if is_ui_path(path) or path == "/health" or (method, path) in OPEN:
            if method not in SAFE_METHODS and path.startswith("/api/") and not auth.from_screens(request):
                # Signing in changes which session a browser holds, so it too must come from the screens.
                return _refuse("AUTH_NOT_FROM_SCREENS", request)
            return await call_next(request)
        signin: SignIn = app.state.signin
        authorization = request.headers.get("authorization", "")
        session = request.cookies.get(COOKIE)
        try:
            if authorization:
                # Scripts: the API token. Exempt from the screens' header, since a browser never sends it.
                scheme, _, token = authorization.partition(" ")
                allowed = scheme.lower() == "bearer" and signin.check_token(token.strip())
                checked = "ok" if allowed else None
            else:
                checked = signin.check_session(session)
        except InstallerError as exc:
            return JSONResponse(status_code=500, content={"error": exc.to_dict()})
        if checked is None and owner is not None:
            if not owner.first and manage.first_owners_own(method, path):
                return _refuse("FIRST_OWNER_ONLY", request)
            checked = "ok"  # an owner of the hub, as Authelia and the proxy say (B45)
        if checked is None:
            return _refuse("AUTH_REQUIRED", request)
        if not authorization and method not in SAFE_METHODS and not auth.from_screens(request):
            return _refuse("AUTH_NOT_FROM_SCREENS", request)
        response = await call_next(request)
        if checked == "renew" and session and not path.startswith("/api/v1/auth/"):
            try:
                signin.renew(session)
                auth.set_session_cookie(response, session)
            except InstallerError:
                pass  # the session still ends 30 days after its last renewal; nothing to refuse
        return response

    @app.exception_handler(InstallerError)
    async def installer_error(request: Request, exc: InstallerError) -> JSONResponse:
        return JSONResponse(status_code=STATUS.get(exc.code, 400), content={"error": exc.to_dict()})

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        # No route matched: a GET outside /api and /health is a screen of the built UI (V1-UI-05).
        # Serving it from here, not from a route or a mount at "/", leaves every API refusal as it was.
        path = request.scope["path"]
        if (
            exc.status_code == 404
            and ui is not None
            and request.method in ("GET", "HEAD")
            and is_ui_path(path)
        ):
            served = ui.response(path)
            if served is not None:
                return served
        # Starlette's own refusals (no such path, wrong method) answer from the catalogue too.
        code = {404: "API_NOT_FOUND", 405: "API_METHOD_NOT_ALLOWED"}.get(exc.status_code, "REQUEST_REFUSED")
        error = InstallerError(code, f"{request.method} {request.url.path}")
        return JSONResponse(status_code=exc.status_code, content={"error": error.to_dict()})

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> JSONResponse:
        # Only the type is logged: an exception's message could quote a value. The user sees the catalogue.
        log.error("%s %s raised %s", request.method, request.url.path, type(exc).__name__)
        error = InstallerError("INTERNAL_ERROR", type(exc).__name__)
        return JSONResponse(status_code=500, content={"error": error.to_dict()})

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # A catalogue error, never a raw validation dump. The detail names the fields, not their values,
        # so a mistyped secret is not echoed back.
        fields = sorted({".".join(str(p) for p in e["loc"][1:]) or "body" for e in exc.errors()})
        error = InstallerError("REQUEST_INVALID", ", ".join(fields))
        return JSONResponse(status_code=422, content={"error": error.to_dict()})

    return app


app = create_app()

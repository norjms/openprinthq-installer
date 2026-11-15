"""The manager's FastAPI application."""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from manager import __version__
from manager.api import auth, health, install, meta, plans
from manager.config import PRODUCT_NAME, Settings
from manager.entitlement import check_entitlement
from manager.errors import InstallerError
from manager.installer import Installer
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
STATUS = {
    "AUTH_REQUIRED": 401,
    "AUTH_CODE_INVALID": 401,
    "AUTH_NOT_FROM_SCREENS": 403,
    "AUTH_TOO_MANY_TRIES": 429,
    "LICENSE_NOT_ACCEPTED": 403,
    "LICENSE_VERSION_CHANGED": 409,
    "LICENSE_NOT_RECORDED": 503,
}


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
            app.state.installer.rejoin_stack_network()
        except InstallerError:
            pass  # the calls that need the network say so in their own errors
        if settings.resume_apply:
            try:
                app.state.installer.resume_if_interrupted()
            except InstallerError:
                pass  # shown through the state and the apply journal, not by failing to start
        if settings.backup_schedule:
            app.state.installer.start_scheduler()
        # People's OrcaSlicer desktops: the gate up when they have one each, and idle ones stopped
        # (V2-ORCA-09).
        try:
            app.state.installer.desktops.reconcile()
        except InstallerError as exc:
            log.warning("OrcaSlicer desktops not set up at start: %s", exc.code)
        if settings.desktop_tick_seconds > 0:
            app.state.installer.desktops.start_ticker(settings.desktop_tick_seconds)
            # The farm's routes to ArtisanHub Link, on the same beat (B33).
            app.state.installer.link.start_ticker(settings.desktop_tick_seconds)
        yield
        app.state.installer.stop_scheduler()
        app.state.installer.desktops.stop_ticker()
        app.state.installer.link.stop_ticker()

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
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(meta.router)
    app.include_router(plans.router)
    app.include_router(install.router)
    ui = UiFiles.load(settings.ui_dir)

    @app.middleware("http")
    async def require_signin(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        method, path = request.method, request.scope["path"]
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

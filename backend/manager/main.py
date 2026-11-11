"""The manager's FastAPI application."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from manager import __version__
from manager.api import health, install, meta, plans
from manager.config import PRODUCT_NAME, Settings
from manager.entitlement import check_entitlement
from manager.errors import InstallerError
from manager.installer import Installer
from manager.steps.base import load_steps
from manager.ui import UiFiles, is_ui_path

log = logging.getLogger("manager.api")


def create_app(settings: Settings | None = None, installer: Installer | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    check_entitlement()
    load_steps()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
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
        yield
        app.state.installer.stop_scheduler()

    app = FastAPI(
        title=PRODUCT_NAME,
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.installer = installer or Installer(settings)
    app.include_router(health.router)
    app.include_router(meta.router)
    app.include_router(plans.router)
    app.include_router(install.router)
    ui = UiFiles.load(settings.ui_dir)

    @app.exception_handler(InstallerError)
    async def installer_error(request: Request, exc: InstallerError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"error": exc.to_dict()})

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

"""The manager's FastAPI application."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from manager import __version__
from manager.api import health, install, meta, plans
from manager.config import PRODUCT_NAME, Settings
from manager.entitlement import check_entitlement
from manager.errors import InstallerError
from manager.installer import Installer
from manager.steps.base import load_steps


def create_app(settings: Settings | None = None, installer: Installer | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    check_entitlement()
    load_steps()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings.resume_apply:
            try:
                app.state.installer.resume_if_interrupted()
            except InstallerError:
                pass  # shown through the state and the apply journal, not by failing to start
        yield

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

    @app.exception_handler(InstallerError)
    async def installer_error(request: Request, exc: InstallerError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"error": exc.to_dict()})

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # A catalogue error, never a raw validation dump. The detail names the fields, not their values,
        # so a mistyped secret is not echoed back.
        fields = sorted({".".join(str(p) for p in e["loc"][1:]) or "body" for e in exc.errors()})
        error = InstallerError("REQUEST_INVALID", ", ".join(fields))
        return JSONResponse(status_code=422, content={"error": error.to_dict()})

    return app


app = create_app()

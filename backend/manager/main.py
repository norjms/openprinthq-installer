"""The manager's FastAPI application."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from manager import __version__
from manager.api import health, meta, plans
from manager.config import PRODUCT_NAME, Settings
from manager.entitlement import check_entitlement
from manager.errors import InstallerError
from manager.steps.base import load_steps


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    check_entitlement()
    load_steps()
    app = FastAPI(
        title=PRODUCT_NAME,
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    app.state.settings = settings
    app.include_router(health.router)
    app.include_router(meta.router)
    app.include_router(plans.router)

    @app.exception_handler(InstallerError)
    async def installer_error(request: Request, exc: InstallerError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"error": exc.to_dict()})

    return app


app = create_app()

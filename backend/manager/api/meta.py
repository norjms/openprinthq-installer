"""What this build contains: its routes, registered steps and error codes.

The compiled build is compared against the source build through this endpoint (V0-BUILD-04), which is
how a module that only registers itself by decorator, and was left out of the compiled build, shows up.
"""

from fastapi import APIRouter, Request
from pydantic import BaseModel

from manager.errors import catalogue
from manager.steps.base import registry

router = APIRouter(prefix="/api/v0/meta", tags=["meta"])


class Registry(BaseModel):
    routes: list[str]
    steps: list[str]
    error_codes: list[str]


@router.get("/registry", response_model=Registry)
def build_registry(request: Request) -> Registry:
    routes = sorted(
        f"{','.join(sorted(getattr(r, 'methods', None) or []))} {r.path}" for r in request.app.routes
    )
    return Registry(routes=routes, steps=sorted(registry()), error_codes=sorted(catalogue()))

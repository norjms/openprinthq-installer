from fastapi import APIRouter
from pydantic import BaseModel

from manager import __version__, build_kind

router = APIRouter()


class Health(BaseModel):
    status: str
    service: str
    version: str
    build: str


@router.get("/health", response_model=Health, tags=["health"])
def health() -> Health:
    return Health(status="ok", service="artisanhub-manager", version=__version__, build=build_kind())

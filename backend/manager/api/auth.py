"""Signing in to the installer itself, ``/api/v1/auth/`` (V1-MGR-06, V1-MGR-07).

Not to be confused with Authelia, which signs people in to the hub. See manager/signin.py.
"""

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from manager.errors import InstallerError
from manager.signin import COOKIE, SESSION_LIFETIME, SignIn

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

# The custom header the installer's screens send with every call. A page on another site cannot add it
# (or a JSON content type) to a request without the browser asking this server first, which it refuses.
SCREEN_HEADER = "x-installer"


class SignInIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=200)


class SignedIn(BaseModel):
    signed_in: bool


def from_screens(request: Request) -> bool:
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    return request.headers.get(SCREEN_HEADER) == "1" or content_type == "application/json"


def set_session_cookie(response: Response, session: str) -> None:
    # Not Secure: the manager is served over plain HTTP on the owner's own network (decision 74), and a
    # Secure cookie would never be sent back. HttpOnly keeps it from scripts; SameSite=Strict keeps other
    # sites' pages from sending it.
    response.set_cookie(
        COOKIE,
        session,
        max_age=SESSION_LIFETIME,
        path="/",
        httponly=True,
        samesite="strict",
        secure=False,
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict", secure=False)


def _signin(request: Request) -> SignIn:
    return request.app.state.signin


def client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/signin", response_model=SignedIn)
def sign_in(body: SignInIn, request: Request, response: Response) -> SignedIn:
    attempts = request.app.state.signin_attempts
    client = client_key(request)
    attempts.check(client)
    try:
        session = _signin(request).redeem(body.code)
    except InstallerError as exc:
        if exc.code == "AUTH_CODE_INVALID":
            attempts.failed(client)
        raise
    set_session_cookie(response, session)
    return SignedIn(signed_in=True)


@router.get("/status", response_model=SignedIn)
def status(request: Request) -> SignedIn:
    """Whether this browser is signed in, and nothing more."""
    if getattr(request.state, "via_hub", False):
        return SignedIn(signed_in=True)  # a hub admin through the hub's proxy (B45)
    return SignedIn(signed_in=_signin(request).check_session(request.cookies.get(COOKIE)) is not None)


@router.post("/signout", response_model=SignedIn)
def sign_out(request: Request, response: Response) -> SignedIn:
    _signin(request).end_session(request.cookies.get(COOKIE))
    clear_session_cookie(response)
    return SignedIn(signed_in=False)


@router.post("/signout-all", response_model=SignedIn)
def sign_out_everywhere(request: Request, response: Response) -> SignedIn:
    _signin(request).end_all()
    clear_session_cookie(response)
    return SignedIn(signed_in=False)

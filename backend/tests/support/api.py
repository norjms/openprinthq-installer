"""A client of the manager's API that is signed in, as a script is: with the installer's API token
(V1-MGR-06). Tests use it rather than weakening the sign-in."""

from fastapi import FastAPI
from fastapi.testclient import TestClient


def signed_in(app: FastAPI, **kwargs) -> TestClient:
    token = app.state.signin.new_token()
    headers = {"Authorization": f"Bearer {token}", **kwargs.pop("headers", {})}
    return TestClient(app, headers=headers, **kwargs)

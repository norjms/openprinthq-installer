"""Recorded HTTP fixtures (decision 46): tests replay recorded responses, never call live services."""

import json
from collections.abc import Callable
from pathlib import Path

import httpx

from tests.support.samples import FIXTURES


def replay(name: str) -> Callable[[], httpx.Client]:
    """An http factory for StepContext that answers from tests/fixtures/http/<name>.json."""
    recorded = json.loads((FIXTURES / "http" / f"{name}.json").read_text(encoding="utf-8"))

    def handler(request: httpx.Request) -> httpx.Response:
        expected = recorded["request"]
        assert request.method == expected["method"], f"unexpected {request.method} {request.url}"
        assert request.url.path == expected["path"], f"unexpected path {request.url.path}"
        response = recorded["response"]
        if "json" in response:
            return httpx.Response(response["status"], json=response["json"])
        return httpx.Response(response["status"], text=response.get("text", ""))

    return lambda: httpx.Client(transport=httpx.MockTransport(handler), timeout=5)


def unreachable() -> Callable[[], httpx.Client]:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    return lambda: httpx.Client(transport=httpx.MockTransport(handler), timeout=5)


def fixture_path(name: str) -> Path:
    return FIXTURES / "http" / f"{name}.json"

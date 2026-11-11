"""The installer's side of the public reachability checker (V2-CF-05).

Optional and disclosed: only when the manager is started with ``AHI_REACH_CHECKER`` set to a checker's address
(one the owner runs, or trusts) does ``reach.outside`` ask that checker to fetch the hub's one-time check URL
from outside the network. It sends the checker that URL and nothing else. Without it, the step shows the
command to run from a phone, as in v1. The checker itself is ``tools/reach_checker/checker.py``.
"""

from collections.abc import Callable
from typing import Any

import httpx

Checker = Callable[[str], dict[str, Any]]


def client(address: str, http: Callable[[], httpx.Client] | None = None) -> Checker:
    base = address.rstrip("/")

    def ask(url: str) -> dict[str, Any]:
        try:
            with http() if http else httpx.Client(timeout=20.0) as session:
                response = session.post(f"{base}/v1/check", json={"url": url})
        except httpx.HTTPError as exc:
            return {
                "answered": False,
                "error": f"the checker at {base} did not answer ({type(exc).__name__})",
            }
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200:
            return {
                "answered": False,
                "error": str(body.get("error") or f"the checker answered {response.status_code}"),
            }
        return dict(body)

    return ask


def describe(report: dict[str, Any]) -> str:
    """One line for the step, saying what the checker found."""
    if report.get("answered"):
        tls = "with a valid certificate" if report.get("tls_valid") else "but its certificate is not trusted"
        return f"the reachability checker reached the hub from outside, {tls}"
    if report.get("error"):
        return f"the reachability checker could not reach the hub: {report['error']}"
    if report.get("status"):
        return f"the reachability checker got {report['status']} from the address, not this hub's answer"
    return "the reachability checker could not reach the hub"

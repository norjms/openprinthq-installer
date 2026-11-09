"""Entitlement hook for the paid installer.

TBD (decision 73): how the paid installer is gated and entitled is an open item. It may be a licence key
checked here, a private registry with per-customer credentials, or something else, and it shares a
decision with entitlement for the paid apps. v0 performs no check. The manager calls this once at
startup so the decision has one place to land.
"""


def check_entitlement() -> None:
    return None

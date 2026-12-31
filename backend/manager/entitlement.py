"""Entitlement hook of the installer.

The installer is free for the general release (decision 255), so nothing is checked. The manager calls this
once at startup, so a later decision has one place to land.
"""


def check_entitlement() -> None:
    return None

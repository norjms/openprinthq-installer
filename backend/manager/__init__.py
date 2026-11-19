"""OpenPrintHQ installer and control plane, the "manager".

The manager is the only part of an installation that holds the Docker socket. It applies the declarative
plan, verifies each step with a real check, and backs up and restores the stack.
"""

__version__ = "0.0.1"


def build_kind() -> str:
    """Return "compiled" when running as a Nuitka build, otherwise "source".

    Nuitka defines ``__compiled__`` in the globals of every module it compiles.
    """
    return "compiled" if "__compiled__" in globals() else "source"

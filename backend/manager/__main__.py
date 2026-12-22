"""Run the manager: ``python -m manager``, or the compiled binary.

``--healthcheck`` asks the running manager for /health and exits 0 or 1. The compiled image has no
Python or curl, so its container healthcheck uses this.

The host commands for the installer's sign-in (V1-MGR-07), run inside the manager's container while it
runs (``docker exec artisanhub-manager python -m manager <command>``, or with the compiled image
``docker exec artisanhub-manager /app/artisanhub-manager <command>``):

- ``signin-link`` prints a new one-time sign-in link.
- ``api-token`` makes a new API token for scripts and prints it once; the previous one stops working.
- ``signout-all`` signs every browser out and cancels sign-in links not used yet.

``supervise-update`` is not for people: the manager starts a second container with it, which swaps the manager
for a newer one and back if that fails (manager.update_supervisor).
"""

import sys
import urllib.request
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from manager.config import Settings


def healthcheck(port: int) -> int:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as response:
            return 0 if response.status == 200 else 1
    except OSError:
        return 1


COMMANDS = ("signin-link", "api-token", "signout-all")


def command(name: str, settings: "Settings", extra: tuple[str, ...] = ()) -> int:
    """A host command. Secrets go to standard output only, so a script can read them; the explanation
    goes to standard error."""
    from manager.errors import InstallerError
    from manager.signin import SignIn, link_line

    signin = SignIn(settings.data_dir)
    try:
        if name == "signin-link":
            if "--direct" in extra:
                # Break-glass (B45): the installer's own port answers the network again for a while.
                from datetime import UTC, datetime

                from manager.manage import open_direct

                until = datetime.fromtimestamp(open_direct(settings.data_dir), UTC)
                print(
                    f"The installer's own port is open to the network until {until:%H:%M} UTC.",
                    file=sys.stderr,
                    flush=True,
                )
            print(link_line(signin.new_code(), settings.port, settings.host_address), flush=True)
        elif name == "api-token":
            token = signin.new_token()
            print(
                "A new API token for the installer. It is shown only now, and the previous one no longer "
                "works. Send it as the header Authorization: Bearer <token>.",
                file=sys.stderr,
                flush=True,
            )
            print(token, flush=True)
        else:
            signin.end_all()
            print("Every browser is signed out, and sign-in links not used yet no longer work.", flush=True)
    except InstallerError as exc:
        print(exc, file=sys.stderr, flush=True)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    from manager.config import Settings

    args = sys.argv[1:] if argv is None else argv
    settings = Settings.from_env()
    if "--healthcheck" in args:
        return healthcheck(settings.port)
    if args and args[0] == "supervise-update":
        import logging

        from manager.driver import real_driver
        from manager.update_supervisor import Supervisor

        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
        return Supervisor(settings.data_dir, real_driver()).run()
    if args and args[0] in COMMANDS:
        return command(args[0], settings, tuple(args[1:]))
    if args:
        print(f"unknown command {args[0]!r}; the commands are {', '.join(COMMANDS)}", file=sys.stderr)
        return 2

    import uvicorn

    from manager.main import create_app

    # Name the loop, protocol and websocket choices explicitly: uvicorn otherwise picks them by importing
    # modules by string at runtime, which a compiled build has to be told about.
    uvicorn.run(
        create_app(settings),
        host=settings.bind,
        port=settings.port,
        loop="asyncio",
        http="h11",
        ws="none",
        lifespan="on",
        log_level="info",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

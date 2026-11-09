"""Run the manager: ``python -m manager``, or the compiled binary.

``--healthcheck`` asks the running manager for /health and exits 0 or 1. The compiled image has no
Python or curl, so its container healthcheck uses this.
"""

import sys
import urllib.request


def healthcheck(port: int) -> int:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as response:
            return 0 if response.status == 200 else 1
    except OSError:
        return 1


def main(argv: list[str] | None = None) -> int:
    from manager.config import Settings

    args = sys.argv[1:] if argv is None else argv
    settings = Settings.from_env()
    if "--healthcheck" in args:
        return healthcheck(settings.port)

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

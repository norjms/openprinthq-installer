"""An answer that can take many minutes, such as opening a backup of 20 GB or moving backups to another disk.

Browsers and proxies give up on a server that says nothing for a minute or a few, though the work goes on
and ends well. So after a while the answer starts, with blank lines that mean nothing in JSON, and the result
follows when it is there. The status is 200 by then, whatever happens: a refusal comes as
``{"failed": error}``.
"""

import json
import logging
import threading
from collections.abc import Callable, Iterator
from typing import Any

from fastapi.responses import StreamingResponse

from manager.errors import InstallerError

log = logging.getLogger(__name__)

QUICK_SECONDS = 20.0  # done by then, it is an ordinary answer
BEAT_SECONDS = 10.0


def patiently(work: Callable[[], dict[str, Any]]) -> Any:
    """Runs ``work`` to its end, also when the browser is gone by then."""
    done = threading.Event()
    answer: dict[str, Any] = {}

    def run() -> None:
        try:
            answer["value"] = work()
        except Exception as exc:  # noqa: BLE001 - handed on below
            answer["error"] = exc
        finally:
            done.set()

    threading.Thread(target=run, name="patient", daemon=True).start()
    if done.wait(QUICK_SECONDS):
        if "error" in answer:
            raise answer["error"]
        return answer["value"]

    def lines() -> Iterator[bytes]:
        while not done.wait(BEAT_SECONDS):
            yield b"\n"
        exc = answer.get("error")
        if exc is None:
            yield json.dumps(answer["value"]).encode()
            return
        if not isinstance(exc, InstallerError):
            log.error("a long call raised %s", type(exc).__name__)
            exc = InstallerError("INTERNAL_ERROR", type(exc).__name__)
        yield json.dumps({"failed": exc.to_dict()}).encode()

    return StreamingResponse(lines(), media_type="application/json", headers={"cache-control": "no-store"})

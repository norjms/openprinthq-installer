"""The license acceptance record service (B16): where installers send each acceptance of the agreement.

Standard library only, so it runs anywhere Python 3.12 does:

  python3 recorder.py --listen 0.0.0.0:18380 --data /var/lib/ahi-acceptances

  POST /v1/acceptances   {"install", "license_version", "license_sha256", "accepted_at", "installer_version"}
                         answers 201 {"receipt": "..."} and appends one line to acceptances.jsonl
  GET  /health           answers 200 {"status": "ok"}

It keeps exactly what the installer sends, which the license agreement tells the person about, plus the time
it was received and a receipt. Not the caller's address. Anything else in a request is refused: unknown
fields, a body over 2 KB, values in the wrong shape, and more than 30 requests a minute from one address.
"""

import argparse
import json
import re
import threading
import time
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MAX_BODY = 2048
PER_MINUTE = 30
FIELDS = {
    "install": re.compile(r"^[0-9a-f]{64}$"),
    "license_version": re.compile(r"^[0-9][0-9A-Za-z.-]{0,19}$"),
    "license_sha256": re.compile(r"^[0-9a-f]{64}$"),
    "accepted_at": re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\+00:00|Z)$"),
    "installer_version": re.compile(r"^[0-9A-Za-z.+-]{0,40}$"),
}


def check(body: object) -> dict[str, str] | None:
    """The record, when the body is exactly one; otherwise None."""
    if not isinstance(body, dict) or set(body) != set(FIELDS):
        return None
    if not all(isinstance(body[k], str) and pattern.match(body[k]) for k, pattern in FIELDS.items()):
        return None
    return {k: body[k] for k in FIELDS}


class Recorder:
    def __init__(self, data: Path) -> None:
        self.file = data / "acceptances.jsonl"
        data.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.calls: dict[str, list[float]] = {}

    def allowed(self, address: str) -> bool:
        now = time.monotonic()
        with self.lock:
            recent = [t for t in self.calls.get(address, []) if now - t < 60]
            recent.append(now)
            self.calls[address] = recent
            return len(recent) <= PER_MINUTE

    def keep(self, record: dict[str, str]) -> str:
        receipt = uuid.uuid4().hex
        line = {
            **record,
            "received_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
            "receipt": receipt,
        }
        with self.lock, self.file.open("a", encoding="utf-8") as out:
            out.write(json.dumps(line, sort_keys=True) + "\n")
        return receipt


def handler(recorder: Recorder) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "ahi-acceptances"
        sys_version = ""

        def _answer(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 - the standard library's name
            if self.path == "/health":
                self._answer(200, {"status": "ok"})
            else:
                self._answer(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802 - the standard library's name
            if self.path != "/v1/acceptances":
                return self._answer(404, {"error": "not found"})
            if not recorder.allowed(self.client_address[0]):
                return self._answer(429, {"error": "too many requests"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if not 0 < length <= MAX_BODY:
                return self._answer(413, {"error": "body too large or missing"})
            try:
                record = check(json.loads(self.rfile.read(length)))
            except ValueError:
                record = None
            if record is None:
                return self._answer(400, {"error": "not an acceptance record"})
            return self._answer(201, {"receipt": recorder.keep(record)})

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            # No addresses in the log either: only the request line and status.
            first = args[0] if args else ""
            second = args[1] if len(args) > 1 else ""
            print(f"{datetime.now(UTC).isoformat()} {first} {second}")

    return Handler


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="ArtisanHub license acceptance record service")
    parser.add_argument("--listen", default="127.0.0.1:18380")
    parser.add_argument("--data", default="acceptances")
    args = parser.parse_args(argv)
    host, port = args.listen.rsplit(":", 1)
    server = ThreadingHTTPServer((host, int(port)), handler(Recorder(Path(args.data))))
    server.serve_forever()


if __name__ == "__main__":
    main()

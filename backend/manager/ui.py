"""The installer's built screens, served from the manager's own port (V1-UI-05).

The UI is SvelteKit built with adapter-static: prerendered pages plus 200.html, the single page app's
fallback for every other screen. Only GET and HEAD outside /api and /health reach this module, and only
after no API route matched, so API refusals keep their catalogue answers.
"""

import logging
from pathlib import Path

from starlette.responses import FileResponse

log = logging.getLogger("manager.ui")

SPA_FALLBACK = "200.html"
ASSETS = "/_app/"
IMMUTABLE = "/_app/immutable/"
CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
CACHE_NONE = "no-cache"

# Fixed here rather than read from the host: the slim images have no /etc/mime.types.
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".map": "application/json",
    ".webmanifest": "application/manifest+json",
    ".txt": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".pem": "application/x-pem-file",
    ".crt": "application/x-x509-ca-cert",
}


def is_ui_path(path: str) -> bool:
    """Everything except the API and the health check."""
    return not (path in ("/api", "/health") or path.startswith("/api/"))


class UiFiles:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    @classmethod
    def load(cls, root: Path | None) -> "UiFiles | None":
        if root is None:
            return None
        if not root.is_dir():
            log.warning("AHI_UI_DIR is set but %s is not a directory; serving the API only", root)
            return None
        return cls(root)

    def _file(self, rel: str) -> Path | None:
        """A regular file inside the UI folder, or None. Resolving first means neither `..` nor a symlink
        can lead outside it."""
        if "\x00" in rel:
            return None
        candidate = (self.root / rel).resolve()
        if not candidate.is_relative_to(self.root) or not candidate.is_file():
            return None
        return candidate

    def find(self, path: str) -> Path | None:
        rel = path.lstrip("/")
        if "\x00" in rel or not (self.root / rel).resolve().is_relative_to(self.root):
            return None  # an attempt to leave the folder gets no fallback either
        stem = rel.rstrip("/")
        if not stem:
            names = ["index.html"]
        elif rel.endswith("/"):
            # Not <stem>.html: prerendered pages name assets relative to themselves ("./_app/..."),
            # which would resolve under the folder. The fallback names them absolutely.
            names = [f"{stem}/index.html"]
        else:
            names = [rel, f"{stem}.html", f"{stem}/index.html"]
        for name in names:
            found = self._file(name)
            if found is not None:
                return found
        if path.startswith(ASSETS):
            return None  # a missing script or style is a 404, not the app shell
        return self._file(SPA_FALLBACK)

    def response(self, path: str) -> FileResponse | None:
        found = self.find(path)
        if found is None:
            return None
        suffix = found.suffix.lower()
        headers = {}
        if suffix == ".html":
            headers["Cache-Control"] = CACHE_NONE
        elif path.startswith(IMMUTABLE):
            headers["Cache-Control"] = CACHE_IMMUTABLE
        return FileResponse(found, media_type=TYPES.get(suffix), headers=headers)

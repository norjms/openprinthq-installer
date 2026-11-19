"""The installer's look for pages served without the installer's screens: the proxy's error and "starting up"
pages, and the manual install guide as a web page (retheme, V2-LOOK-02 to V2-LOOK-04).

Those pages are single files with nothing to load, so the styles are written into each one. The values are
the installer's own (`frontend/src/lib/theme.css`, which follows openprinthq-ui 0.1.0); a test checks that
every token here matches the one there. Fonts are named, never downloaded.
"""

# Token name in theme.css to its value. Only the tokens these pages use.
TOKENS: dict[str, str] = {
    "--font-ui": "Manrope, system-ui, sans-serif",
    "--font-display": "Sora, Manrope, system-ui, sans-serif",
    "--font-mono": "'JetBrains Mono', ui-monospace, 'SF Mono', Menlo, Consolas, monospace",
    "--page": "#172028",
    "--page-gradient": "radial-gradient(80% 75% at 55% 35%, #3f566a 0%, #273642 50%, #172028 100%)",
    "--text": "#f1f6fa",
    "--text-2": "rgba(236, 243, 248, 0.85)",
    "--text-3": "rgba(236, 243, 248, 0.85)",
    "--link": "#bfe6ff",
    "--link-hover": "#ffffff",
    "--accent": "#8fd3ff",
    "--on-accent": "#1d2a34",
    "--attention": "#ffb38a",
    "--glass": "rgba(255, 255, 255, 0.08)",
    "--glass-line": "rgba(255, 255, 255, 0.16)",
    "--panel": "rgba(12, 20, 26, 0.24)",
    "--panel-line": "rgba(255, 255, 255, 0.12)",
    "--row-line": "rgba(255, 255, 255, 0.08)",
    "--field": "rgba(20, 30, 38, 0.5)",
    "--chip-underlay": "rgba(12, 20, 26, 0.3)",
    "--radius-card": "22px",
    "--radius-choice": "18px",
    "--radius-btn": "12px",
    "--blur": "blur(24px)",
}

_ROOT = ":root {\n" + "".join(f"  {k}: {v};\n" for k, v in TOKENS.items()) + "  color-scheme: dark;\n}\n"

BASE_CSS = (
    _ROOT
    + """
html, body { margin: 0; }
body {
  font-family: var(--font-ui); font-size: 14px; line-height: 1.5; color: var(--text);
  background: var(--page) var(--page-gradient) fixed; -webkit-font-smoothing: antialiased; min-height: 100vh;
}
* { box-sizing: border-box; }
h1, h2, h3, h4, p { margin: 0; }
a { color: var(--link); text-underline-offset: 2px; }
a:hover { color: var(--link-hover); }
:focus-visible { outline: none; box-shadow: 0 0 0 2px var(--page), 0 0 0 4px var(--accent); }
code, pre { font-family: var(--font-mono); font-size: 13px; }
code { padding: 1px 6px; border-radius: 6px; background: var(--field); border: 1px solid var(--panel-line);
  overflow-wrap: anywhere; }
pre { margin: 0; padding: 12px 14px; border-radius: 10px; background: var(--field);
  border: 1px solid var(--panel-line); white-space: pre-wrap; overflow-wrap: anywhere; tab-size: 4; }
pre code { padding: 0; border: 0; background: none; }
.card { display: flex; flex-direction: column; gap: 14px; padding: 28px; min-width: 0; min-height: 0;
  border-radius: var(--radius-card); background: var(--glass); border: 1px solid var(--glass-line);
  backdrop-filter: var(--blur); -webkit-backdrop-filter: var(--blur); }
.panel { display: flex; align-items: center; gap: 10px; padding: 14px 16px;
  border-radius: var(--radius-choice);
  background: var(--panel); border: 1px solid var(--panel-line); }
.title { font-family: var(--font-display); font-weight: 500; letter-spacing: -0.03em;
  font-size: clamp(24px, 3vh, 40px); line-height: 1.1; }
.sec { color: var(--text-2); }
.muted { font-size: 12px; color: var(--text-3); }
.brand { display: flex; align-items: center; gap: 10px; font-family: var(--font-display); font-weight: 600;
  font-size: 20px; letter-spacing: -0.02em; }
.tile { width: 36px; height: 36px; flex: none; border-radius: 12px; display: grid; place-items: center;
  background: var(--accent); color: var(--on-accent); }
.tile.attention { background: linear-gradient(rgba(255, 179, 138, 0.16), rgba(255, 179, 138, 0.16)),
  var(--chip-underlay); color: var(--attention); }
.actions { display: flex; flex-wrap: wrap; gap: 8px; }
.btn { display: inline-flex; align-items: center; justify-content: center; height: 38px; padding: 0 16px;
  border-radius: var(--radius-btn); font: 600 14px var(--font-ui); white-space: nowrap; text-decoration: none;
  background: var(--accent); color: var(--on-accent); border: 1px solid var(--accent); }
.btn:hover { color: var(--on-accent); filter: brightness(1.06); }
.btn.secondary { background: rgba(255, 255, 255, 0.08); border-color: rgba(255, 255, 255, 0.2);
  color: var(--text); font-weight: 500; }
.btn.secondary:hover { background: rgba(255, 255, 255, 0.14); color: var(--text); filter: none; }
.chip { display: inline-flex; align-items: center; margin-left: auto; padding: 2px 9px; border-radius: 999px;
  font-size: 12px; font-weight: 500; line-height: 18px; white-space: nowrap; color: var(--text);
  background: linear-gradient(rgba(255, 255, 255, 0.08), rgba(255, 255, 255, 0.08)), var(--chip-underlay);
  border: 1px solid rgba(255, 255, 255, 0.2); }
.chip.ok { background: linear-gradient(rgba(155, 226, 143, 0.16), rgba(155, 226, 143, 0.16)),
  var(--chip-underlay); border-color: rgba(155, 226, 143, 0.55); color: #d3f5cc; }
.chip.live { background: linear-gradient(rgba(143, 211, 255, 0.16), rgba(143, 211, 255, 0.16)),
  var(--chip-underlay); border-color: rgba(143, 211, 255, 0.55); color: #d4efff; }
.chip.bad { background: linear-gradient(rgba(230, 103, 103, 0.18), rgba(230, 103, 103, 0.18)),
  var(--chip-underlay); border-color: rgba(230, 103, 103, 0.55); color: #ffd0d0; }
.bar { height: 6px; border-radius: 3px; background: rgba(255, 255, 255, 0.1); overflow: hidden; }
.bar > span { display: block; height: 100%; border-radius: 3px; background: var(--accent); }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0, 0, 0, 0);
  white-space: nowrap; }
@media (prefers-reduced-transparency: reduce) { .card { background: #26343f; backdrop-filter: none; } }
"""
)

# The OpenPrintHQ mark: a box, in strokes.
MARK = (
    '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M12 2 3 7v10l9 5 9-5V7l-9-5z"/>'
    '<path d="M3 7l9 5 9-5M12 12v10"/></svg>'
)

WARNING = (
    '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 9v4M12 17h.01"/>'
    '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/></svg>'
)

BRAND = f'<div class="brand"><span class="tile">{MARK}</span><span>OpenPrintHQ</span></div>'


def document(title: str, body: str, css: str = "", head: str = "") -> str:
    """A whole page: the base styles, any page styles, and the body."""
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"{head}<title>{title}</title>\n<style>\n{BASE_CSS}{css}</style>\n</head>\n<body>\n{body}\n</body>\n</html>\n"
    )

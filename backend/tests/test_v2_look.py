"""The shared look (retheme, artisanhub-ui 0.1.0): the installer's own styles, the proxy's error and
"starting up" pages, and the manual install guide as a web page (V2-LOOK). Fakes only."""

import re
from pathlib import Path

import pytest

from manager import caddy, look, pages
from manager import components as comp
from manager.apply import runner
from manager.driver.base import ContainerState
from manager.guide_html import blocks, inline, render_install_guide_html
from manager.plan import Component, Farm, Mode, Plan
from tests.support.samples import check_golden
from tests.test_v1_docs import _v1_steps

THEME = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "theme.css"
LIGHTEST = (0x3F, 0x56, 0x6A)  # the page's lightest stop


def _tokens() -> dict[str, str]:
    text = THEME.read_text(encoding="utf-8")
    root = text[text.index(":root {") : text.index("}", text.index(":root {"))]
    return {m[0]: m[1].strip() for m in re.findall(r"(--[\w-]+):\s*([^;]+);", root)}


def _rgba(value: str) -> tuple[float, float, float, float]:
    if value.startswith("#"):
        return (int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16), 1.0)
    r, g, b, a = (float(x) for x in re.findall(r"[\d.]+", value))
    return (r, g, b, a)


def _over(top: tuple, ground: tuple) -> tuple:
    r, g, b, a = top
    return tuple(a * c + (1 - a) * d for c, d in zip((r, g, b), ground[:3], strict=True))


def _contrast(fg: tuple, bg: tuple) -> float:
    def lum(c):
        ch = [x / 255 for x in c[:3]]
        ch = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in ch]
        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]

    hi, lo = sorted((lum(fg), lum(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _plan(tls="lan", farm=True) -> Plan:
    components = {
        "hub": Component(mode=Mode.MANAGED),
        "database": Component(mode=Mode.MANAGED),
        "auth": Component(mode=Mode.MANAGED),
        "directory": Component(mode=Mode.MANAGED),
        "proxy": Component(mode=Mode.MANAGED, options={"tls": tls}),
    }
    if farm:
        components["openprinthq"] = Component(mode=Mode.MANAGED, options={"owner_email": "o@hub.example.org"})
    return Plan(
        install_id="look",
        farm=Farm.OPENPRINTHQ if farm else Farm.LEGACY_FARM,
        workspace_name="Workshop",
        hostnames={"hub": "hub.example.org"},
        components=components,
        features={"away_from_home": tls != "lan"},
    )


# V2-LOOK-01: the installer's styles


@pytest.mark.req("V2-LOOK-01")
def test_the_installer_names_manrope_and_sora_and_downloads_no_font():
    tokens = _tokens()
    assert tokens["--font-ui"].startswith("Manrope,")
    assert tokens["--font-display"].startswith("Sora,")
    assert "JetBrains Mono" in tokens["--font-mono"]
    css = "\n".join(
        p.read_text(encoding="utf-8") for p in THEME.parents[1].rglob("*") if p.suffix in (".css", ".svelte")
    )
    assert not re.search(r"\bInter\b|Space Grotesk", css)
    assert not re.search(r"@import|@font-face|fonts\.googleapis|fontsource|url\(", css)


@pytest.mark.req("V2-LOOK-01")
def test_small_secondary_text_keeps_4_5_to_1_over_the_lightest_part_of_the_page():
    tokens = _tokens()
    glass = _over(_rgba(tokens["--glass"]), LIGHTEST)
    for name in ("--text-2", "--text-3", "--text-upcoming"):
        assert _rgba(tokens[name])[3] >= 0.85, name
        assert _contrast(_over(_rgba(tokens[name]), glass), glass) >= 4.5, name


@pytest.mark.req("V2-LOOK-01")
def test_every_chip_and_banner_sits_on_the_dark_underlay_and_keeps_4_5_to_1():
    tokens = _tokens()
    assert tokens["--chip-underlay"] == "rgba(12, 20, 26, 0.3)"
    text = THEME.read_text(encoding="utf-8")
    error_box = (THEME.parent / "ErrorBox.svelte").read_text(encoding="utf-8")
    rules = re.findall(r"(\.chip[\w.]*|\.banner)\s*\{([^}]*)\}", text)
    assert {r[0] for r in rules} >= {".chip", ".chip.ok", ".chip.warn", ".chip.bad", ".chip.live", ".banner"}
    for selector, body in rules:
        if "background" in body:
            assert "var(--chip-underlay)" in body, selector
    assert error_box.count("var(--chip-underlay)") == 2
    glass = _over(_rgba(tokens["--glass"]), LIGHTEST)
    underlay = _over(_rgba(tokens["--chip-underlay"]), glass)
    for tint, ink in (
        ("rgba(155, 226, 143, 0.16)", "#d3f5cc"),
        ("rgba(255, 179, 138, 0.16)", "#ffd9c4"),
        ("rgba(230, 103, 103, 0.18)", "#ffd0d0"),
        ("rgba(143, 211, 255, 0.16)", "#d4efff"),
        ("rgba(255, 179, 138, 0.16)", "#f1f6fa"),  # the banner's text
    ):
        assert _contrast(_rgba(ink), _over(_rgba(tint), underlay)) >= 4.5, tint


@pytest.mark.req("V2-LOOK-01", "V2-LOOK-02", "V2-LOOK-04")
def test_the_pages_take_the_installers_own_values():
    tokens = _tokens()
    for name, value in look.TOKENS.items():
        assert tokens[name] == value, name


# V2-LOOK-02: the proxy's error page


@pytest.mark.req("V2-LOOK-02")
def test_caddy_shows_the_installers_page_when_the_hub_does_not_answer():
    plan = _plan()
    text = caddy.caddyfile(plan, None)
    block = text[text.index("handle_errors 502 503 504") :]
    assert "root * /etc/caddy" in block
    assert f"rewrite * /{pages.ERROR_PAGE}" in block and "templates" in block
    assert "status {err.status_code}" in block
    assert 'header Cache-Control "no-store"' in block
    # Every request is rewritten to one fixed file: nothing else in the volume can be asked for.
    assert block.count("file_server") == block.count("rewrite * /")
    files = caddy.files(plan, _NoSecrets())
    assert files[pages.ERROR_PAGE] == pages.error_page()
    assert pages.STARTING_PAGE not in files


@pytest.mark.req("V2-LOOK-02")
def test_the_installer_is_linked_only_for_a_name_used_at_home():
    home = caddy.caddyfile(_plan("lan"), None)
    assert 'vars ahi_installer "http://{http.request.host}:18367/"' in home
    away = caddy.caddyfile(_plan("acme"), _NoSecrets())
    assert "handle_errors 502 503 504" in away and "ahi_installer" not in away
    page = pages.error_page()
    assert '{{with placeholder "http.vars.ahi_installer"}}' in page
    assert "port\n18367 of" in page


@pytest.mark.req("V2-LOOK-02", "V2-LOOK-03")
@pytest.mark.parametrize("page", ["error", "starting"])
def test_the_pages_load_nothing_and_follow_the_copy_rules(page):
    text = (
        pages.error_page() if page == "error" else pages.starting_page(_plan(), runner.new_journal(_plan()))
    )
    assert chr(0x2014) not in text
    assert not re.search(r"<link|<script|src=|url\(|@import|https?://", text)
    assert "ArtisanHub" in text and "Artisan Hub" not in text
    assert 'stroke-width="1.7"' in text  # stroke icons, no emoji
    assert not re.search(r"[\U0001F300-\U0001FAFF☀-➿]", text)


# V2-LOOK-03: the starting page during an apply


@pytest.mark.req("V2-LOOK-03")
def test_the_starting_page_says_which_parts_are_ready():
    plan = _plan()
    journal = runner.new_journal(plan)
    status = {"secrets": "done", "images": "done", "network": "done", "database": "done", "auth": "done",
              "auth_config": "done", "openprinthq": "done", "orcaslicer": "done",
              "hub": "running"}  # fmt: skip
    for phase in journal["phases"]:
        phase["status"] = status.get(phase["id"], "pending")
    assert pages.parts(plan, journal) == [
        ("Database", "ready"), ("Sign-in", "ready"), ("Hub", "starting"), ("Farm", "ready")
    ]  # fmt: skip
    page = pages.starting_page(plan, journal)
    assert '<meta http-equiv="refresh" content="5">' in page
    assert f'aria-valuenow="{pages.progress(journal)}"' in page
    assert '<span>Hub</span><span class="chip live">Starting</span>' in page
    assert "Farm" not in pages.starting_page(_plan(farm=False), journal)


class _NoSecrets:
    def has(self, ref):
        return False

    def get(self, ref):
        raise KeyError(ref)


class _Driver:
    def __init__(self, running):
        self.running = running

    def inspect(self, name):
        if name == "ahi-look-proxy-caddy":
            return ContainerState(name, comp.CADDY_IMAGE, {}, self.running, None, "unless-stopped")
        return None


class _Env:
    def __init__(self, running):
        self.driver = _Driver(running)
        self.saved = []
        self.save_journal = self.saved.append


@pytest.mark.req("V2-LOOK-03")
def test_the_starting_page_follows_an_apply_when_the_proxy_is_already_up(monkeypatch):
    written = []
    monkeypatch.setattr(
        runner, "seed_volume", lambda plan, env, vol, target, command: written.append(command)
    )
    plan = _plan()
    env = _Env(running=True)
    save = pages.announcing(plan, env)
    journal = runner.new_journal(plan)
    journal["state"] = "running"
    save(journal)
    save(journal)  # nothing changed: not written again
    assert len(written) == 1 and "starting.html" in written[0][2] and "mv /seed/." in written[0][2]
    journal["phases"][3]["status"] = "done"  # the database
    save(journal)
    assert len(written) == 2
    journal["state"] = "done"
    save(journal)
    assert written[-1] == pages.clear_command()
    assert len(env.saved) == 4


@pytest.mark.req("V2-LOOK-03")
def test_a_first_install_or_a_proxy_not_run_by_the_installer_gets_no_starting_page(monkeypatch):
    monkeypatch.setattr(runner, "seed_volume", lambda *a: pytest.fail("no page expected"))
    env = _Env(running=False)
    assert pages.announcing(_plan(), env) is env.save_journal
    plan = _plan()
    plan.components["proxy"] = Component(mode=Mode.CONNECT, url="https://proxy.example.org")
    env = _Env(running=True)
    assert pages.announcing(plan, env) is env.save_journal


@pytest.mark.req("V2-LOOK-03")
def test_a_page_that_cannot_be_written_never_fails_the_apply(monkeypatch):
    def broken(*a):
        raise RuntimeError("docker went away")

    monkeypatch.setattr(runner, "seed_volume", broken)
    env = _Env(running=True)
    save = pages.announcing(_plan(), env)
    journal = runner.new_journal(_plan())
    journal["state"] = "running"
    save(journal)
    assert env.saved == [journal]


# V2-LOOK-04: the guide as a web page


@pytest.mark.req("V2-LOOK-04")
def test_the_install_guide_page_matches_the_golden_file_and_has_every_section():
    page = render_install_guide_html(_v1_steps())
    check_golden("manual/install-guide.html", page)
    sections = re.findall(r'<section class="card step" id="([\w-]+)"', page)
    links = re.findall(r'<a class="nav" href="#([\w-]+)"', page)
    assert sections == links and len(sections) >= 7
    assert "Caddy" in page and "Authelia" in page
    assert chr(0x2014) not in page
    # Nothing is loaded: the page works offline. Links out are only those the guide itself gives.
    assert not re.search(r"<link|src=|@import|url\(", page)


@pytest.mark.req("V2-LOOK-04")
def test_the_guide_text_cannot_become_markup():
    assert inline("<b>`x<y`</b> **bold** [docs](https://example.org/a)") == (
        "&lt;b&gt;<code>x&lt;y</code>&lt;/b&gt; <strong>bold</strong> "
        '<a href="https://example.org/a" rel="noreferrer">docs</a>'
    )
    assert inline("[x](javascript:alert(1))") == "[x](javascript:alert(1))"
    out = blocks(["| A | B |", "|---|---|", "| `a\\|b` | <i> |", "", "```", "<script>", "```"])
    assert "<td><code>a|b</code></td><td>&lt;i&gt;</td>" in out
    assert "<pre><code>&lt;script&gt;</code></pre>" in out


@pytest.mark.req("V2-LOOK-02", "V2-LOOK-03")
def test_the_pages_match_their_golden_files():
    """The files the screenshot checks render (frontend/tests/look.spec.js)."""
    plan = _plan()
    journal = runner.new_journal(plan)
    for phase in journal["phases"]:
        if phase["id"] in ("secrets", "images", "network", "database", "auth", "auth_config"):
            phase["status"] = "done"
        elif phase["id"] == "openprinthq":
            phase["status"] = "running"
    check_golden("pages/error.html", pages.error_page())
    check_golden("pages/starting.html", pages.starting_page(plan, journal))

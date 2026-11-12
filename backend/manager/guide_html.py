"""The manual install guide as a web page, in the installer's look (retheme, V2-LOOK-04).

`manager.guide` writes the guide in Markdown from the installer's own definitions (decision 73, V1-DOC-01).
This turns that same text into one page with nothing to load: a sidebar of its sections, and one section at a
time in a glass card, with links to the previous and next. Without scripts every section shows in turn.

Only the Markdown the guide uses is read: headings, paragraphs, numbered and plain lists, tables, fenced
code, inline code, bold and links. Anything else is shown as text, so nothing in the guide can become markup.
"""

import html
import re
from collections.abc import Iterable

from manager.guide import render_install_guide
from manager.look import BRAND, document
from manager.plan import Plan
from manager.steps.base import Step

_INLINE = re.compile(r"`([^`]+)`|\*\*([^*]+)\*\*|\[([^\]]+)\]\((https?://[^)\s]+)\)")


def inline(text: str) -> str:
    out, at = [], 0
    for m in _INLINE.finditer(text):
        out.append(html.escape(text[at : m.start()]))
        code, bold, label, url = m.groups()
        if code is not None:
            out.append(f"<code>{html.escape(code)}</code>")
        elif bold is not None:
            out.append(f"<strong>{inline(bold)}</strong>")
        else:
            out.append(f'<a href="{html.escape(url)}" rel="noreferrer">{html.escape(label)}</a>')
        at = m.end()
    out.append(html.escape(text[at:]))
    return "".join(out)


def _cells(row: str) -> list[str]:
    row = row.strip().removeprefix("|").removesuffix("|")
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", row)]


def blocks(lines: list[str]) -> str:
    """Markdown lines, without H1 or H2, to HTML."""
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
        elif line.startswith("```"):
            body = []
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                body.append(lines[i])
                i += 1
            i += 1
            out.append(f"<pre><code>{html.escape(chr(10).join(body))}</code></pre>")
        elif line.startswith("#"):
            level = min(len(line) - len(line.lstrip("#")), 4)
            out.append(f"<h{level}>{inline(line[level:].strip())}</h{level}>")
            i += 1
        elif line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            head, body = rows[0], [r for r in rows[1:] if not all(set(c) <= set("-: ") for c in r)]
            th = "".join(f"<th>{inline(c)}</th>" for c in head)
            trs = "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in body)
            out.append(
                f'<div class="table"><table><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table></div>'
            )
        elif re.match(r"\d+\. ", line) or line.startswith("- "):
            ordered = not line.startswith("- ")
            items = []
            while i < len(lines) and (
                re.match(r"\d+\. ", lines[i]) if ordered else lines[i].startswith("- ")
            ):
                items.append(re.sub(r"^(\d+\.|-) ", "", lines[i]))
                i += 1
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{inline(t)}</li>" for t in items) + f"</{tag}>")
        else:
            para = []
            while i < len(lines) and lines[i].strip() and not re.match(r"(#|```|\||- |\d+\. )", lines[i]):
                para.append(lines[i])
                i += 1
            out.append(f"<p>{inline(' '.join(para))}</p>")
    return "\n".join(out)


def _slug(title: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", title.lower().replace("`", "")).strip("-") or "section"
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    taken.add(slug)
    return slug


_CSS = """
.shell { height: 100vh; display: grid; grid-template-columns: 20% 80%; padding: 16px; overflow: hidden; }
.side { padding-right: 16px; min-height: 0; }
.side nav { height: 100%; display: flex; flex-direction: column; gap: 2px; padding: 18px 12px; overflow: auto;
  border-radius: 28px; background: var(--glass); border: 1px solid var(--glass-line);
  backdrop-filter: var(--blur); -webkit-backdrop-filter: var(--blur); }
.side .brand { font-size: 18px; padding: 2px 10px 12px; }
.side .label { padding: 4px 12px 8px; font-family: var(--font-display); font-weight: 600; font-size: 16px; }
.nav { display: flex; align-items: center; gap: 10px; padding: 7px 12px; border-radius: 999px;
  font-size: 14px;  color: var(--text-2); text-decoration: none; }
.nav:hover { background: rgba(255, 255, 255, 0.06); color: var(--text); }
.nav[aria-current="true"] { background: rgba(255, 255, 255, 0.9); color: var(--on-accent); font-weight: 600; }
main { display: flex; flex-direction: column; gap: 14px; min-height: 0; min-width: 0; }
.head p { margin-top: 4px; max-width: 1100px; }
.step { flex: 1; overflow: auto; min-height: 0; scroll-margin: 0; scrollbar-width: thin;
  scrollbar-color: rgba(255, 255, 255, 0.25) transparent; }
.step h2 { font-size: 22px; font-weight: 600; }
.step h3 { font-size: 17px; font-weight: 600; margin-top: 6px; }
.step h4 { font-size: 15px; font-weight: 600; }
.step p, .step li { color: var(--text-2); max-width: 1100px; }
.step strong { color: var(--text); }
.step ol, .step ul { margin: 0; padding-left: 1.4em; display: flex; flex-direction: column; gap: 6px; }
.table { overflow-x: auto; flex: none; border-radius: var(--radius-choice); background: var(--panel);
  border: 1px solid var(--panel-line); }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { text-align: left; font-size: 12px; font-weight: 600; color: var(--text-2);
  background: rgba(38, 52, 63, 0.96); }
th, td { padding: 9px 12px; border-bottom: 1px solid var(--row-line); vertical-align: top;
  overflow-wrap: anywhere; }
tbody tr:last-child td { border-bottom: 0; }
pre { flex: none; }
.pager { display: flex; flex-wrap: wrap; gap: 8px; margin-top: auto; padding-top: 6px; }
/* One section at a time: the one linked to, or the first. */
.step { display: none; }
.step:target, main:not(:has(.step:target)) .step:first-of-type { display: flex; }
@media (max-width: 1099px) {
  .shell { height: auto; min-height: 100vh; grid-template-columns: 1fr; overflow: visible; }
  .side { padding: 0 0 16px; }
  .step { overflow: visible; }
}
@media print {
  .side, .pager { display: none; }
  .shell { display: block; height: auto; overflow: visible; }
  .step { display: flex !important; overflow: visible; }
}
"""

# Marks the sidebar entry of the section shown. The page works without it.
_SCRIPT = """<script>
(() => {
  const mark = () => {
    const shown = document.querySelector('.step:target') || document.querySelector('.step');
    for (const a of document.querySelectorAll('.nav')) {
      a.setAttribute('aria-current', a.hash === '#' + shown.id ? 'true' : 'false');
    }
  };
  addEventListener('hashchange', mark);
  mark();
})();
</script>"""


def render_install_guide_html(steps: Iterable[Step], plan: Plan | None = None) -> str:
    text = render_install_guide(steps, plan)
    lines = text.splitlines()
    title = lines[0].removeprefix("# ").strip()
    intro: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    for line in lines[1:]:
        if line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif sections:
            sections[-1][1].append(line)
        else:
            intro.append(line)
    taken: set[str] = set()
    ids = [_slug(name, taken) for name, _ in sections]
    total = len(sections)
    current = ' aria-current="true"'
    nav = "\n".join(
        f'<a class="nav" href="#{ids[n]}"{current if n == 0 else ""}>{n + 1}. {inline(name)}</a>'
        for n, (name, _) in enumerate(sections)
    )
    parts = []
    for n, (name, body) in enumerate(sections):
        pager = []
        if n > 0:
            pager.append(
                f'<a class="btn secondary" href="#{ids[n - 1]}">Previous: {inline(sections[n - 1][0])}</a>'
            )
        if n + 1 < total:
            pager.append(f'<a class="btn" href="#{ids[n + 1]}">Next: {inline(sections[n + 1][0])}</a>')
        parts.append(
            f'<section class="card step" id="{ids[n]}" aria-labelledby="{ids[n]}-title">\n'
            f'<p class="muted">Part {n + 1} of {total}</p>\n'
            f'<h2 id="{ids[n]}-title">{inline(name)}</h2>\n{blocks(body)}\n'
            f'<div class="pager">{"".join(pager)}</div>\n</section>'
        )
    body = (
        '<div class="shell">\n<div class="side"><nav aria-label="Parts of the guide">\n'
        f'{BRAND}\n<div class="label">Install by hand</div>\n{nav}\n</nav></div>\n'
        f'<main>\n<div class="head"><h1 class="title">{inline(title)}</h1>\n'
        f'<div class="sec">{blocks(intro)}</div></div>\n' + "\n".join(parts) + "\n</main>\n</div>\n" + _SCRIPT
    )
    return document(html.escape(title), body, _CSS)

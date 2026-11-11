"""Manual documentation generated from the step definitions (decision 73, V0-STEP-05).

The paid installer automates these steps. The open hub must remain complete without it, so the same
step objects that drive the interview also produce the manual guide. One source, two outputs, no drift.
"""

from collections.abc import Iterable

from manager.config import PRODUCT_NAME
from manager.steps.base import Step

KIND_NAMES = {"text": "text", "url": "web address", "secret": "secret, kept encrypted", "bool": "yes or no"}


def render_manual(steps: Iterable[Step]) -> str:
    lines = [
        "# Manual setup guide",
        "",
        f"Generated from the {PRODUCT_NAME}'s step definitions. Each section is one step the installer "
        "performs or checks for you; this guide is how to do the same by hand.",
        "",
    ]
    for current in steps:
        lines += render_step(current)
    return "\n".join(lines).rstrip("\n") + "\n"


def render_step(current: Step, level: int = 2) -> list[str]:
    """One step's section of a guide."""
    lines = [f"{'#' * level} {current.title}", "", f"Step ID: `{current.id}`", "", current.explain, ""]
    if current.act.link:
        label = current.act.link_label or current.act.link
        lines += [f"**Where:** [{label}]({current.act.link})", ""]
    if current.act.download:
        label = current.act.download_label or current.act.download
        lines += [f"**Download:** [{label}]({current.act.download})", ""]
    for label, path in current.downloads:
        lines += [f"**Download:** {label} (`{path}` in the install API)", ""]
    if current.collect:
        lines += ["**You will need:**", ""]
        for f in current.collect:
            need = "required" if f.required else "optional"
            extra = f" {f.help}" if f.help else ""
            lines.append(f"- {f.label} ({KIND_NAMES[f.kind]}, {need}).{extra}")
        lines.append("")
    lines += [f"**How it is checked:** {current.verify_description}", ""]
    if current.after_apply:
        lines += ["This is checked once the hub is running.", ""]
    if current.deferrable:
        lines += [
            "You can leave this step for later; the installation finishes with it listed as pending.",
            "",
        ]
    else:
        lines += ["This step must pass before the installation can finish.", ""]
    return lines

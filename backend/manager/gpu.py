"""The OrcaSlicer desktops on the host's graphics card (V2-ORCA-16).

Off unless the manager is started with ``AHI_DESKTOP_GPU=nvidia``: the host then has an NVIDIA driver
(595.80 or newer, from NVIDIA's own installer) and the NVIDIA container toolkit configured for Docker.
Every desktop, the shared one and each person's, then runs with the ``nvidia`` runtime, every GPU, the
capabilities a web desktop needs (graphics for drawing, video for encoding the picture) and
``/dev/nvidia-modeset``, which Vulkan needs; the image finds the card and uses it for rendering and
encoding by itself. Nothing else in the stack gets the card.
"""

import os

KINDS = ("nvidia",)


def desktop_gpu() -> str | None:
    """The kind of graphics card the desktops use, or None for none (the default)."""
    value = os.environ.get("AHI_DESKTOP_GPU", "").strip().lower()
    return value if value in KINDS else None


def env(kind: str | None) -> dict[str, str]:
    """What the container needs to be told for the card: every capability, every card."""
    if kind == "nvidia":
        return {"NVIDIA_DRIVER_CAPABILITIES": "all", "NVIDIA_VISIBLE_DEVICES": "all"}
    return {}

"""Bambu's slicer certificate for the OrcaSlicer desktops, from the farm's engine (V2-ORCA-18).

Open Bamboo Networking signs what it sends a Bambu Lab printer with Bambu's slicer certificate and key
(``slicer_cert.pem``, ``slicer_key.pem``, with ``slicer_crl.pem``). They are private: no image ships them. The
farm's engine keeps its copy in its data volume, ``obn-camera/``, for its cloud camera and signed commands.
OrcaSlicer's own Open Bamboo plugin reads the same files from the desktop's OrcaSlicer folder, and the image's
``ahi-bambu-cloud`` opens Open Bamboo's cloud path only when they are there; without them OrcaSlicer shows no
Bambu Lab printer behind the desktop's egress router.

So before a desktop starts, the files the engine has and the desktop's settings volume lacks are copied in,
owned by the desktop's user and readable by it alone. A file already in the desktop is never replaced, and an
engine without them copies nothing. A failure here is logged and the desktop starts all the same.
"""

import logging

from manager import components as comp
from manager import desktop_mounts as dm
from manager.driver.base import Driver, Mount, install_labels
from manager.errors import InstallerError
from manager.plan import Plan

log = logging.getLogger("manager.orca_certs")

FILES = ("slicer_cert.pem", "slicer_key.pem", "slicer_crl.pem")
ENGINE_SOURCE = "openprinthq:engine-data"
ENGINE_MOUNT = "/engine"
CONFIG_MOUNT = "/config"
# Where the engine keeps them, and where OrcaSlicer's plugin looks: OrcaSlicer's own folder in its /config.
ENGINE_DIR = f"{ENGINE_MOUNT}/obn-camera"
ORCA_DIR = f"{CONFIG_MOUNT}/.config/OrcaSlicer"


def script(source: str = ENGINE_DIR, target: str = ORCA_DIR, owner: str = comp.ORCASLICER_UID) -> str:
    """The shell script that copies the files the target lacks. Both folders above the target that are
    missing are made, owned by the desktop's user, as OrcaSlicer would make them."""
    top = target.rsplit("/", 1)[0]
    files = " ".join(FILES)
    return "\n".join(
        (
            "set -e",
            f"S='{source}'; T='{target}'",
            '[ -f "$S/slicer_cert.pem" ] && [ -f "$S/slicer_key.pem" ] || { echo none; exit 0; }',
            f"for d in '{top}' \"$T\"; do",
            f'  [ -d "$d" ] || install -d -o {owner} -g {owner} -m 755 "$d"',
            "done",
            f"for f in {files}; do",
            '  if [ -f "$S/$f" ] && [ ! -e "$T/$f" ]; then',
            f'    install -o {owner} -g {owner} -m 600 "$S/$f" "$T/$f" && echo "copied $f"',
            "  fi",
            "done",
        )
    )


def engine_volume(plan: Plan) -> str:
    return dm.volume_name(plan, ENGINE_SOURCE)


def copy(plan: Plan, driver: Driver, volume: str, suffix: str = "orcaslicer-certs-seed") -> bool:
    """Copy the engine's slicer certificate into an OrcaSlicer settings volume (mounted at /config by the
    desktop) where it lacks them. False when the engine has no data volume or the copy failed. The helper is
    named like the other one-shot containers that write a volume before its service starts (``-seed``)."""
    from manager.backups import helper

    engine = engine_volume(plan)
    if engine not in {v.name for v in driver.list_volumes(install_labels(plan.install_id))}:
        return False
    mounts = (Mount(engine, ENGINE_MOUNT, read_only=True), Mount(volume, CONFIG_MOUNT))
    try:
        with helper(driver, plan.install_id, suffix, command=("sh", "-c", script()), mounts=mounts) as name:
            driver.start(name)
            code = driver.wait(name, timeout=60)
            if code != 0:
                log.warning("copying the slicer certificate into %s exited %s", volume, code)
                return False
    except InstallerError as e:
        log.warning("copying the slicer certificate into %s: %s", volume, e)
        return False
    return True

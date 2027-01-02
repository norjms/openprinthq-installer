"""The desktop apps (decisions 214 to 217, docs/architecture/desktop-apps.md in openprinthq-master): one
engine, the OrcaSlicer desktop's (round 30 and V2-ORCA-*), and a catalog of the apps it runs.

Every name an app has follows from its id, as OrcaSlicer's always have: the component and the container
(``<id>``), the path under the hub's name (``/apps/<id>``), the LLDAP group of the people besides the owners
who may open it (``<id>-users``), its own network (``<id>``), the gate's network (``<id>-gate``), the router
and its way out (``<id>-egress``), each person's desktop (``<id>-desk-<login>``) and the records of its
network's subnet and of its people's range (``proxy.<id>_subnet``, ``proxy.<id>_pool``). So OrcaSlicer, the
first app, keeps every name it had, and tests/test_v2_apps.py holds the engine to that.

This module is a leaf: names and facts only. The images are pinned in manager.components with the rest.
"""

from dataclasses import dataclass

APPS_PATH = "/apps"
# Every desktop's web desktop answers on this port (linuxserver.io's Selkies images).
PORT = 3000

CRAFT_3D = "3d_printing"
CRAFTS = (CRAFT_3D, "laser", "sublimation", "graphic_art")


@dataclass(frozen=True)
class DesktopApp:
    id: str
    title: str
    craft: str
    # "native": a Linux build in the desktop. "wine": the Windows build under Wine (decision 215).
    kind: str = "native"
    # The architectures its image is published for.
    platforms: tuple[str, ...] = ("amd64",)
    # Shown as such until it has passed a test with real machines (decision 217).
    experimental: bool = False
    # Whether it talks to machines on the local network itself (decision 216).
    machines: bool = False
    # What the installer's question says about it, after the title.
    about: str = ""
    # What a person sees while their desktop starts.
    starting_seconds: int = 20

    @property
    def path(self) -> str:
        return f"{APPS_PATH}/{self.id}"

    @property
    def gate_path(self) -> str:
        return f"{self.path}/_desktop"

    @property
    def host(self) -> str:
        return self.id

    @property
    def network(self) -> str:
        return self.id

    @property
    def gate_network(self) -> str:
        return f"{self.id}-gate"

    @property
    def egress_host(self) -> str:
        return f"{self.id}-egress"

    @property
    def egress_network(self) -> str:
        return f"{self.id}-egress"

    @property
    def desk_alias(self) -> str:
        return f"{self.id}-desk-"

    @property
    def group(self) -> str:
        return f"{self.id}-users"

    @property
    def subnet_ref(self) -> str:
        return f"secret:proxy.{self.id}_subnet"

    @property
    def pool_ref(self) -> str:
        return f"secret:proxy.{self.id}_pool"


CATALOG: dict[str, DesktopApp] = {
    app.id: app
    for app in (
        DesktopApp(
            id="orcaslicer",
            title="OrcaSlicer",
            craft=CRAFT_3D,
            platforms=("amd64", "arm64"),
        ),
        DesktopApp(
            id="bambustudio",
            title="Bambu Studio",
            craft=CRAFT_3D,
            machines=True,
            about=(
                "Bambu Lab's slicer as a desktop in a browser tab, the same as on a computer: sign in to "
                "your Bambu Lab account in it to print to your printers through Bambu's cloud."
            ),
        ),
        DesktopApp(
            id="prusaslicer",
            title="PrusaSlicer",
            craft=CRAFT_3D,
            platforms=("amd64", "arm64"),
            experimental=True,
            machines=True,
            about=(
                "Prusa Research's slicer as a desktop in a browser tab, the same as on a computer: send to "
                "your Prusa printers through Prusa Connect from it."
            ),
        ),
        DesktopApp(
            id="crealityprint",
            title="Creality Print",
            craft=CRAFT_3D,
            experimental=True,
            machines=True,
            about=(
                "Creality's slicer as a desktop in a browser tab, the same as on a computer: sign in to your "
                "Creality Cloud account in it to print to your Creality printers."
            ),
        ),
        DesktopApp(
            id="bambusuite",
            title="Bambu Suite",
            craft="laser",
            kind="wine",
            experimental=True,
            machines=True,
            starting_seconds=30,
            about=(
                "Bambu Lab's laser and cutting software, its Windows version run under Wine. The first time "
                "a desktop opens it downloads Bambu Suite from Bambu Lab and installs it, which takes a few "
                "minutes; sign in to your Bambu Lab account in it to send jobs to your laser and cutter."
            ),
        ),
        DesktopApp(
            id="xtoolstudio",
            title="xTool Studio",
            craft="laser",
            kind="wine",
            experimental=True,
            machines=True,
            starting_seconds=30,
            about=(
                "xTool's software for its lasers, its Windows version run under Wine. The first time a "
                "desktop opens it downloads xTool Studio from xTool, then asks the person's country and for "
                "their agreement to xTool's terms, as xTool Studio does. It can't reach a laser on your "
                "own network: design in it, save the project to Files and send it from xTool Studio on a "
                "computer."
            ),
        ),
        DesktopApp(
            id="eufymakestudio",
            title="eufyMake Studio",
            craft="graphic_art",
            kind="wine",
            experimental=True,
            machines=True,
            starting_seconds=30,
            about=(
                "eufyMake's software for its UV printers, its Windows version run under Wine. The first time "
                "a desktop opens it downloads eufyMake Studio from eufyMake and installs it, which takes a "
                "few minutes; sign in to your eufyMake account in it to print."
            ),
        ),
    )
}


def app(app_id: str) -> DesktopApp:
    return CATALOG[app_id]


def for_craft(craft: str) -> list[DesktopApp]:
    return [a for a in CATALOG.values() if a.craft == craft]

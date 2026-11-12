"""What an OrcaSlicer desktop mounts, in one place (OrcaSlicer storage, V2-ORCA-07 and on).

Every desktop, the shared one or a person's own, gets its mounts from ``desktop_mounts``, and nothing else
builds a desktop's mount list. Step 1 (this module's base list) gives every desktop its settings at
``/config`` and, under the folder Selkies' file panel serves (``FILES``):

- ``Library``: the hub's library, read-only. GyroidHub reads the same volume, so hub and GyroidHub files are
  both here; the hub stays the only writer.
- ``Exports``: OrcaSlicer's default export folder, a plain folder in ``/config``.
- ``Send to hub``: the outbox. Files saved there are imported into the hub's library by the hub's worker,
  which mounts the same volume (``HUB_OUTBOX``). Uploads from the browser land at the top of ``FILES``.

Where an outbox is mounted decides who the hub credits, never anything written inside it: the shared desktop
writes to the ``orcaslicer:outbox`` volume, which the hub reads as ``<HUB_OUTBOX>/shared``; a person's desktop
(step 2) writes only to its own ``<uid>`` folder of ``orcaslicer:outbox-people``, which the hub reads as
``<HUB_OUTBOX>/people/<uid>``. A desktop never sees anyone else's folder, so it cannot send as someone else.

Later steps add to the list here: a person's own ``/config`` (step 2) and shared folders by group under
``SHARED`` (step 3)."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from manager.errors import InstallerError
from manager.plan.models import Plan
from manager.secrets import SecretStore

# Inside a desktop.
CONFIG = "/config"
# Selkies' file panel (FILE_MANAGER_PATH): uploads land here, downloads come from here.
FILES = f"{CONFIG}/Files"
LIBRARY = f"{FILES}/Library"
EXPORTS = f"{FILES}/Exports"
OUTBOX = f"{FILES}/Send to hub"
SHARED = f"{FILES}/Shared"  # step 3: one folder per share the person may use

# Inside the hub's worker.
HUB_OUTBOX = "/srv/orcaslicer-outbox"
HUB_OUTBOX_SHARED = f"{HUB_OUTBOX}/shared"
HUB_OUTBOX_PEOPLE = f"{HUB_OUTBOX}/people"

# Volume sources: "<component>:<volume suffix>", or "person:<uid>" and "share:<slug>".
SRC_CONFIG = "orcaslicer:config"
SRC_LIBRARY = "hub:library"
SRC_OUTBOX = "orcaslicer:outbox"
SRC_OUTBOX_PEOPLE = "orcaslicer:outbox-people"

# What Docker allows in a volume name, kept to lower case so two people never map to one volume.
_NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}$")


@dataclass(frozen=True)
class DesktopMount:
    source: str  # volume key, e.g. "hub:library", "orcaslicer:outbox", "share:<slug>", "person:<uid>"
    target: str  # path inside the container
    read_only: bool
    # A folder of the volume rather than all of it (a person's own outbox folder, step 2). Empty: the volume.
    subpath: str = ""


def checked_name(kind: str, value: str) -> str:
    """A person's uid or a share's slug as it goes into a volume name; anything else stops the apply."""
    if not _NAME.match(value):
        raise InstallerError("ORCASLICER_NAME_INVALID", f"{kind} {value!r}")
    return value


def volume_name(plan: Plan, source: str) -> str:
    """The Docker volume a mount source names in this installation."""
    base = f"ahi-{plan.install_id}"
    kind, _, rest = source.partition(":")
    if not kind or not rest:
        raise InstallerError("APPLY_INTERNAL_ERROR", f"mount source {source!r}")
    if kind == "person":
        return f"{base}-orcaslicer-home-{checked_name('person', rest)}"
    if kind == "share":
        return f"{base}-share-{checked_name('share', rest)}"
    return f"{base}-{kind}-{rest}"


def desktop_mounts(
    plan: Plan,
    secrets: SecretStore | None,
    person: str | None,
    groups: frozenset[str],
    shares: Sequence[Mapping[str, Any]] = (),
) -> list[DesktopMount]:
    """Every mount a desktop gets. person=None is the shared desktop (one container for everyone).

    ``shares`` is the hub's list of shared folders as the manager read it when the desktop started (step 3,
    ``HubClient.shares``); empty when the hub could not be reached. Step 3 adds a person's shares from it."""
    if person is None:
        home = DesktopMount(SRC_CONFIG, CONFIG, read_only=False)
        outbox = DesktopMount(SRC_OUTBOX, OUTBOX, read_only=False)
    else:
        uid = checked_name("person", person)
        home = DesktopMount(f"person:{uid}", CONFIG, read_only=False)
        outbox = DesktopMount(SRC_OUTBOX_PEOPLE, OUTBOX, read_only=False, subpath=uid)
    return [home, DesktopMount(SRC_LIBRARY, LIBRARY, read_only=True), outbox]


def hub_outbox_mounts(plan: Plan, secrets: SecretStore | None) -> list[DesktopMount]:
    """What the hub's worker mounts to take files out of the outboxes: the shared desktop's (step 1). Step 2
    adds ``SRC_OUTBOX_PEOPLE`` at ``HUB_OUTBOX_PEOPLE`` when desktops are per person (V2-ORCA-09); the shared
    outbox stays, so files left there from before are still sent."""
    from manager import components as comp

    out = [DesktopMount(SRC_OUTBOX, HUB_OUTBOX_SHARED, read_only=False)]
    if comp.per_person(plan):
        out.append(DesktopMount(SRC_OUTBOX_PEOPLE, HUB_OUTBOX_PEOPLE, read_only=False))
    return out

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
``SHARED`` (step 3).

Every desktop app (manager.desktop_apps) mounts the same way. Its settings are its own (``<app>:config``, and
a person's ``<app>-home-<uid>`` volume); the library, the outboxes and the shares are the same for every app,
so a file sent to the hub from any app arrives the same way. Only OrcaSlicer has an inbox: the farm opens
files in OrcaSlicer alone (B49)."""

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
# Files the farm sends to the desktop (B49): its "Open in OrcaSlicer" writes the file here, then a marker the
# desktop's watcher opens it by. Each person's desktop sees only its own folder.
INBOX = f"{FILES}/From the farm"
# The web sign-ins every desktop's Firefox shares (OPHQ-163, openprinthq-desktops' ahi-firefox): a person's
# own folder in each of their desktops; the shared desktops one folder, when the owner chooses to share it.
BROWSER = "/ahi-browser"

# Inside the hub's worker.
HUB_OUTBOX = "/srv/orcaslicer-outbox"
HUB_OUTBOX_SHARED = f"{HUB_OUTBOX}/shared"
HUB_OUTBOX_PEOPLE = f"{HUB_OUTBOX}/people"

# Inside the farm's control-plane, which writes to the inboxes (B49).
FARM_INBOX = "/srv/orcaslicer-inbox"
FARM_INBOX_SHARED = f"{FARM_INBOX}/shared"
FARM_INBOX_PEOPLE = f"{FARM_INBOX}/people"

# Volume sources: "<component>:<volume suffix>", or "person:<uid>" and "share:<slug>".
SRC_CONFIG = "orcaslicer:config"
SRC_LIBRARY = "hub:library"
SRC_OUTBOX = "orcaslicer:outbox"
SRC_OUTBOX_PEOPLE = "orcaslicer:outbox-people"
SRC_INBOX = "orcaslicer:inbox"
SRC_INBOX_PEOPLE = "orcaslicer:inbox-people"
SRC_BROWSER = "desktops:browser"
SRC_BROWSER_PEOPLE = "desktops:browser-people"

# Shared folders (step 3, V2-ORCA-11): a share's volume holds one folder its desktops mount, owned by the
# desktop's user (the volume's own top is root's). Slugs as the hub makes them; its groups are named from the
# slug here, never taken from the hub's answer, so a hub's list can't hand anyone a group of another kind.
SHARE_FILES = "files"
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
SHARE_NAME_MAX = 60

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
    if kind == "home":
        # Another app's person's settings: home:<app>/<uid> (OrcaSlicer's stay person:<uid>).
        app_id, _, uid = rest.partition("/")
        return f"{base}-{checked_name('app', app_id)}-home-{checked_name('person', uid)}"
    if kind == "share":
        return f"{base}-share-{checked_name('share', rest)}"
    return f"{base}-{kind}-{rest}"


def desktop_mounts(
    plan: Plan,
    secrets: SecretStore | None,
    person: str | None,
    groups: frozenset[str],
    shares: Sequence[Mapping[str, Any]] = (),
    app_id: str = "orcaslicer",
    shared_signins: bool = False,
) -> list[DesktopMount]:
    """Every mount a desktop gets. person=None is the shared desktop (one container for everyone).

    ``shares`` is the hub's list of shared folders as the manager read it when the desktop started (step 3,
    ``HubClient.shares``); empty when the hub could not be reached. Step 3 adds a person's shares from it.

    Web sign-ins (OPHQ-163): a person's desktops all mount that person's own folder of
    ``SRC_BROWSER_PEOPLE``, so signing in once in any of their desktops' Firefox signs in the others. The
    shared desktops mount one folder, ``SRC_BROWSER``, only with ``shared_signins``: everyone given any shared
    desktop would then use the sign-ins made in any of them, which is the owner's choice."""
    orca = app_id == "orcaslicer"
    if person is None:
        config = SRC_CONFIG if orca else f"{checked_name('app', app_id)}:config"
        home = DesktopMount(config, CONFIG, read_only=False)
        outbox = DesktopMount(SRC_OUTBOX, OUTBOX, read_only=False)
        inbox = DesktopMount(SRC_INBOX, INBOX, read_only=False)
    else:
        uid = checked_name("person", person)
        source = f"person:{uid}" if orca else f"home:{checked_name('app', app_id)}/{uid}"
        home = DesktopMount(source, CONFIG, read_only=False)
        outbox = DesktopMount(SRC_OUTBOX_PEOPLE, OUTBOX, read_only=False, subpath=uid)
        inbox = DesktopMount(SRC_INBOX_PEOPLE, INBOX, read_only=False, subpath=uid)
    # The inbox is read-write: the desktop takes each marker away once it has opened the file (B49).
    out = [home, DesktopMount(SRC_LIBRARY, LIBRARY, read_only=True), outbox]
    if orca:
        out.append(inbox)
    if person is not None:
        # One container for everyone can't tell people apart, so only a person's own desktop gets shares.
        out.extend(share_mounts(groups, shares))
        own = checked_name("person", person)
        out.append(DesktopMount(SRC_BROWSER_PEOPLE, BROWSER, read_only=False, subpath=own))
    elif shared_signins:
        out.append(DesktopMount(SRC_BROWSER, BROWSER, read_only=False))
    return out


def share_slug(share: Mapping[str, Any]) -> str | None:
    slug = share.get("slug")
    return slug if isinstance(slug, str) and _SLUG.match(slug) else None


def share_access(share: Mapping[str, Any], groups: frozenset[str]) -> str | None:
    """``write``, ``read`` or None for a login with these LLDAP groups. Owners always write; a share
    marked for removal is nobody's."""
    from manager import authelia

    slug = share_slug(share)
    if slug is None or share.get("deleting"):
        return None
    if authelia.ADMIN_GROUP in groups or f"share-{slug}-write" in groups:
        return "write"
    if f"share-{slug}-read" in groups:
        return "read"
    return None


def share_folder(share: Mapping[str, Any]) -> str:
    """The share's folder name under ``SHARED``: its name, or its slug when the name could leave the
    folder."""
    name = " ".join(str(share.get("name") or "").split())[:SHARE_NAME_MAX].strip()
    if not name or name in (".", "..") or any(c in name for c in "/\\") or any(ord(c) < 32 for c in name):
        return str(share_slug(share))
    return name


def share_mounts(groups: frozenset[str], shares: Sequence[Mapping[str, Any]]) -> list[DesktopMount]:
    """The shares a login may use, each at ``SHARED/<name>``: read-only or read and write by its groups."""
    out: list[DesktopMount] = []
    used: set[str] = set()
    for share in sorted(shares, key=lambda s: (str(s.get("name") or "").lower(), str(s.get("slug")))):
        access = share_access(share, groups)
        if access is None:
            continue
        slug = share_slug(share)
        folder = share_folder(share)
        if folder.lower() in used:
            folder = f"{folder} ({slug})"
        used.add(folder.lower())
        out.append(
            DesktopMount(
                f"share:{slug}", f"{SHARED}/{folder}", read_only=access == "read", subpath=SHARE_FILES
            )
        )
    return out


def share_prefix(plan: Plan) -> str:
    return f"ahi-{plan.install_id}-share-"


def hub_outbox_mounts(plan: Plan, secrets: SecretStore | None) -> list[DesktopMount]:
    """What the hub's worker mounts to take files out of the outboxes: the shared desktop's (step 1). Step 2
    adds ``SRC_OUTBOX_PEOPLE`` at ``HUB_OUTBOX_PEOPLE`` when desktops are per person (V2-ORCA-09); the shared
    outbox stays, so files left there from before are still sent."""
    from manager import components as comp

    out = [DesktopMount(SRC_OUTBOX, HUB_OUTBOX_SHARED, read_only=False)]
    if comp.any_per_person(plan):
        out.append(DesktopMount(SRC_OUTBOX_PEOPLE, HUB_OUTBOX_PEOPLE, read_only=False))
    return out


def farm_inbox_mounts(plan: Plan, secrets: SecretStore | None) -> list[DesktopMount]:
    """What the farm's control-plane mounts to send files to the desktops (B49): the shared desktop's inbox,
    and with a desktop per person, the people's, where each person's folder is named by their login."""
    from manager import components as comp

    out = [DesktopMount(SRC_INBOX, FARM_INBOX_SHARED, read_only=False)]
    if comp.per_person(plan):
        out.append(DesktopMount(SRC_INBOX_PEOPLE, FARM_INBOX_PEOPLE, read_only=False))
    return out

"""Printers, during the install and any time after (B41).

The manager keeps running once the hub is installed, and is where the installation is run from. So printers
are added here rather than verified: the Printers page lists the printers OpenPrintHQ Link sites report (each
by its site and its address there; the 198.18 address the farm reaches it at stays out of sight, B43) and
those already in OpenPrintHQ Farm, and adds one to the farm with what only its
owner knows (a Bambu Lab access code, a PrusaLink password, an OctoPrint or Moonraker API key). That goes
straight to the farm's own API, through its router with the hub's key, and is never kept here, logged or shown
again. A printer Link does not see (one on this machine's network) is added by its address the same way.
"""

import ipaddress
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from manager import components as comp
from manager import link
from manager.errors import InstallerError
from manager.plan import Mode, Plan
from manager.secrets import SecretStore


@dataclass(frozen=True)
class Kind:
    """One kind of printer as the farm connects to it."""

    family: str  # as OpenPrintHQ Link names it
    connection_type: str  # as the farm's engine names it
    title: str
    port: int | None  # the farm's port for it; None for Bambu Lab, which has its own
    secret: str  # the field the owner fills in, or "" for none
    secret_label: str
    secret_required: bool
    secret_help: str


KINDS: dict[str, Kind] = {
    k.family: k
    for k in (
        Kind("bambu", "bambu", "Bambu Lab", None, "access_code", "Access code", True,
             "On the printer's screen, with LAN mode on: Settings, Network (WLAN on the H2 series)."),
        Kind("prusalink", "prusalink", "Prusa (PrusaLink)", 80, "moonraker_api_key", "PrusaLink password",
             True, "On the printer: Settings, Network, PrusaLink."),
        Kind("octoprint", "octoprint", "OctoPrint", 80, "moonraker_api_key", "API key", True,
             "In OctoPrint: Settings, Application Keys (or API)."),
        Kind("moonraker", "klipper", "Klipper (Moonraker)", 7125, "moonraker_api_key", "API key", False,
             "Only if your Moonraker asks for one."),
        Kind("duet", "duet", "Duet (RepRapFirmware)", 80, "", "", False, ""),
    )
}  # fmt: skip

# The model codes Bambu Lab printers announce (DevModel), as people know them.
BAMBU_MODELS = {
    "BL-P001": "X1 Carbon", "3DPrinter-X1-Carbon": "X1 Carbon", "BL-P002": "X1", "3DPrinter-X1": "X1",
    "C13": "X1E", "C11": "P1P", "C12": "P1S", "N7": "P2S", "N1": "A1 mini", "N2S": "A1",
    "O1D": "H2D", "O1C": "H2C", "O1C2": "H2C", "O1S": "H2S",
}  # fmt: skip


def model_name(family: str, model: str) -> str:
    return BAMBU_MODELS.get(model, model) if family == "bambu" else model


# The secret fields the owner may send, and nothing else of theirs.
_SECRET_FIELDS = {"access_code", "moonraker_api_key"}


def available(plan: Plan | None) -> bool:
    return plan is not None and comp.ophq_mode(plan) is Mode.MANAGED


# Said where one is added. Tried on real printers so far: Bambu Lab, a Prusa MK4S through PrusaLink and a
# Snapmaker U1 through Klipper. The farm's own Add a printer marks the same (openprinthq addPrinter.js).
NOT_TESTED = {
    "octoprint": "Not tested yet: nobody has run OpenPrintHQ with a real OctoPrint printer so far.",
    "duet": "Not tested yet: nobody has run OpenPrintHQ with a real Duet printer so far.",
    "moonraker": "Of the Klipper printers, only the Snapmaker U1 has been tried. Others are not tested yet.",
}


def _farm(
    http: Callable[[], httpx.Client],
    secrets: SecretStore,
    method: str,
    body: dict | None = None,
    printer_id: int | None = None,
    params: dict | None = None,
    suffix: str = "",
) -> Any:
    path = "" if printer_id is None else f"{int(printer_id)}{suffix}"
    try:
        with http() as client:
            response = client.request(
                method,
                f"{comp.ophq_internal_url().rstrip('/')}/api/engine/api/v1/printers/{path}",
                headers={"Authorization": f"Bearer {secrets.get(comp.OPHQ_API_KEY)}"},
                json=body,
                params=params,
            )
    except httpx.HTTPError as exc:
        raise InstallerError("OPHQ_UNREACHABLE", f"printers: {type(exc).__name__}") from None
    if method == "POST" and response.status_code in (400, 409, 422):
        raise InstallerError("PRINTER_NOT_ADDED", _say(_detail(response)))
    if method == "DELETE":
        if response.status_code == 404:
            return None  # already gone: what was asked for
        if response.status_code in (400, 403, 409, 422):
            raise InstallerError("PRINTER_NOT_REMOVED", _say(_detail(response)))
        if response.status_code not in (200, 202, 204):
            raise InstallerError("OPHQ_API_REFUSED", f"printers answered {response.status_code}")
        return None
    if response.status_code not in (200, 201):
        raise InstallerError("OPHQ_API_REFUSED", f"printers answered {response.status_code}")
    return response.json()


def _detail(response: httpx.Response) -> Any:
    try:
        return response.json().get("detail")
    except (ValueError, AttributeError):
        return response.text[:300]


def _say(detail: Any) -> str:
    """The farm's own reason, in one line, without echoing anything the owner typed."""
    if isinstance(detail, list):
        detail = "; ".join(str(d.get("msg", d)) if isinstance(d, dict) else str(d) for d in detail)
    return str(detail or "the farm refused it")[:300]


def listed(http: Callable[[], httpx.Client], secrets: SecretStore) -> list[dict]:
    """The printers in the farm, as its API lists them."""
    found = _farm(http, secrets, "GET")
    return found if isinstance(found, list) else found.get("printers", [])


def states(http: Callable[[], httpx.Client], secrets: SecretStore) -> list[dict[str, Any]]:
    """What each printer is doing now: its name, whether the farm is connected to it, and its state."""
    out = []
    for printer in listed(http, secrets):
        now = _farm(http, secrets, "GET", printer_id=printer["id"], suffix="/status")
        out.append(
            {
                "name": str(printer.get("name") or printer["id"]),
                "connected": bool(now.get("connected")),
                "state": str(now.get("state") or "").upper(),
            }
        )
    return out


def _in_farm(found: list[dict]) -> dict[str, dict]:
    return {str(p.get("ip_address")): p for p in found if p.get("ip_address")}


def view(plan: Plan, http: Callable[[], httpx.Client], secrets: SecretStore) -> dict[str, Any]:
    """What the Printers page shows: the printers in the farm, the printers the Link sites see (each marked
    when it is in the farm already), and the kinds a printer can be added as."""
    farm = _farm(http, secrets, "GET")
    farm = farm if isinstance(farm, list) else farm.get("printers", [])
    by_address = _in_farm(farm)
    seen: list[dict[str, Any]] = []
    sites: list[dict[str, Any]] = []
    sites_known = False
    if comp.link_mode(plan) is Mode.MANAGED and secrets.has(comp.LINK_ADMIN_TOKEN):
        try:
            status = link.status(http, secrets)
            sites_known = True
        except InstallerError:
            status = {"sites": []}
        # What OrcaSlicer in the browser calls each printer, to print to it directly (B46).
        desk = link.printer_names(status) if comp.orcaslicer_mode(plan) is Mode.MANAGED else {}
        for site in status.get("sites", []):
            printers = site.get("printers", [])
            there = {str(p.get("overlay") or "") for p in printers}
            sites.append(
                {
                    "id": site.get("id"),
                    "name": site.get("name"),
                    "connected": bool(site.get("connected")),
                    "paired_at": site.get("paired_at"),
                    # The farm's printers there, by name: what removing the site takes offline (V2-LINK-08).
                    "in_farm": [str(p.get("name")) for a, p in by_address.items() if a in there],
                }
            )
            # One printer at one address: an entry that stopped answering when a newer one for the same
            # printer took over (its serial heard later) is left out.
            answering = {(p.get("family"), p.get("ip")) for p in printers if p.get("online")}
            for p in printers:
                if not p.get("online") and (p.get("family"), p.get("ip")) in answering:
                    continue
                address = str(p.get("overlay") or "")
                family = str(p.get("family") or "")
                model = model_name(family, str(p.get("model") or ""))
                added = by_address.get(address)
                seen.append(
                    {
                        "address": address,
                        "family": family,
                        "kind": KINDS[family].title if family in KINDS else family,
                        "name": p.get("name") or model,
                        "model": model,
                        "serial": p.get("serial") or "",
                        # By its site (B45); its address there only for troubleshooting.
                        "where": f"at {site.get('name')}",
                        "found_at": str(p.get("ip") or ""),
                        "orcaslicer_name": desk.get(address, ""),
                        "online": bool(p.get("online")) and bool(site.get("connected")),
                        "can_add": family in KINDS,
                        "in_farm": added.get("name") if added else None,
                        "in_farm_id": added.get("id") if added else None,
                    }
                )
    titles = {k.connection_type: k.title for k in KINDS.values()}
    return {
        "farm": [
            {
                "id": p.get("id"),
                "name": p.get("name"),
                "address": p.get("ip_address"),
                "connection_type": p.get("connection_type"),
                "kind": titles.get(p.get("connection_type"), p.get("connection_type")),
            }
            for p in farm
        ],
        "seen": seen,
        "sites": sites,
        # Whether the Link server answered: only then is a printer at none of its sites known to be at none.
        "sites_known": sites_known,
        "kinds": [
            {
                "family": k.family,
                "title": k.title,
                "secret_label": k.secret_label,
                "secret_required": k.secret_required,
                "secret_help": k.secret_help,
                "needs_serial": k.family == "bambu",
                "not_tested": NOT_TESTED.get(k.family, ""),
            }
            for k in KINDS.values()
        ],
    }


def _address(value: str) -> str:
    value = value.strip()
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError:
        raise InstallerError("PRINTER_ADDRESS_INVALID", value[:60]) from None


def body(
    family: str, address: str, name: str = "", serial: str = "", model: str = "", secret: str = ""
) -> dict:
    """The farm's request for one printer."""
    kind = KINDS.get(family)
    if kind is None:
        raise InstallerError("PRINTER_KIND_UNKNOWN", family[:40])
    name = name.strip()[:100] or kind.title
    out: dict[str, Any] = {
        "connection_type": kind.connection_type,
        "name": name,
        "ip_address": _address(address),
    }
    if kind.port is not None:
        out["moonraker_port"] = kind.port
    if model.strip():
        out["model"] = model.strip()[:100]
    if family == "bambu":
        if not serial.strip():
            raise InstallerError("PRINTER_DETAIL_MISSING", "a Bambu Lab printer needs its serial number")
        out["serial_number"] = serial.strip().upper()
    secret = secret.strip()
    if kind.secret and secret:
        out[kind.secret] = secret
    elif kind.secret_required:
        raise InstallerError(
            "PRINTER_DETAIL_MISSING", f"a {kind.title} printer needs its {kind.secret_label.lower()}"
        )
    return out


def remove(http: Callable[[], httpx.Client], secrets: SecretStore, printer_id: Any) -> dict[str, Any]:
    """Removes one printer from the farm, by the farm's id for it, whatever its kind. Its print history stays
    in the farm (``delete_archives=false``); its queued jobs go back to the unassigned pool. Nothing on the
    printer changes. One that is already gone counts as removed."""
    try:
        wanted = int(printer_id)
    except (TypeError, ValueError):
        raise InstallerError("PRINTER_NOT_REMOVED", "no such printer in the farm") from None
    if wanted <= 0:
        raise InstallerError("PRINTER_NOT_REMOVED", "no such printer in the farm")
    farm = _farm(http, secrets, "GET")
    farm = farm if isinstance(farm, list) else farm.get("printers", [])
    found = next((p for p in farm if str(p.get("id")) == str(wanted)), None)
    _farm(http, secrets, "DELETE", printer_id=wanted, params={"delete_archives": "false"})
    return {"id": wanted, "name": (found or {}).get("name"), "address": (found or {}).get("ip_address")}


def add(http: Callable[[], httpx.Client], secrets: SecretStore, request: dict) -> dict[str, Any]:
    """Adds one printer to the farm. Returns the farm's id and name for it; the secret is not kept."""
    made = _farm(http, secrets, "POST", body(**request))
    return {"id": made.get("id"), "name": made.get("name"), "address": made.get("ip_address")}

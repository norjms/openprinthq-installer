"""The install API, ``/api/v1/install/`` (V1-MGR-04).

The interview is a state machine over the plan; this is its only interface, and the UI is only a client
of it. The paths and request bodies here carry the stability guarantee in ``docs/install-api.md``: within
version 1, nothing is removed or renamed, and new fields are optional.

Every call returns the whole state, so a client never has to piece it together. Secrets go in and never
come out: the state says only which are set.
"""

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from manager.api.patient import patiently
from manager.errors import InstallerError
from manager.installer import Installer
from manager.interview import ComponentChoice, ExpressAnswers, Stage

PREFIX = "/api/v1/install"
SAFE = {"GET", "HEAD", "OPTIONS"}


def _license_accepted(request: Request) -> None:
    """Until the license agreement is accepted, nothing under the install API changes anything (B9).
    Reading is open, so the screens can show the agreement and the state."""
    if request.method in SAFE or request.scope["path"] == f"{PREFIX}/license/accept":
        return
    if not request.app.state.installer.license_accepted():
        raise InstallerError("LICENSE_NOT_ACCEPTED", f"{request.method} {request.scope['path']}")


router = APIRouter(prefix=PREFIX, tags=["install"], dependencies=[Depends(_license_accepted)])


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LicenseIn(_Body):
    version: str = Field(min_length=1, max_length=20)


class PreflightIn(_Body):
    printer_address: str | None = Field(default=None, max_length=255)


class AccessIn(_Body):
    away_from_home: bool
    hub_hostname: str = Field(min_length=1, max_length=253)
    # The shop's name (B27): asked here, beside the hub's name, since round 39.
    shop_name: str = Field(min_length=1, max_length=120)


class ComponentsIn(_Body):
    answers: dict[str, ComponentChoice]
    # The optional crafts (V2-CRAFT-01). Left out, the crafts already chosen stay.
    crafts: list[Literal["laser", "sublimation", "graphic_art"]] | None = Field(default=None, max_length=3)
    # What may move between people's computers and the desktops (V2-APPS-09). Left out, it stays.
    desktop_files: Literal["both", "download", "upload", "off"] | None = None


class StepIn(_Body):
    values: dict[str, str] = Field(default_factory=dict)


class BackIn(_Body):
    stage: Stage


class BackupIn(_Body):
    tier: str = Field(default="full", max_length=20)
    # Whether this backup copies the model files too; None: as chosen for the nightly ones.
    models: bool | None = None
    # The word for the same before 2026.12.31, when a backup could hold the whole library itself.
    include_library: bool | None = None


class ModelsIn(_Body):
    on: bool


class Credentials(_Body):
    """For a bucket or an SFTP server the installer has no credentials for yet, as on a new machine."""

    access_key: str = Field(default="", max_length=1024)
    secret_key: str = Field(default="", max_length=1024)
    password: str = Field(default="", max_length=1024)


class BackupFolderIn(_Body):
    folder: str = Field(min_length=1, max_length=1024)
    move: bool
    credentials: Credentials = Field(default_factory=Credentials)


class ListIn(_Body):
    folder: str = Field(min_length=1, max_length=1024)
    credentials: Credentials = Field(default_factory=Credentials)


class RestoreSourceIn(_Body):
    folder: str = Field(min_length=1, max_length=1024)
    name: str = Field(min_length=1, max_length=255)
    passphrase: str = Field(min_length=1, max_length=1024)
    credentials: Credentials = Field(default_factory=Credentials)


class DesktopsIn(BaseModel):
    desktops: Literal["shared", "per-person"]


class CraftsIn(BaseModel):
    crafts: list[Literal["laser", "sublimation", "graphic_art"]] = Field(max_length=3)


class ShareRemoveIn(BaseModel):
    name: str = Field(max_length=200)


class RestoreIn(RestoreSourceIn):
    hostnames: dict[str, str] = Field(default_factory=dict)
    confirm: bool = False
    # Go on although the copies of the model files cannot be read (V1-BACK-09).
    without_models: bool = False


class WatchIn(_Body):
    on: bool


class FollowIn(_Body):
    folder: str = Field(min_length=1, max_length=1024)
    passphrase: str = Field(min_length=1, max_length=1024)
    credentials: Credentials = Field(default_factory=Credentials)
    confirm: bool = False


class OtherOffIn(_Body):
    other_is_off: bool = False


def _installer(request: Request) -> Installer:
    return request.app.state.installer


@router.get("/state")
def get_state(request: Request) -> dict[str, Any]:
    return _installer(request).view()


@router.get("/license")
def get_license(request: Request) -> dict[str, Any]:
    """The installer's license agreement, the open-source software it can set up with each one's license,
    and this installation's acceptance, if any (B9)."""
    return _installer(request).license_view()


@router.post("/license/accept")
def accept_license(body: LicenseIn, request: Request) -> dict[str, Any]:
    """Accepts the agreement of this version, once per installation. The record says through which sign-in."""
    by = "api token" if request.headers.get("authorization") else "browser session"
    return _installer(request).accept_license(body.version, by)


@router.post("/preflight")
def run_preflight(body: PreflightIn, request: Request) -> dict[str, Any]:
    return _installer(request).preflight(body.printer_address)


@router.post("/preflight/continue")
def continue_preflight(request: Request) -> dict[str, Any]:
    return _installer(request).continue_preflight()


@router.post("/access")
def answer_access(body: AccessIn, request: Request) -> dict[str, Any]:
    return _installer(request).answer_access(body.away_from_home, body.hub_hostname, body.shop_name)


@router.post("/components")
def answer_components(body: ComponentsIn, request: Request) -> dict[str, Any]:
    return _installer(request).answer_components(body.answers, body.crafts, body.desktop_files)


@router.post("/accounts/seen")
def see_accounts(request: Request) -> dict[str, Any]:
    return _installer(request).see_accounts()


@router.post("/steps/{step_id}/verify")
def verify_step(step_id: str, body: StepIn, request: Request) -> dict[str, Any]:
    return _installer(request).verify_step(step_id, body.values)


@router.post("/steps/{step_id}/defer")
def defer_step(step_id: str, request: Request) -> dict[str, Any]:
    return _installer(request).defer_step(step_id)


@router.post("/back")
def go_back(body: BackIn, request: Request) -> dict[str, Any]:
    return _installer(request).go_back(body.stage)


@router.post("/apply", status_code=202)
def start_apply(request: Request) -> dict[str, Any]:
    return _installer(request).start_apply()


@router.post("/express", status_code=202)
def express(body: ExpressAnswers, request: Request) -> dict[str, Any]:
    """The express install (B47): every component, and everything the install needs, from one page. Where it
    stops, the step-by-step screens carry on."""
    return _installer(request).express(body)


@router.post("/update", status_code=202)
def apply_update(request: Request) -> dict[str, Any]:
    """Applies this installer's build to the installation, keeping its data (B50)."""
    return _installer(request).apply_update()


@router.post("/release/check")
def check_release(request: Request) -> dict[str, Any]:
    """Reads the release trains now (V2-TRAIN-03)."""
    return {"release": _installer(request).updater.check()}


@router.post("/release/install", status_code=202)
def install_release(request: Request) -> dict[str, Any]:
    """Updates to the chosen train's release, backed up first and undone if it fails (V2-TRAIN-05)."""
    return {"release": _installer(request).updater.start(automatic=False)}


@router.post("/orcaslicer/desktops", status_code=202)
def change_desktops(body: DesktopsIn, request: Request) -> dict[str, Any]:
    """One OrcaSlicer desktop for everyone, or one for each person, after the install (V2-ORCA-09)."""
    return _installer(request).change_desktops(body.desktops)


class AppsIn(BaseModel):
    # Every desktop app to have, by id, each with who uses its desktops (V2-APPS-04).
    apps: dict[str, Literal["shared", "per-person"]] = Field(max_length=16)


@router.post("/apps", status_code=202)
def change_apps(body: AppsIn, request: Request) -> dict[str, Any]:
    """The desktop apps after the install (V2-APPS-04): each added is started, each left out is taken away."""
    return _installer(request).change_apps(body.apps)


class SigninsIn(BaseModel):
    # Whether the shared desktops share one set of web sign-ins (OPHQ-163).
    shared: bool


@router.put("/signins", status_code=202)
def change_signins(body: SigninsIn, request: Request) -> dict[str, Any]:
    """Whether the shared desktops share web sign-ins (OPHQ-163): applied again when it changes."""
    return _installer(request).change_signins(body.shared)


class HostnameIn(BaseModel):
    # The hub's new name, such as hub.example.org (OPHQ-69).
    hostname: str = Field(min_length=1, max_length=253)
    # Also when this machine can't find the name.
    anyway: bool = False
    # Where the hub is used, corrected with its name while the first installation has not finished.
    away_from_home: bool | None = None


@router.put("/hostname", status_code=202)
def change_hostname(body: HostnameIn, request: Request) -> dict[str, Any]:
    """The hub's name after the install (OPHQ-69): applied again with everything that carries it."""
    return _installer(request).change_hostname(body.hostname, body.anyway, body.away_from_home)


class DesktopFilesIn(BaseModel):
    # What may move between people's computers and the desktops (V2-APPS-09).
    files: Literal["both", "download", "upload", "off"]


@router.put("/desktop-files", status_code=202)
def change_desktop_files(body: DesktopFilesIn, request: Request) -> dict[str, Any]:
    """What the desktops' file panel may do (V2-APPS-09): applied again when it changes, then told to the
    hub."""
    return _installer(request).change_desktop_files(body.files)


class ParkingIn(BaseModel):
    # Minutes with nobody on a desktop before it is parked; 0 is never (V2-APPS-07).
    minutes: int


@router.put("/parking")
def change_parking(body: ParkingIn, request: Request) -> dict[str, Any]:
    """When desktops nobody has open are parked (V2-APPS-07)."""
    return {"parking": _installer(request).parking.set_minutes(body.minutes)}


@router.post("/crafts", status_code=202)
def change_crafts(body: CraftsIn, request: Request) -> dict[str, Any]:
    """The optional crafts after the install (V2-CRAFT-04): Laser Crafting installs or removes its tools."""
    return _installer(request).change_crafts(body.crafts)


@router.post("/orcaslicer/update/check")
def check_orcaslicer(request: Request) -> dict[str, Any]:
    """Look for a newer OrcaSlicer now (V2-ORCA-17); the manager also looks every 12 hours."""
    return {"orcaslicer_update": _installer(request).check_orcaslicer(force=True)}


@router.post("/orcaslicer/update", status_code=202)
def accept_orcaslicer(request: Request) -> dict[str, Any]:
    """Install the newer OrcaSlicer on offer, for the desktop and the farm's slicing service (V2-ORCA-17)."""
    return _installer(request).accept_orcaslicer()


@router.get("/orcaslicer/shares")
def orcaslicer_shares(request: Request) -> dict[str, Any]:
    """The hub's shared folders and those with files here, for removing the files of one (V2-ORCA-12)."""
    return _installer(request).desktops.shares_view()


@router.post("/orcaslicer/shares/{slug}/remove")
def remove_orcaslicer_share(slug: str, body: ShareRemoveIn, request: Request) -> dict[str, Any]:
    """Remove a shared folder's files for good, after the owner typed its name (V2-ORCA-12)."""
    return _installer(request).desktops.remove_share(slug, body.name)


@router.get("/apply")
def apply_progress(request: Request) -> dict[str, Any]:
    return _installer(request).store.load_apply() or {"state": "not started", "phases": []}


@router.get("/proxy-config/{kind}", response_class=PlainTextResponse)
def proxy_config(kind: str, request: Request) -> PlainTextResponse:
    """Configuration for an existing proxy: caddy, nginx, traefik, or npm for written steps (V1-PROXY-02)."""
    from manager.proxyconf import KINDS

    text = _installer(request).proxy_config(kind)
    filename = KINDS[kind][1]
    return PlainTextResponse(text, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.post("/auth/password-link")
def auth_password_link(request: Request) -> dict[str, Any]:
    """A one-time link to the hub's own page where the owner chooses the password of their login
    password (V1-AUTH-06): ``{"link": ..., "expires_in_minutes": 30}``. The installer never sees the password,
    and the link is handed back only, never stored or logged."""
    return _installer(request).password_link()


@router.post("/store/password-link")
def store_password_link(request: Request) -> dict[str, Any]:
    """A one-time link to WordPress's own page where the owner chooses the store administrator's password
    (V2-STORE-07): ``{"link": ..., "expires_in_minutes": ..., "user": ...}``. Handed back only, never
    stored."""
    return _installer(request).store_password_link()


@router.post("/addons/{companion}/key")
def addon_key(companion: str, request: Request) -> dict[str, Any]:
    """A key in the hub for a companion, the OrcaSlicer add-on or the phone app (V2-ADD-01):
    ``{"key": ..., "hub": ..., "name": ...}``. Shown once: handed back only, never stored or logged."""
    return _installer(request).addon_key(companion)


class PrinterIn(_Body):
    family: str
    name: str = ""
    address: str
    serial: str = ""
    model: str = ""
    # The access code, password or API key: passed to the farm, never stored or logged.
    secret: str = ""


@router.get("/printers")
def printers(request: Request) -> dict[str, Any]:
    """The printers in OpenPrintHQ Farm and those OpenPrintHQ Link sees (B41)."""
    return _installer(request).printers_view()


@router.post("/printers")
def add_printer(body: PrinterIn, request: Request) -> dict[str, Any]:
    """Adds a printer to OpenPrintHQ Farm (B41): ``{"added": {...}, "printers": {...}}``."""
    return _installer(request).add_printer(body.model_dump())


@router.delete("/printers/{printer_id}")
def remove_printer(printer_id: int, request: Request) -> dict[str, Any]:
    """Removes a printer from OpenPrintHQ Farm (V2-PRINT-04): ``{"removed": {...}, "printers": {...}}``.
    Its print history stays in the farm."""
    return _installer(request).remove_printer(printer_id)


@router.post("/link/pairing-code")
def link_pairing_code(request: Request) -> dict[str, Any]:
    """A one-time code for a printer site to pair with OpenPrintHQ Link (B33): ``{"key": ..., "hub": ...,
    "command": ..., "expires_in_minutes": 30}``. Handed back only, never stored or logged."""
    return _installer(request).link_pairing_code()


@router.delete("/link/sites/{site_id}")
def remove_link_site(site_id: str, request: Request) -> dict[str, Any]:
    """Ends a printer site's access (V2-LINK-08): ``{"removed": {"id": ...}, "printers": {...}}``. Its
    connection drops at once and its key is refused from then on. Its printers stay in the farm."""
    return _installer(request).remove_link_site(site_id)


class StoreUpdateIn(_Body):
    include_major: bool = False


@router.post("/store/updates")
def store_update(body: StoreUpdateIn, request: Request) -> dict[str, Any]:
    """Checks the store and applies its updates now, the major ones too when asked (V2-UPD-01, V2-UPD-02)."""
    return _installer(request).store_update(include_major=body.include_major)


@router.post("/store/updates/rollback")
def store_rollback(request: Request) -> dict[str, Any]:
    """Puts the store back to the snapshot taken before its last update (V2-UPD-02)."""
    return _installer(request).store_rollback()


@router.get("/store-connector", response_class=PlainTextResponse)
def store_connector(request: Request) -> PlainTextResponse:
    """The hub's connector for an existing WooCommerce, made for this hub, as a must-use plugin
    (V2-STORE-08)."""
    from manager.store import CONNECTOR_FILE

    return PlainTextResponse(
        _installer(request).store_connector(),
        headers={"Content-Disposition": f'attachment; filename="{CONNECTOR_FILE}"'},
    )


@router.get("/ca.crt")
def ca_certificate(request: Request) -> Response:
    """This installation's own certificate authority, to trust on devices that use the hub at home
    (V1-PROXY-05). The certificate only: its key never leaves the secret store."""
    pem = _installer(request).ca_certificate()
    return Response(
        pem,
        media_type="application/x-x509-ca-cert",
        headers={"Content-Disposition": 'attachment; filename="artisanhub-ca.crt"'},
    )


# The machine itself (V2-MACH-01 to V2-MACH-03)


@router.get("/machine")
def machine(request: Request) -> dict[str, Any]:
    """The machine's system, the updates waiting for it, and whether it needs a restart."""
    return _installer(request).machine.status()


@router.post("/machine/check")
def check_machine(request: Request) -> dict[str, Any]:
    """The same, after reading the system's package lists again."""
    return _installer(request).machine.check()


@router.post("/machine/update", status_code=202)
def update_machine(request: Request) -> dict[str, Any]:
    """Install the system's updates. Refused while a printer prints."""
    return _installer(request).machine.update()


@router.post("/machine/restart", status_code=202)
def restart_machine(request: Request) -> dict[str, Any]:
    """Restart the machine. Refused while a printer prints."""
    return _installer(request).machine.restart()


# Backups and restores (V1-BACK-01 to V1-BACK-07)


@router.get("/backups")
def backup_status(request: Request) -> dict[str, Any]:
    return _installer(request).backup_view()


@router.get("/backups/list")
def list_backups(request: Request, folder: str | None = None) -> dict[str, Any]:
    return _installer(request).list_backups(folder)


@router.post("/backups/list")
def list_backups_at(body: ListIn, request: Request) -> dict[str, Any]:
    """The same listing, with credentials for a bucket or an SFTP server, which never go in a URL."""
    return _installer(request).list_backups(body.folder, body.credentials.model_dump())


@router.post("/backups", status_code=202)
def start_backup(body: BackupIn, request: Request) -> dict[str, Any]:
    return _installer(request).start_backup(
        body.tier, body.include_library if body.models is None else body.models
    )


@router.post("/backups/models")
def backup_models(body: ModelsIn, request: Request) -> dict[str, Any]:
    """Whether the nightly backup copies the model files (V1-BACK-09)."""
    return _installer(request).set_backup_models(body.on)


@router.post("/backups/folder")
def change_backup_folder(body: BackupFolderIn, request: Request) -> Any:
    change = _installer(request).change_backup_folder
    return patiently(lambda: change(body.folder, body.move, body.credentials.model_dump()))


@router.post("/restore/check")
def restore_check(body: RestoreSourceIn, request: Request) -> Any:
    check = _installer(request).restore_check
    return patiently(lambda: check(body.folder, body.name, body.passphrase, body.credentials.model_dump()))


@router.post("/restore", status_code=202)
def restore(body: RestoreIn, request: Request) -> Any:
    start = _installer(request).restore
    return patiently(
        lambda: start(
            body.folder, body.name, body.passphrase, body.hostnames, body.confirm,
            credentials=body.credentials.model_dump(), without_models=body.without_models,
        )
    )  # fmt: skip


# A standby server (V2-STBY-01 to V2-STBY-08)


@router.get("/standby")
def standby(request: Request) -> dict[str, Any]:
    return _installer(request).standby.view()


@router.post("/standby/watch")
def standby_watch(body: WatchIn, request: Request) -> dict[str, Any]:
    """On the main server: keep a standby server ready, or stop."""
    return _installer(request).standby.watch(body.on)


@router.post("/standby/follow")
def standby_follow(body: FollowIn, request: Request) -> Any:
    """Makes this machine the standby of the hub whose backups are there."""
    follow = _installer(request).standby.follow
    return patiently(
        lambda: follow(body.folder, body.passphrase, body.credentials.model_dump(), body.confirm)
    )


@router.post("/standby/check", status_code=202)
def standby_check(request: Request) -> dict[str, Any]:
    return _installer(request).standby.check_now()


@router.post("/standby/leave")
def standby_leave(request: Request) -> dict[str, Any]:
    return _installer(request).standby.leave()


@router.post("/standby/take-over", status_code=202)
def standby_take_over(body: OtherOffIn, request: Request) -> Any:
    """Runs the hub on this machine from its newest copy. Refused while the main server answers."""
    take_over = _installer(request).standby.take_over
    return patiently(lambda: take_over(body.other_is_off))


@router.post("/standby/run-here")
def standby_run_here(body: OtherOffIn, request: Request) -> dict[str, Any]:
    """Runs the hub on this machine again after another server took it over."""
    return _installer(request).standby.run_here(body.other_is_off)

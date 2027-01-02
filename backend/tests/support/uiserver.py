"""A manager for the UI tests: the real API and interview, over the fake driver, hub, database and
LLDAP of the unit tests. The UI is tested against the real state machine without touching Docker.

    python -m tests.support.uiserver [--port 18368]

Only this server has the test route ``POST /__test/scenario/{name}``, which starts a scenario afresh:
``first-run`` (the license agreement not yet accepted), ``offline`` (the same, with the record service out
of reach until ``POST /__test/record-service/up``, B19), ``fresh`` (accepted, nothing answered),
``store-updates`` (installed with a store whose updates wait),
``update`` (installed by an older build, B50), ``orca-desktops`` (installed with one
OrcaSlicer desktop everyone shares), ``summary`` (installed, with steps pending;
``POST /__test/use-app-keys`` then marks the companions' keys used), ``link`` (installed with
OpenPrintHQ Farm, whose the Link server reports a connected site with one printer, B33), ``restore`` (a fresh
manager on a machine holding a backup), ``apply-progress`` (an install under way, B10), ``apply-wait`` (an
install waiting on the hub, whose report stays at 4 seconds, B20), ``name-failed`` and ``install-failed`` (an
apply that failed) and ``apply-gap`` (installed, read first
as an apply just done). It is never part of the manager itself.

The installer's sign-in is the real one (V1-MGR-06): the server starts signed out, and the test route
``POST /__test/signin-code`` hands out a one-time code, as ``signin-link`` does on a real host, so a test
can sign in through the screens' own call.
"""

import argparse
import tempfile
from pathlib import Path

import httpx
from fastapi import FastAPI

from manager import interview as iv
from manager.config import Settings
from manager.errors import InstallerError
from manager.interview import ComponentChoice
from manager.main import create_app
from manager.steps.base import StepContext
from tests.support.backup import put_files
from tests.support.records import FakeRecordService, attach
from tests.support.v1 import (
    FakeHub,
    FakeLldap,
    FakePostgres,
    all_images_present,
    make_installer,
)

SPOOLMAN = "http://spoolman.test:7912"
DB_HOST, DB_PASSWORD = "db.test", "a-long-database-password"
BACKUP_FOLDER, BACKUP_PASSPHRASE = "/srv/artisanhub-backups", "correct horse battery staple"


FARM_PRINTERS: list[dict] = []
SITES_GONE: set[str] = set()


def _http(request: httpx.Request) -> httpx.Response:
    if str(request.url) == f"{SPOOLMAN}/api/v1/info":
        return httpx.Response(200, json={"version": "0.27.1"})
    if request.url.host == "openprinthq-router" and request.url.path.endswith("/api/engine/api/v1/printers/"):
        # OpenPrintHQ Farm's printers (B41): what the scenario added, and the farm adding one.
        if request.method == "POST":
            import json as _json

            body = _json.loads(request.content)
            made = {"id": len(FARM_PRINTERS) + 1, "name": body["name"], "ip_address": body["ip_address"],
                    "connection_type": body["connection_type"]}  # fmt: skip
            FARM_PRINTERS.append(made)
            return httpx.Response(200, json=made)
        return httpx.Response(200, json=FARM_PRINTERS)
    if request.url.host == "link-server" and request.url.path == "/api/pairing-codes":
        return httpx.Response(200, json={"code": "KX7P-29QD-MV4A"})
    if request.url.host == "link-server" and request.method == "DELETE":
        SITES_GONE.add(request.url.path.rsplit("/", 1)[1])
        return httpx.Response(200, json={"removed": True})
    if request.url.host == "link-server" and request.url.path == "/api/status":
        printer = {
            "overlay": "198.18.0.1",
            "ip": "192.0.2.60",
            "family": "bambu",
            "name": "P1S",
            "serial": "01P00A1",
            "online": True,
        }
        home = {"id": "a1", "name": "Home", "connected": True, "printers": [printer],
                "paired_at": "2026-12-01T18:00:00Z"}  # fmt: skip
        return httpx.Response(200, json={"sites": [s for s in [home] if s["id"] not in SITES_GONE]})
    raise httpx.ConnectError("connection refused", request=request)


def _installer(root: Path, driver=None, hub=None, license_accepted=True):
    pg = FakePostgres()
    pg.roles["artisanhub"] = (DB_PASSWORD, False)
    pg.databases["artisanhub"] = "artisanhub"
    hub = hub or FakeHub()
    hub.reachable.add(SPOOLMAN)
    installer, driver, hub, pg = make_installer(
        root,
        driver=driver,
        hub=hub,
        pg=pg,
        auth=FakeLldap(),
        license_accepted=license_accepted,
    )
    plain = installer._step_context  # noqa: SLF001

    def ctx(inst):
        base: StepContext = plain(inst)
        base.http = lambda: httpx.Client(transport=httpx.MockTransport(_http))
        return base

    installer._step_context = ctx  # noqa: SLF001
    return installer, driver, hub


def _to_summary(installer) -> None:
    installer.preflight(None)
    installer.answer_access(False, "hub.workshop.lan", "Test workshop")
    installer.continue_preflight()
    installer.answer_components(
        {n: ComponentChoice(choice="need") for n in ("database", "spoolman", "auth", "proxy")}
    )
    installer.start_apply(background=False)


def scenario(app: FastAPI, name: str) -> dict:
    root = Path(tempfile.mkdtemp(prefix=f"ahi-ui-{name}-"))
    if name == "first-run":
        installer, _, _ = _installer(root / "m", license_accepted=False)
    elif name == "offline":
        installer, _, _ = _installer(root / "m", license_accepted=False)
        app.state.records = attach(installer, FakeRecordService(up=False))
    elif name == "fresh":
        installer, _, _ = _installer(root / "m")
    elif name == "summary":
        installer, _, hub = _installer(root / "m")
        _to_summary(installer)
        app.state.hub = hub
    elif name == "update":
        # Installed by an older build (B50): one container is not what this build makes.
        from dataclasses import replace

        from manager.driver.base import SPEC_LABEL

        installer, driver, hub = _installer(root / "m")
        _to_summary(installer)
        app.state.hub = hub
        c = next(iter(sorted(driver.containers.values(), key=lambda c: c.spec.name)))
        labels = {**c.spec.label_dict(), SPEC_LABEL: "an-older-build"}
        c.spec = replace(c.spec, labels=tuple(sorted(labels.items())))
    elif name == "link":
        FARM_PRINTERS.clear()
        SITES_GONE.clear()
        from tests.test_v1_ophq import FakeControlPlane

        installer, _, hub = _installer(root / "m")
        installer._apply_overrides["ophq_client"] = FakeControlPlane().client  # noqa: SLF001
        installer.preflight(None)
        installer.answer_access(False, "hub.workshop.lan", "Test workshop")
        installer.continue_preflight()
        need = ComponentChoice(choice="need")
        installer.answer_components(
            {"database": need, "spoolman": need, "auth": need, "proxy": need, "openprinthq": need}
        )
        installer.start_apply(background=False)
        app.state.hub = hub
    elif name == "store-updates":
        # Installed with the store the installer runs, WordPress with a minor release and WooCommerce with a
        # major one waiting (V2-UPD-01).
        from tests.test_v2_store import shop
        from tests.test_v2_store_updates import FakeUpdates

        installer, _, hub = _installer(root / "m")
        hub.reachable.add("https://shop.workshop.lan")
        installer._apply_overrides["wp_cli"] = FakeUpdates(woo_to="11.3.0")  # noqa: SLF001
        installer.preflight(None)
        installer.answer_access(False, "hub.workshop.lan", "Test workshop")
        installer.continue_preflight()
        need = ComponentChoice(choice="need")
        installer.answer_components(
            {
                "database": need,
                "spoolman": ComponentChoice(choice="need"),
                "auth": need,
                "proxy": need,
                "store": shop(hostname="shop.workshop.lan", store_public=False),
            }  # fmt: skip
        )
        installer.start_apply(background=False)
    elif name == "orca-update":
        # Installed with the shared OrcaSlicer desktop; OrcaSlicer's latest release is newer (V2-ORCA-17).
        # 9.9.9 stays newer than whatever this build pins: a real coming release would be pinned one day, and
        # then nothing is on offer here.
        from manager import components as comp
        from manager.plan.models import OrcaSlicerPins

        installer, driver, hub = _installer(root / "m")
        driver.images.add(comp.ORCASLICER_DESKTOP_IMAGE)
        installer._apply_overrides["orca_fetch"] = lambda: OrcaSlicerPins(  # noqa: SLF001
            version="9.9.9",
            desktop_tag="9.9.9-ls99",
            desktop_image="ghcr.io/norjms/openprinthq-orcaslicer:9.9.9-ls99@sha256:" + "a" * 64,
            slicer_image="ghcr.io/norjms/openprinthq-farm-slicer:9.9.9@sha256:" + "b" * 64,
        )
        installer.preflight(None)
        installer.answer_access(False, "hub.workshop.lan", "Test workshop")
        installer.continue_preflight()
        need = ComponentChoice(choice="need")
        installer.answer_components(
            {
                "database": need,
                "spoolman": need,
                "proxy": need,
                "orcaslicer": ComponentChoice(choice="need", orcaslicer_desktops="shared"),
            }
        )
        installer.start_apply(background=False)
        app.state.hub = hub
    elif name == "machine":
        # Installed on Ubuntu with three updates waiting, which install and then want a restart (V2-MACH-01).
        from tests.support.machine import FakeMachine

        installer, driver, _ = _installer(root / "m")
        _to_summary(installer)
        FakeMachine(driver, looks=2)
    elif name == "orca-desktops":
        # Installed with one OrcaSlicer desktop everyone shares, on a machine that can give each person one
        # (V2-ORCA-09).
        from manager import components as comp

        installer, driver, hub = _installer(root / "m")
        driver.images.add(comp.ORCASLICER_DESKTOP_IMAGE)
        installer.preflight(None)
        installer.answer_access(False, "hub.workshop.lan", "Test workshop")
        installer.continue_preflight()
        need = ComponentChoice(choice="need")
        installer.answer_components(
            {
                "database": need,
                "spoolman": need,
                "proxy": need,
                "orcaslicer": ComponentChoice(choice="need", orcaslicer_desktops="shared"),
            }
        )
        installer.start_apply(background=False)
    elif name == "orca-shares":
        # Installed with a desktop for each person, and the hub's shared folders: one in use, one the hub
        # marked for removal whose files are here, one marked that never had files (V2-ORCA-12).
        from manager import components as comp
        from manager.driver.base import INSTALL_LABEL

        installer, driver, hub = _installer(root / "m")
        driver.images.add(comp.ORCASLICER_DESKTOP_IMAGE)
        installer.preflight(None)
        installer.answer_access(False, "hub.workshop.lan", "Test workshop")
        installer.continue_preflight()
        need = ComponentChoice(choice="need")
        installer.answer_components(
            {
                "database": need,
                "spoolman": need,
                "proxy": need,
                "orcaslicer": ComponentChoice(choice="need", orcaslicer_desktops="per-person"),
            }
        )
        installer.start_apply(background=False)
        plan = installer.load().plan
        for slug in ("production", "old-jigs"):
            driver.create_volume(f"ahi-{plan.install_id}-share-{slug}", {INSTALL_LABEL: plan.install_id})

        def share(slug, title, deleting):
            return {"slug": slug, "name": title, "read_group": f"share-{slug}-read",
                    "write_group": f"share-{slug}-write", "deleting": deleting}  # fmt: skip

        hub.share_list = [
            share("production", "Production", False),
            share("old-jigs", "Old jigs", True),
            share("spare", "Spare", True),
        ]
    elif name in ("restore", "restore-no-models"):
        # A machine whose backup folder holds a backup of another installation, with its model files or
        # without, and a manager that is new.
        source, driver, hub = _installer(root / "old")
        _to_summary(source)
        source.verify_step(
            "backup.setup",
            {"folder": BACKUP_FOLDER, "passphrase": BACKUP_PASSPHRASE, "passphrase_again": BACKUP_PASSPHRASE},
        )
        put_files(
            driver, f"ahi-{source.load().install_id}-hub-library", {"cube.3mf": b"a model", "cube.stl": b"b"}
        )
        if name == "restore-no-models":
            source.set_backup_models(False)
        source.start_backup("full", background=False)
        fresh = all_images_present()
        fresh.host_files[BACKUP_FOLDER] = dict(driver.host_files[BACKUP_FOLDER])
        installer, _, _ = _installer(root / "m", driver=fresh, hub=FakeHub(complete=True, farm="openprinthq"))
    elif name in ("standby-main", "standby", "standby-stopped"):
        # The main server with a backup, and a second machine that shares its backup folder (V2-STBY-01): the
        # screens are the main server's, the second machine's, or the main server's after a take over.
        source, driver, _ = _installer(root / "main")
        _to_summary(source)
        setup = {"folder": BACKUP_FOLDER, "passphrase": BACKUP_PASSPHRASE}
        source.verify_step("backup.setup", {**setup, "passphrase_again": BACKUP_PASSPHRASE})
        volume = f"ahi-{source.load().install_id}-spoolman-data"
        put_files(driver, volume, {"spoolman.db": b"SQLite spools"})
        source.start_backup("full", background=False)
        app.state.main_up = True
        second = all_images_present()
        second.host_files[BACKUP_FOLDER] = driver.host_files[BACKUP_FOLDER]
        spare, _, _ = _installer(root / "m", driver=second, hub=FakeHub(complete=True, farm="openprinthq"))
        for one in (source, spare):
            one.standby.answers = lambda host: app.state.main_up
            one.standby.free_bytes = lambda: 10**12
        spare.standby.start_ticker(1)
        installer = source
        if name != "standby-main":
            source.standby.watch(True)
            source.standby.tick()
            installer = spare
        if name == "standby-stopped":
            spare.standby.follow(BACKUP_FOLDER, BACKUP_PASSPHRASE)
            spare.standby.stop_ticker()
            spare.standby.tick(force=True)
            app.state.main_up = False
            spare.standby.take_over(True, background=False)
            source.standby.on_start()
            installer = source
    elif name in ("name-failed", "install-failed", "first-name-failed"):
        # A change of the hub's name that failed, or a first installation that did: before the hub was set up,
        # or at the name's certificate, after it.
        installer, _, _ = _installer(root / "m")
        _to_summary(installer)
        installer._name_taken = lambda host: True  # noqa: SLF001
        state = installer.load()
        state.stage, state.apply_failed = iv.Stage.APPLY, True
        state.installed = name == "name-failed"
        state.hub_setup_done = name != "install-failed"
        installer.save(state)
        journal = installer.store.load_apply()
        journal["state"] = "failed"
        journal["phases"][-1].update(
            status="failed", error=InstallerError("HOSTNAME_NOT_FOUND", "hub.exmaple.org").to_dict()
        )
        installer.store.save_apply(journal)
    elif name in ("apply-progress", "apply-wait"):
        # Installed, but read as an install under way: the passwords made, then either the third of nine
        # downloads at 42 per cent (B10), or the downloads done and a wait for the hub whose last report says
        # 4 seconds, which the screen counts on from (B20).
        installer, _, _ = _installer(root / "m")
        _to_summary(installer)
        real = installer.view
        waiting = name == "apply-wait"

        def view(*args, **kwargs):
            body = real(*args, **kwargs)
            phases = [
                {"id": p["id"], "title": p["title"], "status": "pending"} for p in body["apply"]["phases"]
            ]
            phases[0]["status"] = "done"
            if waiting:
                phases[1]["status"] = "done"
                wait = {"what": "the hub", "waited": 4.0, "limit": 180}
                detail = "Waiting for the hub to be ready: 4 s so far, up to 180 s"
                progress = {"fraction": 0.022, "detail": detail, "wait": wait}
                phases[2].update(status="running", progress=progress)
            else:
                detail = "Downloading postgres:16.16-alpine, 3 of 9: 42 MB of 100 MB"
                phases[1].update(status="running", progress={"fraction": 0.42, "detail": detail})
            apply = {**body["apply"], "state": "running", "phases": phases}
            return {**body, "stage": "apply", "apply": apply}

        installer.view = view
    elif name == "resend-wait":
        # At Guide and verify with email through Resend, which verifies the domain only on a check after the
        # first, and a screen that checks again every 2 seconds instead of 15 (B21).
        from manager.steps import mail as mail_step
        from tests.test_v2_mail import FakeDns, FakeResend

        class SlowResend(FakeResend):
            def __init__(self) -> None:
                super().__init__()
                self.asked = 0

            def __call__(self, request: httpx.Request) -> httpx.Response:
                if request.url.path.endswith("/verify"):
                    self.asked += 1
                return super().__call__(request)

            def _status(self, name: str) -> str:
                return "verified" if self.asked else "pending"

        mail_step.RECHECK_SECONDS = 2
        resend = SlowResend()
        app.state.resend = resend

        def route(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.resend.com":
                return resend(request)
            if request.url.host == "cloudflare-dns.com":
                return FakeDns({"_dmarc.workshop.example": ["v=DMARC1; p=none"]})(request)
            return _http(request)

        installer, _, _ = _installer(root / "m")
        plain = installer._step_context  # noqa: SLF001

        def ctx(inst):
            base: StepContext = plain(inst)
            base.http = lambda: httpx.Client(transport=httpx.MockTransport(route))
            return base

        installer._step_context = ctx  # noqa: SLF001
        installer.preflight(None)
        installer.answer_access(False, "hub.workshop.lan", "Test workshop")
        installer.continue_preflight()
        need = ComponentChoice(choice="need")
        installer.answer_components({"database": need, "spoolman": need, "proxy": need, "mail": need})
        installer.see_accounts()
    elif name == "apply-gap":
        # Installed, but the first few reads show what a read in the gap between the apply journal saying
        # done and the stage becoming the summary shows: the screen must keep following, not stop there.
        installer, _, _ = _installer(root / "m")
        _to_summary(installer)
        real = installer.view
        left = {"reads": 3}

        def view(*args, **kwargs):
            body = real(*args, **kwargs)
            if left["reads"] > 0:
                left["reads"] -= 1
                body = {**body, "stage": "apply", "apply": {**(body.get("apply") or {}), "state": "done"}}
            return body

        installer.view = view
    else:
        raise ValueError(name)
    app.state.installer = installer
    return {"scenario": name, "install_id": installer.load().install_id}


def build_app() -> FastAPI:
    root = Path(tempfile.mkdtemp(prefix="ahi-ui-"))
    installer, _, _ = _installer(root / "m")
    settings = Settings(bind="0.0.0.0", port=18368, data_dir=root / "m" / "data", resume_apply=False,
                        backup_schedule=False, lock_after_install=False)  # fmt: skip
    app = create_app(settings, installer)

    @app.post("/__test/scenario/{name}")
    def set_scenario(name: str) -> dict:
        return scenario(app, name)

    @app.post("/__test/use-app-keys")
    def use_app_keys() -> dict:
        """Every companion key made so far is used, as a companion connecting would (V2-ADD-02)."""
        hub = app.state.hub
        for key in hub.app_keys:
            hub.use_key(key["id"])
        return {"used": len(hub.app_keys)}

    @app.post("/__test/record-service/up")
    def record_service_up() -> dict:
        app.state.records.up = True
        return {"up": True}

    @app.post("/__test/standby/main-off")
    def main_off() -> dict:
        app.state.main_up = False
        return {"ok": True}

    @app.post("/__test/signin-code")
    def signin_code() -> dict:
        return {"code": app.state.signin.new_code()}

    return app


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18368)
    args = parser.parse_args()
    uvicorn.run(build_app(), host="0.0.0.0", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

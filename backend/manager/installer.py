"""The manager's install service: the interview, preflight, steps and apply, over the data volume.

Every change is loaded from and saved to the data volume under one lock, so the API holds no state of its
own and a restarted manager carries on from what is on disk (V1-MGR-02). Apply runs in a background
thread and records its progress in the apply journal (V1-MGR-05).
"""

import json
import logging
import os
import shutil
import socket
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import UTC, datetime, timedelta
from typing import Any

from manager import backups, library, pages, proxyconf, reach, remote, tls
from manager import components as comp
from manager import interview as iv
from manager import license as lic
from manager.apply.engine import teardown
from manager.apply.runner import ApplyEnv, join_network, renew_certificate, run_apply
from manager.config import Settings
from manager.driver.base import Driver
from manager.errors import InstallerError, lookup
from manager.hubclient import HubClient
from manager.plan import Component, Mode, StepStatus, Verification
from manager.preflight import CHECK_REQUIREMENTS, CHECK_TITLES, PreflightEnv, is_arm, run_preflight
from manager.preflight import ordered as ordered_checks
from manager.state import StateStore, write_atomic
from manager.steps.base import StepContext, get_step

log = logging.getLogger("manager.installer")


def _real_driver() -> Driver:
    from manager.driver import real_driver

    return real_driver()


def _error_view(code: str | None) -> dict[str, Any]:
    if not code:
        return {}
    entry = lookup(code)
    return {"code": code, "message": entry.message, "check": list(entry.check)}


def _verification_view(v: Verification | None) -> dict[str, Any]:
    if v is None:
        return {"status": StepStatus.PENDING.value}
    out: dict[str, Any] = {"status": v.status.value, "detail": v.detail}
    if v.at is not None:
        out["at"] = v.at.isoformat()
    if v.error_code:
        out["error"] = _error_view(v.error_code)
    if v.warning_code:
        out["warning"] = _error_view(v.warning_code)
    return out


def name_exists(name: str, timeout: float = 2.0) -> bool:
    """Whether a host name already resolves, so something else may use it (B1). Asked in a thread, so a slow
    resolver never holds up a page; no answer in time counts as free."""
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return bool(pool.submit(socket.getaddrinfo, name, None).result(timeout=timeout))
    except (OSError, FutureTimeout):
        return False
    finally:
        pool.shutdown(wait=False)


class Installer:
    def __init__(
        self,
        settings: Settings,
        driver_factory: Callable[[], Driver] = _real_driver,
        hub: HubClient | None = None,
        step_context: Callable[["Installer"], StepContext] | None = None,
        apply_overrides: dict[str, Any] | None = None,
        preflight_overrides: dict[str, Any] | None = None,
        name_taken: Callable[[str], bool] | None = None,
    ) -> None:
        self.settings = settings
        self.store = StateStore(settings.data_dir)
        self.lock = threading.RLock()
        self._driver_factory = driver_factory
        self._driver: Driver | None = None
        self._hub = hub
        self._step_context = step_context
        self._apply_overrides = apply_overrides or {}
        self._preflight_overrides = preflight_overrides or {}
        self._name_taken = name_taken or name_exists
        self._thread: threading.Thread | None = None
        self._backup_thread: threading.Thread | None = None
        self._certificate_tried: str | None = None  # the day the home certificate's renewal last ran
        # Whether a finished install starts the first backup: an install run in the background, as the screens
        # run it (V2-OWNER-03).
        self._first_backup = False
        self._restorer: backups.Restorer | None = None
        self._stop = threading.Event()
        # The license agreement's current text, published or shipped (B15), and when an unsent acceptance
        # may next be sent again (B16).
        self.terms = lic.Terms(settings.data_dir, settings.license_url)
        # How acceptances reach the record service, and the key its receipts are checked with (B19).
        self.license_post: Callable[..., Any] | None = None
        self.license_public_key = lic.trusted_record_key(settings.license_record_key)
        # People's OrcaSlicer desktops (V2-ORCA-09, V2-ORCA-10).
        from manager.desktops import Desktops

        self.desktops = Desktops(self, idle_seconds=settings.desktop_idle_seconds)
        # Every other desktop app's (manager.desktop_apps), on the same engine.
        from manager.desktop_apps import CATALOG

        self.app_desktops = {
            a.id: Desktops(self, idle_seconds=settings.desktop_idle_seconds, app=a)
            for a in CATALOG.values()
            if a.id != "orcaslicer"
        }
        # Desktops nobody has open, parked until someone opens them again (V2-APPS-07).
        from manager.parking import Parking

        self.parking = Parking(self)
        # The machine's own updates and its restart (V2-MACH-01).
        from manager.machine import Machine

        self.machine = Machine(self)
        # The farm's routes to OpenPrintHQ Link, kept every minute (B33).
        from manager.link import Upkeep

        self.link = Upkeep(self)
        # The release train and automatic updates (V2-TRAIN-01 to V2-TRAIN-08).
        from manager.updater import Updater

        self.updater = Updater(self)
        # A second machine that keeps a copy of the hub, or the look for one that took over (V2-STBY-01).
        from manager.standby import Standby

        self.standby = Standby(self)

    # Plumbing

    def driver(self) -> Driver:
        if self._driver is None:
            self._driver = self._driver_factory()
        return self._driver

    def hub_client(self) -> HubClient:
        return self._hub or HubClient(comp.hub_url())

    def local_now(self) -> datetime:
        """Now, on the owner's clock: the manager's own time zone when it was given one (TZ), else the one the
        hub's owner chose, else UTC. The nightly jobs run by it."""
        zone = None if os.environ.get("TZ") else self.updater.zone()
        return datetime.now(zone) if zone else datetime.now().astimezone()

    def load(self) -> iv.InterviewState:
        raw = self.store.load_interview()
        state = iv.load_state(raw)
        if raw is None:
            # The install ID is fixed from the first look, so a refreshed page sees the same installation.
            self.save(state)
        return state

    def save(self, state: iv.InterviewState) -> None:
        self.store.save_interview(state.model_dump(mode="json"))

    def _change(self, fn: Callable[[iv.InterviewState], None]) -> dict[str, Any]:
        with self.lock:
            state = self.load()
            fn(state)
            self.save(state)
            return self.view(state)

    def _ctx(self, state: iv.InterviewState | None = None, step_id: str | None = None) -> StepContext:
        if self._step_context is not None:
            ctx = self._step_context(self)
        else:
            ctx = StepContext(data_dir=self.settings.data_dir, secrets=self.store.load_secrets())
        if state is not None:
            ctx.plan = state.plan
            ctx.install_id = state.install_id
            ctx.hub_hostname = state.hub_hostname
            ctx.hub = self._hub or HubClient(comp.hub_url())
            ctx.previous = dict(state.outputs.get(step_id or "", {}))
            ctx.public_names = iv.public_names(state)
            ctx.tunnel_names = iv.tunnel_names(state)
        ctx.driver = self.driver
        if ctx.wp_cli is None:
            from manager import store

            ctx.wp_cli = self._apply_overrides.get("wp_cli") or store.wp_cli
        if ctx.reach_checker is None and self.settings.reach_checker:
            ctx.reach_checker = reach.client(self.settings.reach_checker)
        return ctx

    def proxy_settings(self) -> dict[str, str]:
        s = self.settings
        return {
            "acme_server": s.acme_server,
            "acme_server_tls_verify": "" if s.acme_server_tls_verify else "false",
            "acme_email": s.acme_email,
        }

    # Interview actions

    def preflight(self, printer_address: str | None) -> dict[str, Any]:
        def act(state: iv.InterviewState) -> None:
            try:
                driver = self.driver()
            except InstallerError as exc:
                results = {
                    "preflight.docker_engine": Verification(
                        status=StepStatus.FAILED, at=iv.now(), error_code=exc.code, detail=exc.detail
                    )
                }
            else:
                env = PreflightEnv(
                    driver=driver,
                    data_dir=self.settings.data_dir,
                    install_id=state.install_id,
                    compose_version=self.settings.compose_version,
                )
                for key, value in self._preflight_overrides.items():
                    setattr(env, key, value)
                results = run_preflight(env, printer_address)
            iv.record_preflight(state, results, printer_address)

        return self._change(act)

    def continue_preflight(self) -> dict[str, Any]:
        return self._change(iv.continue_from_preflight)

    def answer_access(self, away_from_home: bool, hub_hostname: str, shop_name: str) -> dict[str, Any]:
        def change(state: iv.InterviewState) -> None:
            iv.answer_access(state, away_from_home, hub_hostname, shop_name)
            # Reached from away, the hub's name needs a DNS record before its certificate can be had (B11).
            # Checked now, so the person hears it before the install, not from a failed step at its end.
            state.hub_name_resolves = (
                self._name_taken(state.hub_hostname) if away_from_home and state.hub_hostname else None
            )

        return self._change(change)

    def answer_components(
        self,
        answers: dict[str, iv.ComponentChoice],
        crafts: list[str] | None = None,
        desktop_files: str | None = None,
    ) -> dict[str, Any]:
        def change(state: iv.InterviewState) -> None:
            iv.answer_components(state, answers, crafts, desktop_files)

        return self._change(change)

    def verify_step(self, step_id: str, values: dict[str, str]) -> dict[str, Any]:
        with self.lock:
            state = self.load()
            ctx = self._ctx(state, step_id)
            iv.verify_step(state, step_id, values, ctx)
            # A step may have stored a secret (the hub's database password); it is saved apart from the
            # interview, and only the reference ever reaches the plan.
            self.store.save_secrets(ctx.secrets)
            self.save(state)
            return self.view(state)

    def see_accounts(self) -> dict[str, Any]:
        return self._change(iv.see_accounts)

    def defer_step(self, step_id: str) -> dict[str, Any]:
        return self._change(lambda s: iv.defer_step(s, step_id, iv.now))

    def go_back(self, stage: iv.Stage) -> dict[str, Any]:
        return self._change(lambda s: iv.go_back(s, stage))

    def express(self, answers: iv.ExpressAnswers) -> dict[str, Any]:
        """The express install (B47): the same answers and checks the step-by-step screens make, one after
        another, then the install. It stops at the first that fails; the state is left where it stopped, so
        the step-by-step screen there shows what to fix and carries on from it. Nothing it is given is kept
        but what those screens keep."""
        self.answer_access(answers.away_from_home, answers.hub_hostname, answers.shop_name)
        self.preflight(None)
        self.continue_preflight()
        self.answer_components(answers.components(), list(answers.crafts), answers.desktop_files)
        view = self.see_accounts()
        for step_id, values in answers.step_values().items():
            if step_id not in iv.required_steps(self.load()):
                continue
            view = self.verify_step(step_id, values)
            step = next(s for s in view["steps"] if s["id"] == step_id)
            if step["result"]["status"] != StepStatus.PASSED.value:
                return {**view, "express": {"stopped_at": step_id}}
        if not answers.start:
            return {**view, "express": {"stopped_at": None}}
        return {**self.start_apply(), "express": {"stopped_at": None}}

    # Apply

    def apply_env(self) -> ApplyEnv:
        secrets = self.store.load_secrets()
        env = ApplyEnv(
            driver=self.driver(),
            secrets=secrets,
            save_secrets=self.store.save_secrets,
            save_journal=self.store.save_apply,
            hub=self._hub or HubClient(comp.hub_url()),
            self_container=self.settings.self_container,
            host_address=self.settings.host_address or "",
        )
        for key, value in self._apply_overrides.items():
            setattr(env, key, value)
        env.restore = self._restorer or self._pending_restore()
        if "name_resolves" not in self._apply_overrides and not self.settings.acme_server:
            # Let's Encrypt itself: it needs the name in public DNS (B11).
            env.name_resolves = self._name_taken
        return env

    def guard_idle(self) -> None:
        """Raises when an apply, a backup or an update is running."""
        self._busy()

    def _busy(self) -> None:
        self.standby.guard()  # another server runs this hub now
        self.updater.guard()
        if self._thread is not None and self._thread.is_alive():
            raise InstallerError("APPLY_RUNNING")
        if self._backup_thread is not None and self._backup_thread.is_alive():
            raise InstallerError("BACKUP_RUNNING")

    def start_apply(self, background: bool = True) -> dict[str, Any]:
        # A parked desktop is woken first: the apply may replace it, and a stopped app does not close.
        try:
            self.parking.wake_all()
        except InstallerError as exc:
            log.warning("could not wake the desktops before applying: %s", exc.code)
        with self.lock:
            self._busy()
            state = self.load()
            plan = iv.start_apply(state, self.proxy_settings())
            self.save(state)
            self._journal_running()
            view = self.view(state)
        if background:
            self._first_backup = True
            self._thread = threading.Thread(target=self._run, args=(plan,), name="apply", daemon=True)
            self._thread.start()
        else:
            self._run(plan)
            view = self.view()
        return view

    def _journal_running(self) -> None:
        """The attempt before this one failed: its journal says that no more from the first answer on, since a
        page that still reads "failed" stops following and looks as if Try again did nothing (V1-UI-06)."""
        journal = self.store.load_apply()
        if not journal or journal.get("state") != "failed":
            return
        journal["state"] = "running"
        journal.pop("error", None)
        for phase in journal.get("phases", []):
            if phase.get("status") == "failed":
                phase["status"] = "pending"
                phase.pop("error", None)
        self.store.save_apply(journal)

    def _run(self, plan: Any) -> None:
        try:
            env = self.apply_env()
            # The proxy's "starting up" page follows the apply, when the proxy is already up (V2-LOOK-03).
            env.save_journal = pages.announcing(plan, env)
            journal = run_apply(plan, env, self.store.load_apply())
        except InstallerError as exc:
            journal = self.store.load_apply() or {}
            journal.update(state="failed", error=exc.to_dict())
            self.store.save_apply(journal)
        with self.lock:
            state = self.load()
            iv.apply_finished(state, journal)
            self.save(state)
            if journal.get("state") == "done":
                self._finish_restore()
        if journal.get("state") == "done":
            self._after_install()
            self._orcaslicer_installed()
            for desktops in self.all_desktops():
                try:
                    desktops.reconcile()
                except InstallerError as exc:
                    log.warning("%s desktops not set up after the apply: %s", desktops.app.title, exc.code)

    def all_desktops(self) -> list[Any]:
        """Every desktop app's desktops, OrcaSlicer's first."""
        return [self.desktops, *self.app_desktops.values()]

    def _after_install(self) -> None:
        """Once the install is done (V2-OWNER-01, V2-OWNER-03): the person's password is deleted, since every
        app now has it; the checks that need nothing from the person run; and the first backup starts, when
        backups were set up and none has run yet."""
        secrets = self.store.load_secrets()
        if secrets.has(comp.OWNER_PASSWORD):
            secrets.discard(comp.OWNER_PASSWORD)
            self.store.save_secrets(secrets)
        state = self.load()
        for step_id in iv.AUTOMATIC_CHECKS:
            if step_id in iv.required_steps(state):
                record = state.verifications.get(step_id)
                if record is None or record.status is not StepStatus.PASSED:
                    try:
                        self.verify_step(step_id, {})
                    except InstallerError as exc:
                        log.info("check %s after the install: %s", step_id, exc.code)
        if self._first_backup and self.backup_folder() and not self.store.load_backup().get("last"):
            threading.Thread(target=self._first_backup_run, name="first-backup", daemon=True).start()

    def _first_backup_run(self) -> None:
        if self._thread is not None:
            self._thread.join()
        try:
            self.start_backup("full", background=False)
        except InstallerError as exc:
            log.info("the first backup did not start: %s", exc.code)

    # OrcaSlicer desktops, after the install (V2-ORCA-09)

    def desktops_view(self, state: iv.InterviewState) -> dict[str, Any]:
        """Whether this machine can give each person a desktop, and how it is set now."""
        from manager import desktops

        refused = desktops.refused_by_preflight(iv.preflight_results(state))
        current = None
        if state.plan is not None and comp.orcaslicer_mode(state.plan) is Mode.MANAGED:
            current = comp.orcaslicer_desktops(state.plan)
        return {
            "per_person_allowed": refused is None,
            "refused": _error_view(refused),
            "default": comp.DESKTOPS_SHARED if refused else comp.DESKTOPS_PER_PERSON,
            "current": current,
        }

    def change_desktops(self, mode: str, background: bool = True) -> dict[str, Any]:
        """One desktop for everyone, or one for each person, on an installed OrcaSlicer desktop: the plan
        changes and is applied again. People's desktop files are kept either way (V2-ORCA-09)."""
        from manager import desktops

        if mode not in (comp.DESKTOPS_SHARED, comp.DESKTOPS_PER_PERSON):
            raise InstallerError("INTERVIEW_ANSWER_INVALID", f"desktops: {mode!r}")
        with self.lock:
            self._busy()
            state = self.load()
            if state.stage is not iv.Stage.SUMMARY or state.plan is None:
                raise InstallerError("INTERVIEW_WRONG_STAGE", "change this once the install has finished")
            if comp.orcaslicer_mode(state.plan) is not Mode.MANAGED:
                raise InstallerError("INTERVIEW_ANSWER_INVALID", "OrcaSlicer in the browser is not installed")
            if mode == comp.DESKTOPS_PER_PERSON:
                refused = desktops.per_person_refused(self.driver().host_info())
                if refused:
                    raise InstallerError(refused)
            if comp.orcaslicer_desktops(state.plan) == mode:
                return self.view(state)
            answer = state.components["orcaslicer"].model_copy(update={"orcaslicer_desktops": mode})
            state.components = {**state.components, "orcaslicer": answer}
            options = {
                k: v
                for k, v in state.plan.components["orcaslicer"].options.items()
                if k != comp.ORCASLICER_DESKTOPS_OPTION
            }
            if mode == comp.DESKTOPS_PER_PERSON:
                options[comp.ORCASLICER_DESKTOPS_OPTION] = mode
            orca = state.plan.components["orcaslicer"].model_copy(update={"options": options})
            state.plan = state.plan.model_copy(
                update={"components": {**state.plan.components, "orcaslicer": orca}}
            )
            # Applied again, as after a restore: the hub's one-time setup is done, so the plan is kept.
            state.installed = True
            state.stage = iv.Stage.APPLY
            state.apply_failed = False
            self.save(state)
        return self.start_apply(background=background)

    def apps_view(self, state: iv.InterviewState) -> list[dict[str, Any]]:
        """The desktop apps (V2-APPS-04): each with whether it is installed and who uses each desktop."""
        arm = is_arm(iv.preflight_results(state))
        offered = set(comp.components_for(arm))
        out = []
        for app in comp.APP_CATALOG.values():
            if app.id not in offered:
                continue
            installed = state.plan is not None and comp.app_mode(state.plan, app.id) is Mode.MANAGED
            out.append(
                {
                    "id": app.id,
                    "title": app.title,
                    "craft": app.craft,
                    "about": app.about,
                    "experimental": app.experimental,
                    # The hub lists an app under its craft in the sidebar, shown only for crafts turned on.
                    "craft_on": app.craft == comp.desktop_apps.CRAFT_3D or app.craft in state.crafts,
                    "installed": installed,
                    "desktops": comp.app_desktops(state.plan, app.id) if installed else None,
                    "url": f"https://{state.hub_hostname}{app.path}/"
                    if installed and state.hub_hostname
                    else None,
                }
            )
        return out

    def change_apps(self, apps: dict[str, str], background: bool = True) -> dict[str, Any]:
        """The desktop apps after the install (V2-APPS-04): ``apps`` names every app to have, each with who
        uses its desktops; the plan changes and is applied again, which starts the apps added and takes away
        the containers of those left out. Their settings and people's files are kept."""
        from manager import desktops

        unknown = sorted(set(apps) - set(comp.APP_CATALOG))
        if unknown:
            raise InstallerError("INTERVIEW_ANSWER_INVALID", f"not a desktop app: {', '.join(unknown)}")
        if any(m not in (comp.DESKTOPS_SHARED, comp.DESKTOPS_PER_PERSON) for m in apps.values()):
            raise InstallerError("INTERVIEW_ANSWER_INVALID", "desktops: shared or per-person")
        with self.lock:
            self._busy()
            state = self.load()
            if state.stage is not iv.Stage.SUMMARY or state.plan is None:
                raise InstallerError("INTERVIEW_WRONG_STAGE", "change this once the install has finished")
            offered = set(comp.components_for(is_arm(iv.preflight_results(state))))
            refused_here = sorted(set(apps) - offered)
            if refused_here:
                raise InstallerError(
                    "INTERVIEW_ANSWER_INVALID", f"not offered here: {', '.join(refused_here)}"
                )
            if apps and comp.proxy_mode(state.plan) is not Mode.MANAGED:
                raise InstallerError("DESKTOP_APP_NEEDS_MANAGED_PROXY", ", ".join(sorted(apps)))
            if comp.DESKTOPS_PER_PERSON in apps.values():
                refused = desktops.per_person_refused(self.driver().host_info())
                if refused:
                    raise InstallerError(refused)
            now = {
                a.id: comp.app_desktops(state.plan, a.id)
                for a in comp.APP_CATALOG.values()
                if comp.app_mode(state.plan, a.id) is Mode.MANAGED
            }
            if now == apps:
                return self.view(state)
            components = dict(state.plan.components)
            answers = dict(state.components)
            for app_id in comp.APP_CATALOG:
                if app_id in apps:
                    options = {}
                    if apps[app_id] == comp.DESKTOPS_PER_PERSON:
                        options[comp.ORCASLICER_DESKTOPS_OPTION] = comp.DESKTOPS_PER_PERSON
                    components[app_id] = Component(mode=Mode.MANAGED, options=options)
                    answers[app_id] = iv.ComponentChoice(choice="need", orcaslicer_desktops=apps[app_id])
                elif app_id in components:
                    components[app_id] = Component(mode=Mode.SKIP)
                    answers[app_id] = iv.ComponentChoice(choice="skip")
            state.components = answers
            state.plan = state.plan.model_copy(update={"components": components})
            # Applied again, as after a restore: the hub's one-time setup is done, so the plan is kept.
            state.installed = True
            state.stage = iv.Stage.APPLY
            state.apply_failed = False
            self.save(state)
        return self.start_apply(background=background)

    def change_signins(self, shared: bool, background: bool = True) -> dict[str, Any]:
        """Whether the shared desktops share one set of web sign-ins (OPHQ-163): their containers are made
        again with or without the sign-ins folder, so the plan is applied again. A person's desktops always
        share that person's own."""
        with self.lock:
            self._busy()
            state = self.load()
            if state.stage is not iv.Stage.SUMMARY or state.plan is None:
                raise InstallerError("INTERVIEW_WRONG_STAGE", "change this once the install has finished")
            if comp.shared_signins(state.plan) == shared:
                return self.view(state)
            features = dict(state.plan.features)
            features[comp.SHARED_SIGNINS] = shared
            state.plan = state.plan.model_copy(update={"features": features})
            # Applied again, as after a restore: the hub's one-time setup is done, so the plan is kept.
            state.installed = True
            state.stage = iv.Stage.APPLY
            state.apply_failed = False
            self.save(state)
        return self.start_apply(background=background)

    def change_hostname(
        self,
        name: str,
        anyway: bool = False,
        away_from_home: bool | None = None,
        background: bool = True,
    ) -> dict[str, Any]:
        """The hub's name after the install (OPHQ-69): everything that carries it is made again, as after a
        restore onto a new name, with all data kept. Also after a change that failed, so a wrong name never
        locks the owner out. ``anyway`` accepts a name this machine cannot find. While the first installation
        has not finished, ``away_from_home`` corrects where the hub is used as well (V2-NAME-02)."""
        with self.lock:
            self._busy()
            state = self.load()
            if not iv.name_open(state) or state.plan is None:
                raise InstallerError("INTERVIEW_WRONG_STAGE", "change this once the install has finished")
            first = not state.installed and state.stage is not iv.Stage.SUMMARY
            away = bool(state.away_from_home) if away_from_home is None else away_from_home
            if away != bool(state.away_from_home) and not first:
                raise InstallerError("INTERVIEW_WRONG_STAGE", "where the hub is used is fixed once installed")
            host = iv.check_hostname(name, away)
            mapping = backups.hostname_changes(state.plan, {"hub": host})
            if not mapping and away == bool(state.away_from_home):
                return self.view(state)
            made_here = self._move_dns(state, host, away)
            # A home's own names are only looked up by its devices, so a first installation goes on without.
            if not anyway and not made_here and not (first and not away) and not self._name_taken(host):
                raise InstallerError("HOSTNAME_NOT_FOUND", host)
            if first:
                self._correct_first_install(state, host, away)
                return self._applied_again(state, background)
            rerun = {s for s in iv.required_steps(state) if "hostname" in get_step(s).rerun_on}
            state.plan = backups.rewrite_plan(state.plan, mapping, rerun)
            state.hub_hostname = host
            if state.away_from_home:
                state.hub_name_resolves = self._name_taken(host)
            for step_id in rerun:
                state.verifications[step_id] = Verification(status=StepStatus.PENDING)
            state.rerun = sorted(set(state.rerun) | rerun)
            state.installed = state.installed or state.stage is iv.Stage.SUMMARY
            return self._applied_again(state, background)

    def _applied_again(self, state: iv.InterviewState, background: bool) -> dict[str, Any]:
        state.stage = iv.Stage.APPLY
        state.apply_failed = False
        self.save(state)
        return self.start_apply(background=background)

    def _move_dns(self, state: iv.InterviewState, host: str, away: bool) -> bool:
        """The hub's new name in the DNS the installer keeps at Cloudflare (V2-CF-02): its zone, found with
        the token given before, takes the old name's place in the plan. Whether the installer makes the
        record itself, so that nobody has to first."""
        dns = state.plan.components.get("dns") if state.plan is not None else None
        if state.plan is None or dns is None or dns.options.get("provider") != "cloudflare":
            return False
        old = state.plan.hostnames["hub"]
        zones = dict(pair.split("=", 1) for pair in dns.options.get("zones", "").split(";") if "=" in pair)
        zones.pop(old, None)
        if away:
            from manager import cloudflare as cf

            api = (self._apply_overrides.get("cloudflare") or cf.Cloudflare)(
                self.store.load_secrets().get(comp.CLOUDFLARE_TOKEN)
            )
            zones = {host: api.zone_for(host)[0], **zones}
        kept = ";".join(f"{name}={zone}" for name, zone in zones.items())
        components = dict(state.plan.components)
        components["dns"] = dns.model_copy(update={"options": {**dns.options, "zones": kept}})
        state.plan = state.plan.model_copy(update={"components": components})
        if "dns.cloudflare" in state.outputs:
            state.outputs["dns.cloudflare"] = {**state.outputs["dns.cloudflare"], "zones": kept}
        return away

    def _correct_first_install(self, state: iv.InterviewState, host: str, away: bool) -> None:
        """The first installation's name, and where the hub is used, corrected after the hub was set up
        (V2-NAME-02): the plan is made again from the answers, since nothing else has changed it yet."""
        state.hub_hostname, state.away_from_home = host, away
        state.hub_name_resolves = self._name_taken(host) if away else None
        needed = iv.required_steps(state)
        for step_id in ("dns.cloudflare", "reach.outside"):
            if step_id not in needed:
                state.verifications.pop(step_id, None)
                state.outputs.pop(step_id, None)
        state.plan = iv.build_plan(state, self.proxy_settings())

    def change_desktop_files(self, files: str, background: bool = True) -> dict[str, Any]:
        """What the desktops' file panel may do (V2-APPS-09): the shared desktops are made again with it (each
        person's takes it at its next start), so the plan is applied again. The hub is told at the next
        scheduled check, which then keeps the two the same (sync_desktop_files)."""
        with self.lock:
            self._busy()
            state = self.load()
            if state.stage is not iv.Stage.SUMMARY or state.plan is None:
                raise InstallerError("INTERVIEW_WRONG_STAGE", "change this once the install has finished")
            features = comp.with_desktop_files(state.plan.features, files)
            if comp.desktop_files(state.plan) == files:
                return self.view(state)
            state.desktop_files = files  # type: ignore[assignment]
            state.plan = state.plan.model_copy(update={"features": features})
            # Applied again, as after a restore: the hub's one-time setup is done, so the plan is kept.
            state.installed = True
            state.stage = iv.Stage.APPLY
            state.apply_failed = False
            self.save(state)
        return self.start_apply(background=background)

    def _desktop_files_file(self) -> Any:
        return self._orca_file().with_name("desktop-files.json")

    def _desktop_files_journal(self) -> dict[str, Any]:
        try:
            journal = json.loads(self._desktop_files_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return journal if isinstance(journal, dict) else {}

    def _save_desktop_files_journal(self, journal: dict[str, Any]) -> None:
        write_atomic(self._desktop_files_file(), json.dumps(journal, indent=2))

    def sync_desktop_files(self) -> str | None:
        """Keeps the plan's choice for the desktops' files and the hub's the same (V2-APPS-09). The hub's
        Settings is where the owner changes it once installed; the installer's summary can too. Whichever
        changed since the last time they matched wins: a change in the hub is applied to the desktops, a
        change here is told to the hub. A hub without the setting yet is told the plan's. Answers what was
        done ("told", "applied" or "same"), or None when there is nothing to do yet."""
        state = self.load()
        if state.stage is not iv.Stage.SUMMARY or state.plan is None or not comp.installed_apps(state.plan):
            return None
        secrets = self.store.load_secrets()
        if not secrets.has(comp.HUB_API_KEY):
            return None
        key = secrets.get(comp.HUB_API_KEY)
        hub = self._hub or HubClient(comp.hub_url())
        journal = self._desktop_files_journal()
        mine = comp.desktop_files(state.plan)
        try:
            theirs = hub.desktop_files(key)
        except InstallerError as exc:
            log.warning("could not read the hub's choice for the desktops' files: %s", exc.code)
            return None
        synced = journal.get("synced")
        if theirs == mine:
            done = "same"
        elif theirs is None or (synced is not None and mine != synced):
            try:
                hub.set_desktop_files(key, mine)
            except InstallerError as exc:
                log.warning("could not tell the hub the desktops' files: %s", exc.code)
                return None
            done = "told"
        else:
            try:
                self._busy()
            except InstallerError:
                return None  # an apply or a backup is running: tried again at the next check
            log.info("the hub's owner chose %s for the desktops' files", theirs)
            self.change_desktop_files(theirs, background=False)
            mine, done = theirs, "applied"
        if synced != mine:
            journal["synced"] = mine
            self._save_desktop_files_journal(journal)
        return done

    def change_crafts(self, crafts: list[str], background: bool = True) -> dict[str, Any]:
        """The optional crafts after the install (V2-CRAFT-04): the plan changes and is applied again, which
        installs OpenPrintHQ Laser when Laser Crafting is added and removes it when it is taken out. The hub
        turns on each craft the plan adds; one the owner turns off stays off in the hub's Settings, Crafts."""
        chosen = iv.check_crafts(crafts)
        with self.lock:
            self._busy()
            state = self.load()
            if state.stage is not iv.Stage.SUMMARY or state.plan is None:
                raise InstallerError("INTERVIEW_WRONG_STAGE", "change this once the install has finished")
            if chosen == state.crafts:
                return self.view(state)
            if "laser" in chosen and comp.proxy_mode(state.plan) is not Mode.MANAGED:
                raise InstallerError("LASER_NEEDS_MANAGED_PROXY")
            components = {k: v for k, v in state.plan.components.items() if k != "laser"}
            if "laser" in chosen:
                components["laser"] = Component(mode=Mode.MANAGED)
            features = {k: v for k, v in state.plan.features.items() if not k.startswith("craft_")}
            features.update({f"craft_{name}": True for name in chosen})
            state.crafts = chosen
            state.plan = state.plan.model_copy(update={"components": components, "features": features})
            # Applied again, as after a restore: the hub's one-time setup is done, so the plan is kept.
            state.installed = True
            state.stage = iv.Stage.APPLY
            state.apply_failed = False
            self.save(state)
        return self.start_apply(background=background)

    def update_view(self, state: iv.InterviewState) -> dict[str, Any] | None:
        """Whether this installer's build would change the running installation (B50): a new build pins new
        images or sets things up otherwise, and the manager running it changes nothing until it is applied.
        Every container the installer runs carries a hash of its whole spec; any that differs from what this
        build wants, or is missing, is an update. A person's own desktop is the manager's to start, not part
        of it. None before the install has finished, or when the containers cannot be read."""
        if state.stage is not iv.Stage.SUMMARY or state.plan is None:
            return None
        from manager.apply.engine import desired_stack
        from manager.driver.base import INSTALL_LABEL, SPEC_LABEL

        try:
            desired = desired_stack(state.plan, comp.CATALOGUE, self.store.load_secrets())
            running = {
                c.name: c.labels.get(SPEC_LABEL)
                for c in self.driver().list_containers({INSTALL_LABEL: state.plan.install_id})
            }
        except InstallerError as exc:
            # A secret this build adds is made by the apply: the update is what makes it.
            return {"ready": True, "changes": None} if exc.code == "SECRET_NOT_FOUND" else None
        changed = [spec.name for spec in desired.containers if running.get(spec.name) != spec.spec_hash()]
        return {"ready": bool(changed), "changes": len(changed)}

    def apply_update(self, background: bool = True, restorer: Any = None) -> dict[str, Any]:
        """Applies this installer's build to the installed plan again (B50): the same answers, with what this
        build pins and how it sets each part up. Everything kept in the installation's volumes stays: its
        data, printers, files and certificates. As after a restore, the hub's one-time setup is done, so the
        plan is kept and each phase runs again, replacing only the containers whose spec changed. ``restorer``
        puts databases back on the way, when an update is undone (manager.updater.Rewind)."""
        from manager.apply.runner import new_journal

        with self.lock:
            self._busy()
            state = self.load()
            if state.stage is not iv.Stage.SUMMARY or state.plan is None:
                raise InstallerError("INTERVIEW_WRONG_STAGE", "update once the install has finished")
            state.installed = True  # an install from before B50 has finished, though it did not say so
            state.stage = iv.Stage.APPLY
            state.apply_failed = False
            self.save(state)
            # A fresh journal: the plan is the same, so the last one would read as finished.
            self.store.save_apply(new_journal(state.plan))
            self._restorer = restorer
        log.info("applying this installer's build to the installation")
        return self.start_apply(background=background)

    def rejoin_stack_network(self) -> bool:
        """Called at startup. The manager joins its install's network during apply, so a manager
        container replaced since then, by an upgrade or the documented `docker run` after a removal, is not
        on it and cannot reach the hub, Authelia or the databases by name. Join it again once the network
        exists. A plain `docker restart` keeps the network, so this matters only for a new container."""
        if not self.settings.self_container:
            return False
        state = self.load()
        journal = self.store.load_apply() or {}
        done = {p.get("id") for p in journal.get("phases", []) if p.get("status") == "done"}
        if state.plan is None or "network" not in done:
            return False
        env = self.apply_env()
        me = env.driver.inspect(self.settings.self_container)
        if me is None:
            return False
        before = set(me.networks)
        join_network(state.plan, env)
        after = env.driver.inspect(self.settings.self_container)
        joined = after is not None and set(after.networks) != before
        if joined:
            log.info("joined the stack network again after the manager container was replaced")
        return joined

    def resume_if_interrupted(self) -> bool:
        """Called at startup: an apply the last run did not finish carries on (V1-MGR-05)."""
        journal = self.store.load_apply()
        state = self.load()
        if journal and journal.get("state") == "running" and state.stage is iv.Stage.APPLY:
            log.info("resuming an interrupted apply")
            self.start_apply()
            return True
        return False

    def recover_interrupted_backup(self) -> bool:
        """Called at startup: a backup recorded as running cannot be, because it ran in the last run of the
        manager. Left as it was, it would stop every nightly backup after it, since the schedule waits for the
        running one. It is recorded as interrupted, and its half-written file is removed."""
        with self.lock:
            journal = self._backup_journal()
            current = journal.get("current")
            if not current:
                return False
            journal["current"] = None
            journal["last"] = {
                "state": "failed",
                "tier": current.get("tier", "full"),
                "started": current.get("started"),
                "finished": iv.now().isoformat(),
                "error": InstallerError("BACKUP_INTERRUPTED").to_dict(),
            }
            journal["tell"] = self._backup_notice(journal)
            self._save_backup_journal(journal)
        scratch = self.settings.data_dir / "scratch"
        if scratch.is_dir():
            for leftover in scratch.glob("*.ahbackup"):
                leftover.unlink(missing_ok=True)
            shutil.rmtree(scratch / "members", ignore_errors=True)
        log.warning("a backup the last run did not finish is recorded as interrupted")
        return True

    def wait(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    # Backups and restores (V1-BACK-01 to V1-BACK-07)

    def _restore_dir(self) -> Any:
        return self.settings.data_dir / "restore"

    def _scratch(self) -> Any:
        path = self.settings.data_dir / "scratch"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def backup_folder(self, state: iv.InterviewState | None = None) -> str | None:
        state = state or self.load()
        record = state.verifications.get("backup.setup")
        if record is None or record.status is not StepStatus.PASSED:
            return None
        return state.outputs.get("backup.setup", {}).get("folder")

    def _backup_journal(self) -> dict[str, Any]:
        return self.store.load_backup()

    def _save_backup_journal(self, journal: dict[str, Any]) -> None:
        self.store.save_backup(journal)

    def start_backup(
        self,
        tier: str = "full",
        models: bool | None = None,
        background: bool = True,
        hourly: bool = False,
    ) -> dict[str, Any]:
        """``models``: whether the model files are copied too; None: as chosen for the nightly backups. The
        hourly copy for a standby server brings them as well, so that has the newest models."""
        with self.lock:
            self._busy()
            state = self.load()
            if state.plan is None or state.stage is not iv.Stage.SUMMARY:
                raise InstallerError("BACKUP_NOT_SET_UP", "the installation has to be finished first")
            folder = self.backup_folder(state)
            if folder is None:
                raise InstallerError("BACKUP_NOT_SET_UP")
            if tier not in backups.TIERS:
                raise InstallerError("BACKUP_TIER_UNSUPPORTED", tier)
            journal = self._backup_journal()
            journal["current"] = {"state": "running", "tier": tier, "started": iv.now().isoformat()}
            self._save_backup_journal(journal)
            if models is None:
                models = self.backup_models(state) and (tier == "full" or hourly)
            args = (state, folder, tier, models, hourly)
            # A backup run on the caller's own thread (tonight's, the first, an update's) counts as running
            # too, so nothing else starts beside it.
            self._backup_thread = (
                threading.Thread(target=self._run_backup, args=args, name="backup", daemon=True)
                if background
                else threading.current_thread()
            )
            if background:
                self._backup_thread.start()
        if not background:
            try:
                self._run_backup(*args)
            finally:
                self._backup_thread = None
        return self.backup_view()

    def _release(self) -> dict[str, Any]:
        """The installer build that runs the hub, kept in each backup for a standby server to follow."""
        me = None
        if self.settings.self_container:
            try:
                me = self.driver().inspect(self.settings.self_container)
            except InstallerError:
                pass
        return {**self.updater.running(), "installer": me.image if me else ""}

    def _run_backup(
        self,
        state: iv.InterviewState,
        folder: str,
        tier: str,
        models: bool,
        hourly: bool = False,
    ) -> None:
        clock = self._apply_overrides.get("clock") or (lambda: iv.now())
        try:
            if not hourly:
                before = self._backup_journal().get("last_success") or {}
                last = int(before.get("size") or 0) if before.get("tier") == tier else 0
                need = backups.room_needed(
                    self.driver(), state.plan, tier, remote.is_remote(folder), last  # type: ignore[arg-type]
                )  # fmt: skip
                library.scratch_room(self._scratch(), need, self._free_bytes)
            result = backups.create_backup(
                self.driver(),
                state.plan,  # type: ignore[arg-type]
                self.store.load_secrets(),
                state.model_dump(mode="json"),
                folder,
                self._scratch(),
                tier=tier,
                clock=clock,
                release=self._release(),
                hourly=hourly,
            )
        except Exception as raw:  # noqa: BLE001 - reported with a catalogue code, never raw
            exc = (
                raw
                if isinstance(raw, InstallerError)
                else InstallerError("BACKUP_FAILED", type(raw).__name__)
            )
            outcome = {"state": "failed", "tier": tier, "error": exc.to_dict()}
            log.warning("backup failed with %s", exc.code)
        else:
            outcome = {"state": "done", "tier": tier, "name": result.name, "size": result.size}
        # Also after a failed backup file: the two do not depend on each other.
        if models and library.here(self.driver(), state.install_id):
            outcome["models"] = self._copy_models(state, folder)
        if outcome["state"] == "done":
            try:
                outcome["removed"] = self._prune(state.install_id, folder, models_too=not hourly)
            except InstallerError as exc:
                # The backup itself worked; failing to tidy up is shown as a warning.
                outcome["warning"] = InstallerError(
                    "BACKUP_PRUNE_FAILED", f"{exc.code}: {exc.detail}"
                ).to_dict()
        outcome["finished"] = iv.now().isoformat()
        with self.lock:
            journal = self._backup_journal()
            started = (journal.get("current") or {}).get("started")
            journal["current"] = None
            journal["last"] = {**outcome, "started": started}
            if outcome["state"] == "done":
                journal["last_success"] = journal["last"]
            if not hourly:
                journal["tell"] = self._backup_notice(journal)
            self._save_backup_journal(journal)
        self.tell_backup()
        if outcome["state"] == "done":
            for desktops in self.all_desktops():
                try:
                    desktops.after_backup(tier)
                except InstallerError as exc:
                    log.warning("the shared desktop's settings were kept after the backup: %s", exc.code)

    def _prune(self, install_id: str, folder: str, models_too: bool = False) -> list[str]:
        secrets = self.store.load_secrets()
        names = [b["name"] for b in backups.list_folder(self.driver(), install_id, folder, secrets)]
        drop = backups.to_remove(names, install_id)
        backups.remove_from_folder(self.driver(), install_id, folder, drop, secrets)
        if models_too and (self._backup_journal().get("models") or {}).get("place") == folder:
            # Also with the model files turned off since: their copies go with the backups they belong to.
            kept = [at for n in names if n not in drop and (at := backups.made_at(n, install_id))]
            library.prune(self.driver(), install_id, folder, secrets, kept)
        return drop

    # The model files (V1-BACK-09)

    def backup_models(self, state: iv.InterviewState) -> bool:
        """Whether the backups copy the model files: on unless the owner turned it off."""
        return state.outputs.get("backup.setup", {}).get("models") != "off"

    def set_backup_models(self, on: bool) -> dict[str, Any]:
        with self.lock:
            self._busy()
            state = self.load()
            if self.backup_folder(state) is None:
                raise InstallerError("BACKUP_NOT_SET_UP")
            if on and not self.backup_models(state):
                # Turned on again: a first copy may be made there, whatever became of the ones before.
                journal = self._backup_journal()
                journal["models"] = {**(journal.get("models") or {}), "place": None}
                self._save_backup_journal(journal)
            setup = {**state.outputs.get("backup.setup", {}), "models": "on" if on else "off"}
            state.outputs["backup.setup"] = setup
            self.save(state)
        return self.backup_view()

    def _copy_models(self, state: iv.InterviewState, folder: str) -> dict[str, Any]:
        """Copies the model files, and writes down how it went."""
        shown = -1

        def progress(done: float) -> None:
            nonlocal shown
            if int(done * 100) != shown:
                shown = int(done * 100)
                with self.lock:
                    journal = self._backup_journal()
                    if journal.get("current"):
                        journal["current"]["models"] = shown
                        self._save_backup_journal(journal)

        known = self._backup_journal().get("models") or {}
        try:
            progress(0.0)
            copied = library.copy(
                self.driver(), state.install_id, folder, self.store.load_secrets(),
                first=known.get("place") != folder, progress=progress,
            )  # fmt: skip
        except Exception as raw:  # noqa: BLE001 - reported with a catalogue code, never raw
            exc = (
                raw
                if isinstance(raw, InstallerError)
                else InstallerError("BACKUP_MODELS_FAILED", type(raw).__name__)
            )
            log.warning("the model files were not copied: %s", exc.code)
            result: dict[str, Any] = {"state": "failed", "error": exc.to_dict()}
        else:
            result = {"state": "done", **copied}
        result["at"] = iv.now().isoformat()
        with self.lock:
            journal = self._backup_journal()
            record = {**(journal.get("models") or {}), "last": result}
            if result["state"] == "done":
                record.update(last_success=result, place=folder)
            journal["models"] = record
            self._save_backup_journal(journal)
        return result

    # A backup that failed reaches the owner (V1-BACK-11)

    def _backup_notice(self, journal: dict[str, Any]) -> dict[str, Any]:
        """What the hub is told of the backup that just ended: that it failed, and why, or that all is well,
        which closes the alert."""
        last = journal.get("last") or {}
        models = last.get("models") or {}
        broken = last.get("error") or models.get("error") or last.get("warning")
        if not broken:
            return {"ok": True, "title": "Backups work again", "message": ""}
        entry = _error_view(broken.get("code"))
        good = (journal.get("last_success") or {}).get("finished")
        if last.get("error"):
            title = "The hub's backup failed"
            kept = f" The last good one is from {good[:10]}." if good else " There is no good one yet."
        elif models.get("error"):
            title, kept = "The model files were not backed up", " The rest of the backup is fine."
        else:
            title, kept = "Old backups were not removed", " The backup itself is fine."
        detail = str(broken.get("detail") or "")
        if broken.get("code") not in ("BACKUP_NO_ROOM",):
            detail = ""  # only plain sentences of ours go into an alert
        message = " ".join(t for t in (entry["message"], detail) if t) + kept
        return {"ok": False, "title": title, "message": message}

    def tell_backup(self) -> bool:
        """Tells the hub how the last backup went. One that does not answer is told at a later round."""
        notice = self._backup_journal().get("tell")
        if not notice:
            return False
        secrets = self.store.load_secrets()
        if not secrets.has(comp.HUB_API_KEY):
            return False
        hub = self._hub or HubClient(comp.hub_url())
        try:
            hub.backup_notice(secrets.get(comp.HUB_API_KEY), **notice)
        except InstallerError as exc:
            log.info("the hub was not told about the backup yet: %s", exc.code)
            return False
        with self.lock:
            journal = self._backup_journal()
            if journal.get("tell") == notice:
                journal["tell"] = None
                self._save_backup_journal(journal)
        return True

    def _free_bytes(self, path: Any) -> int:
        override = self._apply_overrides.get("free_bytes")
        return override(path) if override else shutil.disk_usage(path).free

    # The nightly schedule (decision 88, V1-BACK-03)

    def backup_due(self, now: Any) -> bool:
        """Whether tonight's backup should run: set up, installed, past the hour, and not yet run today."""
        state = self.load()
        if state.stage is not iv.Stage.SUMMARY or self.backup_folder(state) is None:
            return False
        if now.hour < self.settings.backup_hour or self.updater.active():
            return False
        journal = self._backup_journal()
        return journal.get("scheduled_for") != now.date().isoformat() and not journal.get("current")

    def run_schedule_once(self, now: Any = None) -> bool:
        now = now or self.local_now()
        with self.lock:
            if not self.backup_due(now):
                return False
            journal = self._backup_journal()
            journal["scheduled_for"] = now.date().isoformat()
            self._save_backup_journal(journal)
        try:
            self.start_backup("full", background=False)
        except InstallerError as exc:
            # Busy with an apply, say: recorded so the summary shows why last night's backup did not run.
            with self.lock:
                journal = self._backup_journal()
                journal["last"] = {
                    "state": "failed",
                    "tier": "full",
                    "error": exc.to_dict(),
                    "finished": iv.now().isoformat(),
                }
                journal["tell"] = self._backup_notice(journal)
                self._save_backup_journal(journal)
            self.tell_backup()
        return True

    # The certificate of a hub used at home, renewed on its own (V1-PROXY-09)

    def certificate_due(self, now: Any) -> bool:
        """Whether tonight is the night: the certificate is in its last 30 days, it is night here (or fewer
        than three days are left, when it cannot wait for one), and it was not tried yet today."""
        state = self.load()
        if state.stage is not iv.Stage.SUMMARY or state.plan is None or self.updater.active():
            return False
        if comp.proxy_mode(state.plan) is not Mode.MANAGED:
            return False
        if self._certificate_tried == now.date().isoformat():
            return False
        secrets = self.store.load_secrets()
        if not tls.home_names(state.plan) or not secrets.has(tls.HUB_CERT):
            return False
        left = tls.describe(secrets.get(tls.HUB_CERT)).not_after - now
        night = self.settings.backup_hour <= now.hour < self.settings.backup_hour + 3
        return left < tls.RENEW_BEFORE and (night or left < timedelta(days=3))

    def renew_certificate_once(self, now: Any = None) -> bool:
        """Issues it again from the installation's own authority, which every device trusts already, and gives
        it to the proxy, which is away for a few seconds."""
        now = now or self.local_now()
        with self.lock:
            if not self.certificate_due(now):
                return False
            try:
                self._busy()
            except InstallerError:
                return False  # an apply or a backup is running: at a later minute
            self._certificate_tried = now.date().isoformat()
            plan, env = self.load().plan, self.apply_env()
            self._thread = threading.Thread(target=self._renew_certificate, args=(plan, env), daemon=True)
            self._thread.start()
        self._thread.join()
        return True

    def _renew_certificate(self, plan: Any, env: ApplyEnv) -> None:
        try:
            renew_certificate(plan, env)
            log.info("the hub's certificate for home use was renewed")
        except InstallerError as exc:
            log.error("the hub's certificate for home use was not renewed: %s", exc.code)

    def start_scheduler(self, interval: float = 60) -> threading.Thread:
        def loop() -> None:
            while not self._stop.wait(interval):
                try:
                    self.tell_backup()
                    self.run_schedule_once()
                    self.run_store_updates_once()
                    self.renew_certificate_once()
                    self.check_orcaslicer()
                    self.sync_desktop_files()
                except Exception:  # noqa: BLE001 - the schedule must outlive any one failure
                    log.exception("scheduled backup check failed")

        thread = threading.Thread(target=loop, name="backup-schedule", daemon=True)
        thread.start()
        return thread

    def stop_scheduler(self) -> None:
        self._stop.set()

    def change_backup_folder(
        self, folder: str, move: bool, credentials: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Point backups at another folder, bucket or server, checked by writing to it, moving the existing
        backups there or leaving them where they are, as chosen; the choice is recorded (V1-BACK-07).
        ``credentials``: a bucket's or a server's keys, when it is not the one used until now."""
        with self.lock:
            self._busy()
            state = self.load()
            old = self.backup_folder(state)
            if old is None:
                raise InstallerError("BACKUP_NOT_SET_UP")
            secrets, keys = self.store.load_secrets(), self._with_credentials(credentials)
            if remote.is_remote(folder):
                needed = remote.needs(remote.parse(folder))
                missing = [ref.rsplit(".", 1)[-1] for ref in needed if not keys.has(ref)]
                if missing:
                    raise InstallerError("BACKUP_KEYS_MISSING", ", ".join(missing).replace("_", " "))
            new = backups.check_folder(self.driver(), state.install_id, folder, keys)
            moved = False
            if move and new != old:
                backups.move_folder(self.driver(), state.install_id, old, new, secrets, keys)
                moved = True
            self.store.save_secrets(keys)
            state.outputs["backup.setup"] = {**state.outputs.get("backup.setup", {}), "folder": new}
            self.save(state)
            journal = self._backup_journal()
            changes = journal.setdefault("folder_changes", [])
            changes.append({"from": old, "to": new, "moved": moved, "at": iv.now().isoformat()})
            models = journal.get("models") or {}
            if moved and models.get("place") == old:
                journal["models"] = {**models, "place": new}
            self._save_backup_journal(journal)
        return self.backup_view()

    def wait_backup(self, timeout: float | None = None) -> None:
        if self._backup_thread is not None:
            self._backup_thread.join(timeout)

    def backup_view(self) -> dict[str, Any]:
        state = self.load()
        journal = self._backup_journal()
        last = journal.get("last")
        if last and last.get("error"):
            last = {**last, "error": _error_view(last["error"].get("code"))}
        if last and last.get("warning"):
            last = {**last, "warning": _error_view(last["warning"].get("code"))}
        copies = journal.get("models") or {}
        copied = copies.get("last")
        if copied and copied.get("error"):
            found = copied["error"]
            copied = {**copied, "error": {**_error_view(found.get("code")), "detail": found.get("detail")}}
        return {
            "folder": self.backup_folder(state),
            "set_up": self.backup_folder(state) is not None
            and self.store.load_secrets().has(backups.BACKUP_KEY),
            "tiers": list(backups.TIERS),
            "running": journal.get("current"),
            "last": last,
            "last_success": journal.get("last_success"),
            # The model files' copies beside the backups (V1-BACK-09).
            "models": {
                "on": self.backup_models(state),
                "last": copied,
                "last_success": copies.get("last_success"),
            },
            # Whose settings the backups hold, for the page to name them.
            "apps": [a.title for a in comp.installed_apps(state.plan)] if state.plan else [],
            "schedule": {"hour": self.settings.backup_hour, "keep_daily": 7, "keep_weekly": 4},
            "folder_changes": journal.get("folder_changes", []),
        }

    def _with_credentials(self, credentials: dict[str, str] | None) -> Any:
        """The secret store, with credentials given for a bucket or an SFTP server (round 29) on top."""
        secrets = self.store.load_secrets()
        names = {"access_key": remote.S3_ACCESS_KEY, "secret_key": remote.S3_SECRET_KEY,
                 "password": remote.SFTP_PASSWORD}  # fmt: skip
        for key, value in (credentials or {}).items():
            if value and key in names:
                secrets.put(names[key], value)
        return secrets

    def list_backups(
        self, folder: str | None = None, credentials: dict[str, str] | None = None
    ) -> dict[str, Any]:
        state = self.load()
        folder = folder or self.backup_folder(state)
        if not folder:
            raise InstallerError("BACKUP_NOT_SET_UP")
        found = backups.list_folder(
            self.driver(), state.install_id, folder, self._with_credentials(credentials)
        )
        return {"folder": backups.check_folder_path(folder), "backups": found}

    def _open_backup(
        self, folder: str, name: str, passphrase: str, credentials: dict[str, str] | None = None
    ) -> backups.Opened:
        state = self.load()
        root = self._restore_dir()
        root.mkdir(parents=True, exist_ok=True)
        local = root / "backup.ahbackup"
        backups.fetch(
            self.driver(), state.install_id, folder, name, local, self._with_credentials(credentials)
        )
        try:
            return backups.open_backup(local, passphrase, root / "data")
        finally:
            local.unlink(missing_ok=True)

    def _replaces(self, install_ids: set[str], keeps: list[str]) -> list[str]:
        from manager.driver.base import INSTALL_LABEL

        driver = self.driver()
        found = []
        for install_id in sorted(install_ids):
            selector = {INSTALL_LABEL: install_id}
            found += [f"container {c.name}" for c in driver.list_containers(selector)]
            found += [f"volume {v.name}" for v in driver.list_volumes(selector) if v.name not in keeps]
        return found

    def _keeps(self, install_ids: set[str], opened: backups.Opened) -> list[str]:
        """The volumes here that restoring this backup leaves alone: it cannot refill them (V1-BACK-08)."""
        driver, found = self.driver(), []
        for install_id in sorted(install_ids):
            plan = opened.plan if install_id == opened.plan.install_id else None
            found += backups.kept_volumes(driver, install_id, plan, opened.members)
        return found

    def _models_to_restore(
        self, opened: backups.Opened, folder: str, credentials: dict[str, str] | None
    ) -> dict[str, Any] | None:
        """Which copy of the model files goes with a backup, or None when there is none beside it. A backup
        from before those copies may hold the library itself."""
        if opened.item(backups.LIBRARY[0], "volume", backups.LIBRARY[1]) is not None:
            return None
        return library.plan_restore(
            self.driver(),
            opened.plan.install_id,
            folder,
            self._with_credentials(credentials),
            library.key_of(opened.secrets),
            library.parse_made(opened.manifest.get("created")),
            self._free_bytes(self.settings.data_dir),
        )

    def _refuse_newer(self, opened: backups.Opened) -> None:
        """A backup of a newer version does not go under this one, where its databases do not fit."""
        here, there = self.updater.running()["number"], opened.release.get("number")
        if here is not None and isinstance(there, int) and there > here:
            raise InstallerError(
                "RESTORE_NEWER_BACKUP",
                f"The backup was made by version {opened.release.get('version') or there}; "
                f"this installer is version {self.updater.running()['version'] or here}.",
            )

    def restore_check(
        self, folder: str, name: str, passphrase: str, credentials: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Open and check a backup without changing anything, and say what restoring it would replace."""
        with self.lock:
            self._busy()
            opened = self._open_backup(folder, name, passphrase, credentials)
            current = self.load()
            ids = {current.install_id, opened.plan.install_id}
            keeps = self._keeps(ids, opened)
            replaces = self._replaces(ids, keeps)
            shutil.rmtree(self._restore_dir(), ignore_errors=True)
            self._refuse_newer(opened)
            found, unread = None, None
            try:
                found = self._models_to_restore(opened, folder, credentials)
            except InstallerError as exc:
                if exc.code == "RESTORE_NO_ROOM":
                    raise
                unread = {**_error_view(exc.code), "detail": exc.detail}
        manifest = opened.manifest
        own = backups.library_volume(opened.plan.install_id)
        restored = found is not None or opened.item(backups.LIBRARY[0], "volume", backups.LIBRARY[1])
        return {
            "name": name,
            "created": manifest.get("created"),
            "tier": manifest.get("tier"),
            "install_id": opened.plan.install_id,
            "hostnames": dict(opened.plan.hostnames),
            "components": {k: v.mode.value for k, v in opened.plan.components.items()},
            "replaces": replaces,
            "keeps": [name for name in keeps if not (restored and name == own)],
            # Where the models' files come from: this backup, this machine, or nowhere.
            "model_files": "restored" if restored else "kept" if own in keeps else "missing",
            "models": {k: found[k] for k in ("at", "files", "size")} if found else None,
            "models_error": unread,
        }

    def restore(
        self,
        folder: str,
        name: str,
        passphrase: str,
        hostnames: dict[str, str] | None = None,
        confirm: bool = False,
        background: bool = True,
        credentials: dict[str, str] | None = None,
        without_models: bool = False,
    ) -> dict[str, Any]:
        """Restore a backup, onto new hostnames if given (V1-BACK-04). Refuses to replace anything that
        exists unless confirmed (V1-BACK-06)."""
        with self.lock:
            self._busy()
            opened = self._open_backup(folder, name, passphrase, credentials)
            return self.restore_opened(
                opened, folder, hostnames, confirm, background, credentials, without_models
            )

    def restore_opened(
        self,
        opened: backups.Opened,
        folder: str,
        hostnames: dict[str, str] | None = None,
        confirm: bool = False,
        background: bool = True,
        credentials: dict[str, str] | None = None,
        without_models: bool = False,
    ) -> dict[str, Any]:
        """The restore itself, once a backup is open and checked. A standby server's take over starts here.
        ``without_models``: leave the model files as they are on this machine."""
        with self.lock:
            current = self.load()
            ids = {current.install_id, opened.plan.install_id}
            keeps = self._keeps(ids, opened)
            replaces = self._replaces(ids, keeps)
            if replaces and not confirm:
                shutil.rmtree(self._restore_dir(), ignore_errors=True)
                raise InstallerError("RESTORE_CONFIRM_NEEDED", "; ".join(replaces))
            state = iv.load_state(opened.interview)
            if state.plan is None or not state.hub_setup_done:
                raise InstallerError("BACKUP_CORRUPT", "the backup is of an installation that never finished")
            mapping = backups.hostname_changes(state.plan, hostnames or {})
            try:
                self._refuse_newer(opened)
                found = None if without_models else self._models_to_restore(opened, folder, credentials)
            except InstallerError:
                shutil.rmtree(self._restore_dir(), ignore_errors=True)
                raise
            rerun = set()
            if mapping:
                rerun = {s for s in iv.required_steps(state) if "hostname" in get_step(s).rerun_on}
            state.plan = backups.rewrite_plan(state.plan, mapping, rerun)
            state.hub_hostname = state.plan.hostnames["hub"]
            for step_id in rerun:
                state.verifications[step_id] = Verification(status=StepStatus.PENDING)
            state.rerun = sorted(set(state.rerun) | rerun)
            # The folder the backup came from is this machine's backup folder from now on.
            outputs = dict(state.outputs.get("backup.setup", {}))
            outputs["folder"] = backups.check_folder_path(folder)
            state.outputs["backup.setup"] = outputs
            state.stage = iv.Stage.APPLY
            state.apply_failed = False
            driver = self.driver()
            detach = (self.settings.self_container,) if self.settings.self_container else ()
            for install_id in sorted(ids):
                teardown(install_id, driver, remove_data=True, detach=detach, keep=keeps)
            # Credentials given for the bucket or server the backup came from stay, for the nightly backups.
            given = self._with_credentials(credentials)
            for ref in (remote.S3_ACCESS_KEY, remote.S3_SECRET_KEY, remote.SFTP_PASSWORD):
                if (credentials or {}) and given.has(ref) and any(credentials.values()):
                    opened.secrets.put(ref, given.get(ref))
            self.store.save_secrets(opened.secrets)
            self.save(state)
            self.store.save_apply({})
            backups.restore_volumes(driver, state.plan, opened)
            self._restorer = backups.Restorer(opened, self._restore_dir() / "loaded.json", found)
            write_atomic(self._restore_dir() / "pending.json", json.dumps(self._restorer.describe()))
        return self.start_apply(background=background)

    def _pending_restore(self) -> backups.Restorer | None:
        """A restore an earlier run of the manager started and did not finish, picked up on resume."""
        record = self._restore_dir() / "pending.json"
        if not record.exists():
            return None
        try:
            self._restorer = backups.Restorer.load(
                json.loads(record.read_text()), self._restore_dir() / "loaded.json"
            )
        except (OSError, ValueError, KeyError):
            return None
        return self._restorer

    def _finish_restore(self) -> None:
        if self._restorer is not None or (self._restore_dir() / "pending.json").exists():
            shutil.rmtree(self._restore_dir(), ignore_errors=True)
            self._restorer = None

    # Files the install API hands out

    def proxy_config(self, kind: str) -> str:
        state = self.load()
        if state.plan is None or comp.proxy_mode(state.plan) is not Mode.CONNECT:
            raise InstallerError("PROXY_CONFIG_UNKNOWN", "this installation does not use an existing proxy")
        return proxyconf.render(kind, state.plan)

    def password_link(self) -> dict[str, Any]:
        """A one-time link to the hub's own page where the owner chooses the password of their login
        (V1-AUTH-06, round 29). The hub makes it for the owner's login in LLDAP; the link is handed back and
        never stored or logged."""
        from manager import authelia

        state = self.load()
        plan = state.plan
        phases = {p["id"]: p["status"] for p in (self.store.load_apply() or {}).get("phases", [])}
        secrets = self.store.load_secrets()
        if plan is None or phases.get("hub_setup") != "done" or not secrets.has(comp.HUB_API_KEY):
            raise InstallerError("AUTH_LINK_NOT_YET", "the hub is not set up yet")
        hub = self._hub or HubClient(comp.hub_url())
        found = hub.password_link(secrets.get(comp.HUB_API_KEY), authelia.owner_email(plan))
        return {"link": found["link"], "expires_in_minutes": found.get("expires_in_minutes", 30)}

    def store_password_link(self) -> dict[str, Any]:
        """A one-time link to WordPress's own page where the owner chooses the store administrator's password
        (V2-STORE-07). Handed back only, never stored or logged."""
        from manager import store

        plan = self.load().plan
        if plan is None or comp.store_mode(plan) is not Mode.MANAGED:
            raise InstallerError("STORE_LINK_NOT_YET", "the installer does not run a store here")
        phases = {p["id"]: p["status"] for p in (self.store.load_apply() or {}).get("phases", [])}
        if phases.get("store") != "done":
            raise InstallerError("STORE_LINK_NOT_YET", "the store is not set up yet")
        cli = (self._apply_overrides.get("wp_cli") or store.wp_cli)(plan, self.driver())
        link = store.password_link(plan, cli, self.store.load_secrets())
        return {"link": link, "expires_in_minutes": store.LINK_MINUTES, "user": store.admin_user(plan)}

    # Printers (B41): added from here, during the install and any time after.

    def _printers_ctx(self) -> tuple[Any, StepContext]:
        from manager import farm_printers

        state = self.load()
        if state.stage is not iv.Stage.SUMMARY or not farm_printers.available(state.plan):
            raise InstallerError("STEP_NOT_YET", "OpenPrintHQ Farm has to be installed first")
        return state.plan, self._ctx(state)

    def printers_view(self) -> dict[str, Any]:
        """The printers in OpenPrintHQ Farm and those OpenPrintHQ Link sees, for the Printers page."""
        from manager import farm_printers

        plan, ctx = self._printers_ctx()
        return farm_printers.view(plan, ctx.http, ctx.secrets)

    def add_printer(self, request: dict[str, str]) -> dict[str, Any]:
        """Adds a printer to OpenPrintHQ Farm with what its owner typed. The access code, password or key goes
        to the farm only: it is not stored, logged or returned."""
        from manager import farm_printers

        with self.lock:
            plan, ctx = self._printers_ctx()
            added = farm_printers.add(ctx.http, ctx.secrets, request)
        log.info("printer %s added to OpenPrintHQ Farm at %s", added.get("name"), added.get("address"))
        return {"added": added, "printers": farm_printers.view(plan, ctx.http, ctx.secrets)}

    def remove_printer(self, printer_id: int) -> dict[str, Any]:
        """Removes a printer from OpenPrintHQ Farm by the farm's id for it. Its print history stays in the
        farm; nothing on the printer changes, and it can be added again from the Printers page."""
        from manager import farm_printers

        with self.lock:
            plan, ctx = self._printers_ctx()
            removed = farm_printers.remove(ctx.http, ctx.secrets, printer_id)
        log.info("printer %s removed from OpenPrintHQ Farm", removed.get("name") or removed.get("id"))
        return {"removed": removed, "printers": farm_printers.view(plan, ctx.http, ctx.secrets)}

    def link_pairing_code(self) -> dict[str, Any]:
        """A one-time code for a printer site to pair with OpenPrintHQ Link (B33), with the hub's address and
        the command for each kind of computer that uses both. Handed back only; the Link server keeps its
        hash. The step's own result is cleared, so it checks again for the new site."""
        from manager import link

        with self.lock:
            state = self.load()
            plan = state.plan
            if (
                state.stage is not iv.Stage.SUMMARY
                or plan is None
                or comp.link_mode(plan) is not Mode.MANAGED
            ):
                raise InstallerError("STEP_NOT_YET", "OpenPrintHQ Link has to be installed first")
            ctx = self._ctx(state, "link.site")
            code = link.pairing_code(ctx.http, ctx.secrets)
            state.verifications.pop("link.site", None)
            self.save(state)
        hub = comp.link_public_url(plan)
        return {
            "key": code,
            "key_label": "The pairing code, shown this once",
            "hub": hub,
            "command": link.docker_command(hub, code),
            "commands": link.commands(hub, code),
            "expires_in_minutes": link.CODE_MINUTES,
        }

    def remove_link_site(self, site_id: str) -> dict[str, Any]:
        """Ends a printer site's access to this hub, for a computer that is lost, stolen or replaced
        (V2-LINK-08). Its printers stay in the farm, offline. The step's own result is cleared, so it checks
        again without the site."""
        from manager import farm_printers, link

        with self.lock:
            state = self.load()
            plan = state.plan
            if (
                state.stage is not iv.Stage.SUMMARY
                or plan is None
                or comp.link_mode(plan) is not Mode.MANAGED
            ):
                raise InstallerError("STEP_NOT_YET", "OpenPrintHQ Link has to be installed first")
            ctx = self._ctx(state, "link.site")
            link.remove_site(ctx.http, ctx.secrets, site_id)
            state.verifications.pop("link.site", None)
            self.save(state)
        log.info("printer site %s removed from OpenPrintHQ Link", site_id)
        # Removed, whatever the farm says now: one that does not answer must not look like a failed removal.
        try:
            printers = farm_printers.view(plan, ctx.http, ctx.secrets)
        except InstallerError:
            printers = None
        return {"removed": {"id": site_id}, "printers": printers}

    def addon_key(self, companion: str) -> dict[str, Any]:
        """A key in the hub for one of its companions, shown once with the hub's address (V2-ADD-01). Making
        another revokes the one the installer made before (V2-ADD-02). The key is handed back only; the step
        keeps the key's id, to ask the hub about its first use."""
        from manager.steps import addons

        found = addons.COMPANIONS.get(companion)
        if found is None:
            raise InstallerError("ADDON_UNKNOWN", companion)
        step_id = f"addon.{companion}"
        with self.lock:
            state = self.load()
            if state.stage is not iv.Stage.SUMMARY or not state.hub_hostname:
                raise InstallerError("STEP_NOT_YET", "the hub has to be installed and set up first")
            secrets = self.store.load_secrets()
            hub = self._hub or HubClient(comp.hub_url())
            api_key = secrets.get(comp.HUB_API_KEY)
            previous = state.outputs.get(step_id, {}).get("key_id")
            if previous:
                try:
                    hub.revoke_key(api_key, previous)
                except InstallerError:
                    log.warning("could not revoke the previous %s key", companion)
            made = hub.mobile_key(api_key, found.key_name, list(found.scopes), found.bind_instance)
            state.outputs[step_id] = {"key_id": str(made["id"])}
            state.verifications.pop(step_id, None)
            self.save(state)
        return {"key": made["key"], "hub": f"https://{state.hub_hostname}", "name": found.key_name}

    # New OrcaSlicer releases (V2-ORCA-17)

    def _orca_file(self) -> Any:
        return self.settings.data_dir / "orcaslicer-updates.json"

    def _orca_journal(self) -> dict[str, Any]:
        try:
            journal = json.loads(self._orca_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return journal if isinstance(journal, dict) else {}

    def _save_orca_journal(self, journal: dict[str, Any]) -> None:
        write_atomic(self._orca_file(), json.dumps(journal, indent=2))

    def orcaslicer_update_view(self, state: iv.InterviewState | None = None) -> dict[str, Any] | None:
        """What OrcaSlicer the installation runs, and a newer release waiting for the owner. None before the
        install has finished, or without the OrcaSlicer desktop."""
        from manager.plan.models import desktop_key

        state = state or self.load()
        plan = state.plan
        if state.stage is not iv.Stage.SUMMARY or plan is None:
            return None
        if comp.orcaslicer_mode(plan) is not Mode.MANAGED:
            return None
        running = comp.orcaslicer_desktop_image(plan).split("@", 1)[0].rsplit(":", 1)[1]
        journal = self._orca_journal()
        offer = journal.get("offer")
        try:
            newer = bool(offer) and desktop_key(offer["desktop_tag"]) > desktop_key(running)
        except (KeyError, TypeError, ValueError):
            newer = False
        return {
            "running": running,
            "version": running.split("-ls", 1)[0],
            "offer": offer if newer else None,
            "checked_at": journal.get("checked_at"),
            "error": journal.get("error"),
        }

    def check_orcaslicer(self, force: bool = False, now: datetime | None = None) -> dict[str, Any] | None:
        """Read OrcaSlicer's latest release (every 12 hours, or now when forced) and tell the hub once about a
        newer one."""

        from manager import orcaslicer_updates as ou

        if self.orcaslicer_update_view() is None:
            return None
        journal = self._orca_journal()
        now = now or datetime.now(UTC)
        if force or ou.due(journal, now):
            fetch = self._apply_overrides.get("orca_fetch") or ou.fetch
            try:
                journal.update(checked_at=now.isoformat(), error=None, offer=fetch().model_dump(mode="json"))
            except InstallerError as exc:
                journal.update(checked_at=now.isoformat(), error=exc.to_dict())
            self._save_orca_journal(journal)
        view = self.orcaslicer_update_view()
        offer = view["offer"] if view else None
        if offer and journal.get("notified") != offer["desktop_tag"]:
            from manager.plan.models import OrcaSlicerPins

            if self._orca_notice(OrcaSlicerPins(**offer), ready=True):
                journal["notified"] = offer["desktop_tag"]
                self._save_orca_journal(journal)
        return view

    def _orca_notice(self, pins: Any, ready: bool) -> bool:
        from manager import orcaslicer_updates as ou

        secrets = self.store.load_secrets()
        if not secrets.has(comp.HUB_API_KEY):
            return False
        hub = self._hub or HubClient(comp.hub_url())
        try:
            hub.update_notice(
                secrets.get(comp.HUB_API_KEY),
                ou.PART,
                pins.desktop_tag,
                ou.title(pins),
                ou.message(pins),
                ready,
            )
        except InstallerError as exc:
            log.warning("could not tell the hub about OrcaSlicer %s: %s", pins.desktop_tag, exc.code)
            return False
        return True

    def accept_orcaslicer(self, background: bool = True) -> dict[str, Any]:
        """The owner takes the newer OrcaSlicer: its pins go into the plan and the update is applied,
        replacing the desktop (and each person's, as they next start), its router and the farm's slicing
        service. Everything in their volumes stays."""
        from manager.plan.models import OrcaSlicerPins

        with self.lock:
            self._busy()
            state = self.load()
            view = self.orcaslicer_update_view(state)
            if not view or not view["offer"]:
                raise InstallerError("ORCA_UPDATE_NONE")
            state.plan = state.plan.model_copy(update={"orcaslicer": OrcaSlicerPins(**view["offer"])})
            self.save(state)
        log.info("installing OrcaSlicer %s", view["offer"]["desktop_tag"])
        return self.apply_update(background=background)

    def _orcaslicer_installed(self) -> None:
        """After an apply: the hub's alert about the release now running is closed."""
        state = self.load()
        pins = state.plan.orcaslicer if state.plan else None
        journal = self._orca_journal()
        if (
            pins is None
            or journal.get("notified") != pins.desktop_tag
            or journal.get("installed") == pins.desktop_tag
        ):
            return
        if comp.orcaslicer_desktop_image(state.plan) != pins.desktop_image:
            return
        if self._orca_notice(pins, ready=False):
            journal["installed"] = pins.desktop_tag
            self._save_orca_journal(journal)

    # The store's updates (V2-UPD-01 to V2-UPD-03)

    def _store_updates_file(self) -> Any:
        return self.settings.data_dir / "store-updates.json"

    def _store_updates_journal(self) -> dict[str, Any]:
        path = self._store_updates_file()
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_store_updates_journal(self, journal: dict[str, Any]) -> None:
        path = self._store_updates_file()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(journal, indent=2), encoding="utf-8")
        tmp.replace(path)

    def _store_cli(self, plan: Any) -> Any:
        from manager import store

        override = self._apply_overrides.get("wp_cli")
        if override is not None:
            return override(plan, self.driver())
        return store.wp_cli(plan, self.driver(), snapshots=True)

    def _store_ready_plan(self) -> Any:
        from manager import store_updates

        state = self.load()
        plan = store_updates.managed(state.plan)
        phases = {p["id"]: p["status"] for p in (self.store.load_apply() or {}).get("phases", [])}
        if state.stage is not iv.Stage.SUMMARY or phases.get("store") != "done":
            raise InstallerError("STORE_LINK_NOT_YET", "the store is not set up yet")
        return plan

    def store_updates_view(self) -> dict[str, Any] | None:
        state = self.load()
        if state.plan is None or comp.store_mode(state.plan) is not Mode.MANAGED:
            return None
        return self._store_updates_journal()

    def store_update(self, include_major: bool = False, by: str = "owner") -> dict[str, Any]:
        """Checks the store and applies what is due, major releases too when asked (V2-UPD-01). Snapshotted
        first and rolled back on failure (V2-UPD-02); only a store the installer runs (V2-UPD-03)."""
        from manager import store_updates

        with self.lock:
            self._busy()
            plan = self._store_ready_plan()
            journal = self._store_updates_journal()
            if journal.get("running"):
                raise InstallerError("APPLY_RUNNING", "the store is being updated")
            journal["running"] = True
            self._save_store_updates_journal(journal)
        started = iv.now()
        try:
            outcome = store_updates.run(
                plan,
                self._store_cli(plan),
                self.store.load_secrets(),
                started.strftime("%Y%m%dT%H%M%SZ"),
                include_major=include_major,
            )
        except InstallerError as exc:
            outcome = {"state": "failed", "error": exc.to_dict()}
        outcome.update(by=by, at=started.isoformat())
        with self.lock:
            journal = self._store_updates_journal()
            journal["running"] = False
            journal["last"] = outcome
            if outcome.get("snapshot") and outcome.get("state") == "updated":
                journal["snapshot"] = {"name": outcome["snapshot"], "at": started.isoformat()}
            self._save_store_updates_journal(journal)
        return journal

    def store_rollback(self) -> dict[str, Any]:
        """Puts the store back to the snapshot taken before its last update (V2-UPD-02)."""
        from manager import store_updates

        with self.lock:
            self._busy()
            plan = self._store_ready_plan()
            journal = self._store_updates_journal()
            snap = (journal.get("snapshot") or {}).get("name")
            if not snap:
                raise InstallerError("STORE_NO_SNAPSHOT")
            store_updates.rollback(plan, self._store_cli(plan), self.store.load_secrets(), snap)
            journal["snapshot"] = None
            journal["last"] = {"state": "rolled_back_by_owner", "snapshot": snap, "at": iv.now().isoformat()}
            self._save_store_updates_journal(journal)
        return journal

    def store_updates_due(self, now: Any) -> bool:
        """Tonight's automatic check: the store installed and running, an hour after the backup's hour, once a
        day."""
        state = self.load()
        if state.stage is not iv.Stage.SUMMARY or state.plan is None:
            return False
        if comp.store_mode(state.plan) is not Mode.MANAGED or now.hour < self.settings.backup_hour + 1:
            return False
        if self.updater.active():
            return False
        journal = self._store_updates_journal()
        return journal.get("auto_for") != now.date().isoformat() and not journal.get("running")

    def run_store_updates_once(self, now: Any = None) -> bool:
        now = now or self.local_now()
        with self.lock:
            if not self.store_updates_due(now):
                return False
            journal = self._store_updates_journal()
            journal["auto_for"] = now.date().isoformat()
            self._save_store_updates_journal(journal)
        try:
            self.store_update(include_major=False, by="schedule")
        except InstallerError as exc:
            log.warning("the store's nightly update did not run: %s", exc.code)
        return True

    def store_connector(self) -> str:
        """The hub's connector for an existing WooCommerce, made for this hub (V2-STORE-08). It calls the hub
        at
        its own name, from wherever that store runs."""
        from manager import store

        state = self.load()
        if not state.hub_hostname:
            raise InstallerError("INTERVIEW_INCOMPLETE", "the hub's name is not known yet")
        return store.connector(state.hub_hostname, f"https://{state.hub_hostname}")

    def ca_certificate(self) -> str:
        secrets = self.store.load_secrets()
        if not secrets.has(tls.CA_CERT):
            raise InstallerError("TLS_NO_AUTHORITY")
        return secrets.get(tls.CA_CERT)

    def _tls_view(self, state: iv.InterviewState, secrets: Any) -> dict[str, Any]:
        plan = state.plan
        if plan is None or comp.proxy_mode(plan) is not Mode.MANAGED:
            return {"mode": None}
        mode = comp.proxy_option(plan, "tls", "lan")
        view: dict[str, Any] = {"mode": mode}
        if mode == "lan":
            view["authority_ready"] = secrets.has(tls.CA_CERT)
            view["download"] = "ca.crt"
            view["trust_instructions"] = tls.TRUST_INSTRUCTIONS
        return view

    # The license agreement (B9, B12 to B17): its current text accepted before anything else, and every
    # acceptance recorded here and sent to the record service with the installation's fingerprint

    def license_view(self) -> dict[str, Any]:
        body = self.terms.current(refresh=True)
        return lic.view(body, self.store.load_license(), self.terms.source, self.license_public_key)

    def license_accepted(self) -> bool:
        """Whether the text in force has a recorded, signed acceptance here; a new text is asked again."""
        return (
            lic.accepted_for(self.store.load_license(), self.terms.current(), self.license_public_key)
            is not None
        )

    def accept_license(self, version: str, by: str) -> dict[str, Any]:
        """Accepts the text in force: sends the acceptance to the record service and keeps it with the signed
        receipt. Without a receipt that checks, nothing is accepted (B19). The same text again keeps the first
        record."""
        from manager import __version__

        body = self.terms.current()
        with self.lock:
            saved = self.store.load_license()
            if lic.accepted_for(saved, body, self.license_public_key) is None:
                acceptance = lic.acceptance(body, version, by, self.install_fingerprint(), __version__)
                acceptance["sent"] = lic.record(
                    self.settings.license_record_url, acceptance, self.license_public_key, self.license_post
                )
                self.store.save_license(lic.saved_form([*lic.records(saved), acceptance]))
        return self.license_view()

    def install_fingerprint(self) -> str:
        """The installation's fingerprint (B16): its random install ID with the identifier Docker gives this
        machine, hashed one way."""
        try:
            # Without keeping the driver: the license comes before anything else uses Docker.
            driver = self._driver if self._driver is not None else self._driver_factory()
            engine = driver.host_info().engine_id
        except InstallerError:
            engine = ""
        return lic.install_fingerprint(self.load().install_id, engine)

    # The view the API and UI read

    def _step_view(self, state: iv.InterviewState, step_id: str) -> dict[str, Any]:
        definition = get_step(step_id)
        explain, act, action = definition.for_plan(state.plan)
        return {
            "id": step_id,
            "title": definition.title,
            "explain": explain,
            # Why the step is pending again, after a restore onto a new name (decision 102).
            "rerun_note": (
                (definition.rerun_note or "The hub has a new name, so this is checked again.")
                if step_id in state.rerun
                else ""
            ),
            "act": {
                "link": act.link,
                "link_label": act.link_label,
                "download": act.download,
                "download_label": act.download_label,
            },
            # A button the screen offers, which posts to `path` under the install API (V1-AUTH-06).
            "action": (
                {"id": action.id, "label": action.label, "path": action.path, "note": action.note}
                if action
                else None
            ),
            "collect": [
                {
                    "name": f.name,
                    "label": f.label,
                    "kind": f.kind,
                    "required": f.required,
                    "help": f.help,
                    "default": f.default,
                }
                for f in definition.collect
            ],
            "verify_description": definition.verify_description,
            "deferrable": definition.deferrable,
            "after_apply": definition.after_apply,
            "optional": definition.optional and step_id not in iv.tunnel_steps(state),
            "downloads": [{"label": label, "path": path} for label, path in definition.downloads],
            # What a step waiting on the user shows, such as the command to run from outside.
            "show": {
                k: v
                for k, v in state.outputs.get(step_id, {}).items()
                if k in ("command", "url", "expires_at", "records", "recheck_seconds")
            },
            "result": _verification_view(state.verifications.get(step_id)),
        }

    def view(self, state: iv.InterviewState | None = None) -> dict[str, Any]:
        state = state or self.load()
        secrets = self.store.load_secrets()
        block, later = iv.pending_steps(state)
        steps = [self._step_view(state, step_id) for step_id in iv.required_steps(state)]
        return {
            "api_version": 1,
            "install_id": state.install_id,
            "license": {"accepted": self.license_accepted(), "version": lic.version_of(self.terms.current())},
            "stage": state.stage.value,
            "stages": [s.value for s in iv.ORDER],
            # After an installation or a change that failed: whether the answers, or the hub's name alone, can
            # still be corrected.
            "answers_open": iv.answers_open(state),
            "name_open": iv.name_open(state),
            # The install has finished once. Until then where the hub is used can be corrected with its name.
            "installed": state.installed or state.stage is iv.Stage.SUMMARY,
            "preflight": {
                "printer_address": state.printer_address,
                "checks": [
                    {
                        "id": cid,
                        "title": CHECK_TITLES.get(cid, cid),
                        "requirement": CHECK_REQUIREMENTS.get(cid),
                        **_verification_view(v),
                    }
                    for cid, v in ordered_checks(iv.preflight_results(state))
                ],
            },
            "access": {
                # The shop's name (B27): the name the hub, its sign-in page and its emails show.
                "shop_name": state.workspace_name,
                "shop_name_help": iv.SHOP_NAME_HELP,
                "dns_help": {"title": iv.DNS_HELP_TITLE, "paragraphs": list(iv.DNS_HELP)},
                "away_from_home": state.away_from_home,
                "hub_hostname": state.hub_hostname,
                # Away from home, the hub's name has no DNS record yet (B11): said, not refused, since the
                # record may be on its way.
                "name_warning": (
                    iv.no_dns_warning(state.hub_hostname)
                    if state.away_from_home and state.hub_name_resolves is False
                    else None
                ),
                # Where the apps the installer runs are served: paths of the hub's name (decision 133).
                "auth_url": f"https://{state.hub_hostname}{comp.AUTH_PATH}" if state.hub_hostname else None,
                "farm_url": f"https://{state.hub_hostname}{comp.OPHQ_PATH}" if state.hub_hostname else None,
                # Where the OrcaSlicer desktop is opened, when it is installed (round 30).
                # Where the model library is opened (round 34).
                "models_url": (
                    f"https://{state.hub_hostname}{comp.MODELS_PATH}/" if state.hub_hostname else None
                ),
                "orcaslicer_url": (
                    f"https://{state.hub_hostname}{comp.ORCASLICER_PATH}/" if state.hub_hostname else None
                ),
                # Laser Crafting's tools, when chosen (V2-CRAFT-03).
                "laser_url": (
                    f"https://{state.hub_hostname}{comp.LASER_PATH}/"
                    if state.hub_hostname and "laser" in state.crafts
                    else None
                ),
                "hostnames": iv.hostnames(state),
            },
            "components": {
                "questions": [
                    {
                        "name": info.name,
                        "title": info.title,
                        "choices": list(info.choices),
                        "skip_consequence": info.skip_consequence,
                        "about": info.about,
                        "labels": dict(info.labels),
                        "recommended": info.recommended,
                        # A desktop app (manager.desktop_apps): asked who uses each desktop, as OrcaSlicer.
                        "desktop": name in comp.APP_CATALOG,
                    }
                    for name, info in comp.COMPONENTS.items()
                    if name in comp.components_for(is_arm(iv.preflight_results(state)))
                ],
                "answers": {k: v.model_dump(exclude_none=True) for k, v in state.components.items()},
                # What the hub is for (V2-CRAFT-01): 3D printing always, and the optional crafts chosen.
                "crafts": [
                    {"name": name, "title": title, "about": about, "chosen": name in state.crafts}
                    for name, (title, about) in comp.CRAFTS.items()
                    if name in state.crafts or name not in comp.CRAFTS_WITHOUT_TOOLS
                ],
            },
            "steps": steps,
            # The hub's companions, handed off once the hub runs (V2-ADD-01).
            "companions": (
                [self._step_view(state, step_id) for step_id in iv.COMPANION_STEPS]
                if state.stage is iv.Stage.SUMMARY
                else []
            ),
            # Where the installer is reached once installed (B45): under the hub's name.
            "manage_url": comp.manage_url(state.plan)
            if state.stage is iv.Stage.SUMMARY and state.plan is not None
            else None,
            # The Printers page (B41): with OpenPrintHQ Farm installed, from the summary on.
            "printers_page": state.stage is iv.Stage.SUMMARY
            and state.plan is not None
            and comp.ophq_mode(state.plan) is Mode.MANAGED,
            # Printers on another network, through OpenPrintHQ Link (B33): optional, so not among the steps
            # still to do, and offered here once the hub runs.
            "printer_sites": (
                [self._step_view(state, "link.site")]
                if state.stage is iv.Stage.SUMMARY and "link.site" in iv.required_steps(state)
                else []
            ),
            "pending": {"blocking": block, "later": later},
            # The outside accounts to create before the keys (V2-OWNER-02).
            "accounts": {"needed": iv.accounts_needed(state), "seen": state.accounts_seen},
            "tls": self._tls_view(state, secrets),
            "plan": state.plan.model_dump(mode="json") if state.plan else None,
            "apply": self.store.load_apply(),
            "rerun": list(state.rerun),
            "backup": self.backup_view() if state.stage is iv.Stage.SUMMARY else None,
            # A standby server, on either side of it (V2-STBY-01).
            "standby": self.standby.view(),
            # One OrcaSlicer desktop for everyone or one each (V2-ORCA-09).
            "orcaslicer_desktops": self.desktops_view(state),
            # The desktop apps, on the summary (V2-APPS-04), and when idle ones are parked (V2-APPS-07).
            "apps": self.apps_view(state),
            "parking": self.parking.view() if state.stage is iv.Stage.SUMMARY else None,
            # Whether the shared desktops share web sign-ins (OPHQ-163).
            "signins": {"shared": comp.shared_signins(state.plan)} if state.plan else None,
            # What may move between people's computers and the desktops (V2-APPS-09).
            "desktop_files": comp.desktop_files(state.plan) if state.plan else state.desktop_files,
            # The store's updates, for a store the installer runs (V2-UPD-01).
            "store_updates": self.store_updates_view() if state.stage is iv.Stage.SUMMARY else None,
            # This installer's build, waiting to be applied (B50).
            "update": self.update_view(state),
            # The release train, and an update to it (V2-TRAIN-01).
            "release": self.updater.view() if state.stage is iv.Stage.SUMMARY or state.installed else None,
            # A newer OrcaSlicer for the desktop and the farm's slicer, waiting for the owner (V2-ORCA-17).
            "orcaslicer_update": self.orcaslicer_update_view(state),
            # Whether each secret is set. Never a value (V1-MGR-03).
            "secrets": {ref: True for ref in secrets.refs()},
        }

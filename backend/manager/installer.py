"""The manager's install service: the interview, preflight, steps and apply, over the data volume.

Every change is loaded from and saved to the data volume under one lock, so the API holds no state of its
own and a restarted manager carries on from what is on disk (V1-MGR-02). Apply runs in a background
thread and records its progress in the apply journal (V1-MGR-05).
"""

import logging
import threading
from collections.abc import Callable
from typing import Any

from manager import components as comp
from manager import interview as iv
from manager import proxyconf, tls
from manager.apply.runner import ApplyEnv, run_apply
from manager.config import Settings
from manager.driver.base import Driver
from manager.errors import InstallerError, lookup
from manager.hubclient import HubClient
from manager.plan import Farm, Mode, StepStatus, Verification
from manager.preflight import CHECK_TITLES, PreflightEnv, run_preflight
from manager.state import StateStore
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


class Installer:
    def __init__(
        self,
        settings: Settings,
        driver_factory: Callable[[], Driver] = _real_driver,
        hub: HubClient | None = None,
        step_context: Callable[["Installer"], StepContext] | None = None,
        apply_overrides: dict[str, Any] | None = None,
        preflight_overrides: dict[str, Any] | None = None,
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
        self._thread: threading.Thread | None = None

    # Plumbing

    def driver(self) -> Driver:
        if self._driver is None:
            self._driver = self._driver_factory()
        return self._driver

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

    def answer_farm(self, farm: Farm, workspace_name: str) -> dict[str, Any]:
        return self._change(lambda s: iv.answer_farm(s, farm, workspace_name))

    def answer_access(self, away_from_home: bool, hub_hostname: str) -> dict[str, Any]:
        return self._change(lambda s: iv.answer_access(s, away_from_home, hub_hostname))

    def answer_components(self, answers: dict[str, iv.ComponentChoice]) -> dict[str, Any]:
        return self._change(lambda s: iv.answer_components(s, answers))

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

    def defer_step(self, step_id: str) -> dict[str, Any]:
        return self._change(lambda s: iv.defer_step(s, step_id, iv.now))

    def go_back(self, stage: iv.Stage) -> dict[str, Any]:
        return self._change(lambda s: iv.go_back(s, stage))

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
        )
        for key, value in self._apply_overrides.items():
            setattr(env, key, value)
        return env

    def start_apply(self, background: bool = True) -> dict[str, Any]:
        with self.lock:
            if self._thread is not None and self._thread.is_alive():
                raise InstallerError("APPLY_RUNNING")
            state = self.load()
            plan = iv.start_apply(state, self.proxy_settings())
            self.save(state)
            view = self.view(state)
        if background:
            self._thread = threading.Thread(target=self._run, args=(plan,), name="apply", daemon=True)
            self._thread.start()
        else:
            self._run(plan)
            view = self.view()
        return view

    def _run(self, plan: Any) -> None:
        try:
            journal = run_apply(plan, self.apply_env(), self.store.load_apply())
        except InstallerError as exc:
            journal = self.store.load_apply() or {}
            journal.update(state="failed", error=exc.to_dict())
            self.store.save_apply(journal)
        with self.lock:
            state = self.load()
            iv.apply_finished(state, journal)
            self.save(state)

    def resume_if_interrupted(self) -> bool:
        """Called at startup: an apply the last run did not finish carries on (V1-MGR-05)."""
        journal = self.store.load_apply()
        state = self.load()
        if journal and journal.get("state") == "running" and state.stage is iv.Stage.APPLY:
            log.info("resuming an interrupted apply")
            self.start_apply()
            return True
        return False

    def wait(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    # Files the install API hands out

    def proxy_config(self, kind: str) -> str:
        state = self.load()
        if state.plan is None or comp.proxy_mode(state.plan) is not Mode.CONNECT:
            raise InstallerError("PROXY_CONFIG_UNKNOWN", "this installation does not use an existing proxy")
        return proxyconf.render(kind, state.plan)

    def auth_blueprint(self) -> str:
        """The Authentik blueprint for this install (V1-AUTH-03). Makes the hub's client secret if needed."""
        from manager import blueprint
        from manager.steps.auth import client_secret

        with self.lock:
            state = self.load()
            if not state.hub_hostname:
                raise InstallerError("INTERVIEW_INCOMPLETE", "the hub's name is needed first")
            ctx = self._ctx(state)
            secret = client_secret(ctx)
            self.store.save_secrets(ctx.secrets)
        return blueprint.render(state.install_id, state.hub_hostname, comp.OIDC_CLIENT_ID, secret)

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

    # The view the API and UI read

    def view(self, state: iv.InterviewState | None = None) -> dict[str, Any]:
        state = state or self.load()
        secrets = self.store.load_secrets()
        block, later = iv.pending_steps(state)
        steps = []
        for step_id in iv.required_steps(state):
            definition = get_step(step_id)
            steps.append(
                {
                    "id": step_id,
                    "title": definition.title,
                    "explain": definition.explain,
                    "act": {
                        "link": definition.act.link,
                        "link_label": definition.act.link_label,
                        "download": definition.act.download,
                        "download_label": definition.act.download_label,
                    },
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
                    "downloads": [{"label": label, "path": path} for label, path in definition.downloads],
                    # What a step waiting on the user shows, such as the command to run from outside.
                    "show": {
                        k: v
                        for k, v in state.outputs.get(step_id, {}).items()
                        if k in ("command", "url", "expires_at")
                    },
                    "result": _verification_view(state.verifications.get(step_id)),
                }
            )
        return {
            "api_version": 1,
            "install_id": state.install_id,
            "stage": state.stage.value,
            "stages": [s.value for s in iv.ORDER],
            "preflight": {
                "printer_address": state.printer_address,
                "checks": [
                    {"id": cid, "title": CHECK_TITLES.get(cid, cid), **_verification_view(v)}
                    for cid, v in sorted(iv.preflight_results(state).items())
                ],
            },
            "farm": {
                "choices": [f.value for f in Farm],
                "value": state.farm.value if state.farm else None,
                "workspace_name": state.workspace_name,
                "locked": state.hub_setup_done,
                "notes": iv.FARM_NOTES,
            },
            "access": {"away_from_home": state.away_from_home, "hub_hostname": state.hub_hostname},
            "components": {
                "questions": [
                    {
                        "name": info.name,
                        "title": info.title,
                        "choices": list(info.choices),
                        "skip_consequence": info.skip_consequence,
                    }
                    for info in comp.COMPONENTS.values()
                ],
                "answers": {k: v.model_dump(exclude_none=True) for k, v in state.components.items()},
            },
            "steps": steps,
            "pending": {"blocking": block, "later": later},
            "tls": self._tls_view(state, secrets),
            "plan": state.plan.model_dump(mode="json") if state.plan else None,
            "apply": self.store.load_apply(),
            # Whether each secret is set. Never a value (V1-MGR-03).
            "secrets": {ref: True for ref in secrets.refs()},
        }

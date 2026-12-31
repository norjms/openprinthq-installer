"""The interview as a state machine over one document (decision 3, V1-MGR-04).

Stages run in order: preflight, farm, access (whether the hub is used away from home, and its name),
components (the three-way question for each), steps (guide and verify for the connected ones), apply and
summary. Every answer, check result and step result is kept in ``InterviewState``, which is saved to the
data volume after every change, so a restart or a refreshed browser resumes exactly where it was
(V1-MGR-02). The plan is built from it when apply starts.

Earlier stages can be revisited until apply starts. After the hub has been set up, the farm is fixed: the
hub records it once and refuses the other farm (invariant 1, V1-FARM-03).
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from manager import components as comp
from manager.errors import InstallerError
from manager.plan import Component, Farm, Mode, Plan, StepStatus, Verification, summarise_validation
from manager.plan.models import valid_hostname
from manager.preflight import blocking
from manager.steps.base import StepContext, StepResult, evaluate_step, get_step


class Stage(StrEnum):
    # The hub comes first, then the machine is checked (B34, round 44): the owner names the shop and the hub
    # before anything is checked, and the check of this machine can follow from where the hub is used.
    ACCESS = "access"
    PREFLIGHT = "preflight"
    COMPONENTS = "components"
    STEPS = "steps"
    APPLY = "apply"
    SUMMARY = "summary"


ORDER = list(Stage)

# The shop's name (B27, round 39): an installation is one team (B25), so this is simply the name the hub, its
# sign-in page and its emails show. Kept in the plan as ``workspace_name``; the hub's first setup names the
# installation's one team with it (V1-HUB-03).
SHOP_NAME_HELP = "Your shop's or business's name. The hub, its sign-in page and its emails show it."

# Where the hub is named (B34, round 44): the domain's DNS on Cloudflare is what lets the installer make every
# record itself; anywhere else each record is added by hand. Shown once, before anything is set up.
DNS_HELP_TITLE = "Recommended: keep your domain on Cloudflare"
DNS_HELP = (
    "With your domain's DNS on Cloudflare, the installer sets up every name itself from one API token: the "
    "hub's and the store's addresses, the email records (SPF, DKIM and DMARC), the certificates and the "
    "Cloudflare Tunnel.",
    "Cloudflare can also be the domain's registrar: buy the domain there, or move it there, at the price the "
    "registry charges, with no markup. A domain bought elsewhere can still use Cloudflare for its DNS.",
    "With any other DNS host, each of those records is set up by hand: the installer lists them, and you add "
    "them at your DNS host and keep them right.",
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ComponentChoice(_Model):
    choice: Literal["have", "need", "skip"]
    # For the database when the user has one: let the installer set it up, or do it by hand.
    method: Literal["adopt", "manual"] | None = None
    # For the store the installer runs: its own public name.
    hostname: str | None = Field(default=None, max_length=253)
    # For a proxy the user already runs: the host port the hub is published on, and the address the
    # proxy reaches it at when that is not this machine's port (for example from another machine).
    hub_port: int | None = Field(default=None, ge=1, le=65535)
    upstream: str | None = Field(default=None, max_length=255, pattern=r"^https?://[^\s/]+$")
    # The same for Authelia, the sign-in the installer runs, when an existing proxy serves it too.
    auth_port: int | None = Field(default=None, ge=1, le=65535)
    auth_upstream: str | None = Field(default=None, max_length=255, pattern=r"^https?://[^\s/]+$")
    # And for OpenPrintHQ Farm, when the installer runs it (decision 121): its router, which the proxy sends
    # the farm's paths of the hub's name (decision 129).
    ophq_port: int | None = Field(default=None, ge=1, le=65535)
    # For the store the installer runs (V2-STORE-02): its own public name goes in ``hostname``; these are the
    # shop's settings WooCommerce starts with. Whether customers reach it from the internet decides its
    # certificate (V2-STORE-06).
    store_title: str | None = Field(default=None, max_length=120)
    store_email: str | None = Field(default=None, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    store_country: str | None = Field(default=None, pattern=r"^[A-Z]{2}(:[A-Z0-9]{1,3})?$")
    store_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    store_weight_unit: Literal["kg", "g", "lbs", "oz"] | None = None
    store_dimension_unit: Literal["m", "cm", "mm", "in", "yd"] | None = None
    store_taxes: bool | None = None
    store_public: bool | None = None
    # Customers reach the store through a Cloudflare Tunnel the owner made, for a router that cannot forward
    # ports (V2-CF-04).
    store_tunnel: bool | None = None
    # For the OrcaSlicer desktop (V2-ORCA-09), and every other desktop app (manager.desktop_apps): one desktop
    # everyone shares, or one for each person. Left out, one for each person on a machine that can run them,
    # one shared otherwise.
    orcaslicer_desktops: Literal["shared", "per-person"] | None = None


class ExpressAnswers(_Model):
    """Everything an express install asks on one page (B47): every component installed, and only what that
    needs from the person. Left blank, a value that is optional leaves its step for the step-by-step
    screens."""

    shop_name: str = Field(min_length=1, max_length=120)
    hub_hostname: str = Field(min_length=1, max_length=253)
    away_from_home: bool = True
    store_hostname: str = Field(min_length=1, max_length=253)
    store_country: str = Field(default="US", pattern=r"^[A-Z]{2}(:[A-Z0-9]{1,3})?$")
    store_currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    store_weight_unit: Literal["kg", "g", "lbs", "oz"] = "lbs"
    store_dimension_unit: Literal["m", "cm", "mm", "in", "yd"] = "in"
    store_taxes: bool = False
    store_public: bool = True
    store_tunnel: bool = True
    orcaslicer_desktops: Literal["shared", "per-person"] | None = None
    # The optional crafts (V2-CRAFT-01); none unless chosen, since they are about what the shop makes.
    crafts: list[Literal["laser", "sublimation", "graphic_art"]] = Field(default_factory=list, max_length=3)
    # What may move between people's computers and the desktops (V2-APPS-09).
    desktop_files: Literal["both", "download", "upload", "off"] = "both"
    username: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=1, max_length=1024)
    cloudflare_token: str = Field(default="", max_length=1024)
    resend_api_key: str = Field(default="", max_length=1024)
    mail_sender: str = Field(default="", max_length=254)
    mail_test_to: str = Field(default="", max_length=254)
    backup_folder: str = Field(default="/srv/artisanhub-backups", max_length=1024)
    backup_passphrase: str = Field(default="", max_length=1024)
    # Off, the express install stops before installing, with every answer given and checked.
    start: bool = True

    def components(self) -> dict[str, "ComponentChoice"]:
        from manager import components as comp

        answers = {name: ComponentChoice(choice="need") for name in comp.COMPONENTS}
        answers["store"] = ComponentChoice(
            choice="need",
            hostname=self.store_hostname,
            store_title=self.shop_name,
            store_email=self.email,
            store_country=self.store_country,
            store_currency=self.store_currency,
            store_weight_unit=self.store_weight_unit,
            store_dimension_unit=self.store_dimension_unit,
            store_taxes=self.store_taxes,
            store_public=self.store_public,
            store_tunnel=self.store_tunnel if self.store_public else False,
        )
        answers["orcaslicer"] = ComponentChoice(choice="need", orcaslicer_desktops=self.orcaslicer_desktops)
        # The other desktop apps are each a choice of their own, made later on the summary.
        for app_id in comp.APP_CATALOG:
            if app_id != "orcaslicer":
                answers[app_id] = ComponentChoice(choice="skip")
        return answers

    def step_values(self) -> dict[str, dict[str, str]]:
        """Each step's values, in the order the screens ask them; a step whose values are blank is left."""
        values = {
            "owner.account": {
                "username": self.username,
                "name": self.name,
                "email": self.email,
                "password": self.password,
                "password_again": self.password,
            },
            "dns.cloudflare": {"token": self.cloudflare_token} if self.cloudflare_token else {},
            "mail.resend": (
                {
                    "api_key": self.resend_api_key,
                    "sender": self.mail_sender,
                    "test_to": self.mail_test_to or self.email,
                }
                if self.resend_api_key
                else {}
            ),
            "backup.setup": (
                {
                    "folder": self.backup_folder,
                    "passphrase": self.backup_passphrase,
                    "passphrase_again": self.backup_passphrase,
                }
                if self.backup_passphrase
                else {}
            ),
        }
        return {k: v for k, v in values.items() if v}


class InterviewState(_Model):
    schema_version: Literal[1] = 1
    install_id: str
    stage: Stage = Stage.ACCESS
    printer_address: str | None = None
    # OpenPrintHQ Farm is the only farm, so it is no longer a question.
    farm: Farm = Farm.OPENPRINTHQ
    workspace_name: str | None = None
    away_from_home: bool | None = None
    hub_hostname: str | None = None
    components: dict[str, ComponentChoice] = Field(default_factory=dict)
    verifications: dict[str, Verification] = Field(default_factory=dict)
    # Non-secret results of passed steps, such as the address of a connected Spoolman.
    outputs: dict[str, dict[str, str]] = Field(default_factory=dict)
    plan: Plan | None = None
    hub_setup_done: bool = False
    # The install has finished once (B50): from then on the installer's own port stays closed to the network,
    # through an update or another apply too, not only on the summary (B45).
    installed: bool = False
    # Steps a restore marked to run again because what they checked changed, such as the hostname. They
    # are verified from the summary and listed as pending until they pass.
    rerun: list[str] = Field(default_factory=list)
    # The last apply stopped with an error. Until the hub has been set up, answers can still be changed.
    apply_failed: bool = False
    # Whether the hub's name resolved when it was given for use away from home (B11); None when not asked.
    hub_name_resolves: bool | None = None
    # Whether the person has seen the outside accounts their choices need, which come before the keys
    # (V2-OWNER-02). Changing the choices shows them again.
    accounts_seen: bool = False
    # The optional crafts chosen with the components (V2-CRAFT-01). 3D printing always is, so it is not
    # listed.
    crafts: list[str] = Field(default_factory=list)
    # What may move between people's computers and the desktops (V2-APPS-09), asked with the desktop apps.
    desktop_files: Literal["both", "download", "upload", "off"] = "both"

    @field_validator("stage", mode="before")
    @classmethod
    def _farm_stage_is_gone(cls, value: object) -> object:
        # An interview saved at the farm question, which no longer exists, goes on from the next one.
        return Stage.ACCESS.value if value == "farm" else value

    @model_validator(mode="after")
    def _hub_before_the_check(self) -> "InterviewState":
        # Saved before B34, when the check came first: at the check with no hub named yet, back to the hub.
        if self.stage is Stage.PREFLIGHT and self.hub_hostname is None:
            self.stage = Stage.ACCESS
        return self

    @field_validator("farm", mode="before")
    @classmethod
    def _only_openprinthq_farm(cls, value: object) -> object:
        # An interview saved with another farm installs OpenPrintHQ Farm: the hub runs no other. A hub already
        # set up with another farm is refused at apply (FARM_LOCKED).
        del value
        return Farm.OPENPRINTHQ.value


def no_dns_warning(name: str | None) -> str:
    return (
        f"{name} has no DNS record yet. Before the install reaches its last step, add an A record for it "
        "pointing at your home's public address, and forward port 80 on your router to this machine: "
        "Let's Encrypt checks both from outside before it issues the certificate."
    )


def new_state() -> InterviewState:
    return InterviewState(install_id=f"hub-{uuid.uuid4().hex[:8]}")


def load_state(raw: dict | None) -> InterviewState:
    if raw is None:
        return new_state()
    try:
        return InterviewState.model_validate(raw)
    except ValidationError as exc:
        raise InstallerError("STATE_UNREADABLE", summarise_validation(exc)) from exc


def _require(state: InterviewState, *allowed: Stage) -> None:
    if state.stage not in allowed:
        raise InstallerError("INTERVIEW_WRONG_STAGE", f"at {state.stage.value}, not {allowed[0].value}")


def _not_applied(state: InterviewState) -> None:
    if state.stage is Stage.APPLY and state.apply_failed and not state.hub_setup_done:
        return
    if ORDER.index(state.stage) >= ORDER.index(Stage.APPLY):
        raise InstallerError("INTERVIEW_WRONG_STAGE", "the installation has started; answers are fixed")


def answers_open(state: InterviewState) -> bool:
    """Whether the earlier screens can still be changed: until the hub is set up, also after an installation
    that failed."""
    try:
        _not_applied(state)
    except InstallerError:
        return False
    return True


def name_open(state: InterviewState) -> bool:
    """Whether the hub's name can be changed in place (V2-NAME-01): once installed, and also after an apply
    that failed once the hub was set up, so a wrong name never locks the owner out."""
    if state.plan is None:
        return False
    if state.stage is Stage.SUMMARY:
        return True
    return state.stage is Stage.APPLY and state.apply_failed and (state.installed or state.hub_setup_done)


def _at_least(state: InterviewState, stage: Stage) -> None:
    if ORDER.index(state.stage) < ORDER.index(stage):
        raise InstallerError("INTERVIEW_WRONG_STAGE", f"answer {state.stage.value} first")


def _advance(state: InterviewState, done: Stage) -> None:
    """Move past ``done`` unless the user had already gone further and came back to change an answer."""
    nxt = ORDER[ORDER.index(done) + 1]
    if ORDER.index(state.stage) <= ORDER.index(done):
        state.stage = nxt


# Preflight


def record_preflight(state: InterviewState, results: dict[str, Verification], printer: str | None) -> None:
    _not_applied(state)
    state.verifications = {
        k: v for k, v in state.verifications.items() if not k.startswith("preflight.")
    } | results
    state.printer_address = printer or None


def preflight_results(state: InterviewState) -> dict[str, Verification]:
    return {k: v for k, v in state.verifications.items() if k.startswith("preflight.")}


def continue_from_preflight(state: InterviewState) -> None:
    _not_applied(state)
    _at_least(state, Stage.PREFLIGHT)
    results = preflight_results(state)
    if not results:
        raise InstallerError("PRE_NOT_RUN")
    failed = blocking(results)
    if failed:
        raise InstallerError("PRE_BLOCKED", ", ".join(failed))
    _advance(state, Stage.PREFLIGHT)


# Access, components


# Names that only ever work at home. A hub used away from home needs a name the internet can resolve and a
# public authority can certify (V1-PROXY-01).
LOCAL_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".localhost")


def check_hostname(value: str, away_from_home: bool) -> str:
    """The hub's name as it is kept, or why it can't be one."""
    host = value.strip().lower().rstrip(".")
    if not valid_hostname(host) or "." not in host:
        raise InstallerError("INTERVIEW_ANSWER_INVALID", f"{value!r} is not a full host name")
    if away_from_home and host.endswith(LOCAL_SUFFIXES):
        raise InstallerError("HOSTNAME_NOT_PUBLIC", host)
    return host


def answer_access(state: InterviewState, away_from_home: bool, hub_hostname: str, shop_name: str) -> None:
    _not_applied(state)
    name = shop_name.strip()
    if not 1 <= len(name) <= 120:
        raise InstallerError("INTERVIEW_ANSWER_INVALID", "the shop's name is 1 to 120 characters")
    host = check_hostname(hub_hostname, away_from_home)
    state.away_from_home, state.hub_hostname, state.workspace_name = away_from_home, host, name
    _advance(state, Stage.ACCESS)


def check_crafts(crafts: list[str] | None) -> list[str]:
    """The optional crafts, each known, once and in order (V2-CRAFT-01)."""
    unknown = sorted(set(crafts or ()) - set(comp.CRAFTS))
    if unknown:
        raise InstallerError("INTERVIEW_ANSWER_INVALID", f"not a craft: {', '.join(unknown)}")
    return [name for name in comp.CRAFTS if name in (crafts or ())]


def answer_components(
    state: InterviewState,
    answers: dict[str, ComponentChoice],
    crafts: list[str] | None = None,
    desktop_files: str | None = None,
) -> None:
    """``crafts`` None keeps the crafts already chosen (a client from before V2-CRAFT-01 sends none), and
    ``desktop_files`` None the choice for the desktops' files (V2-APPS-09)."""
    if desktop_files is not None and desktop_files not in comp.DESKTOP_FILES:
        raise InstallerError("INTERVIEW_ANSWER_INVALID", f"not a choice for files: {desktop_files}")
    _not_applied(state)
    _at_least(state, Stage.COMPONENTS)
    craft_picks = check_crafts(crafts) if crafts is not None else state.crafts
    wanted = comp.components_for()
    # Signing in is no longer a question (round 29); an answer of "install it" from older screens is let be.
    answers = {k: v for k, v in answers.items() if k != "auth" or v.choice != "need"}
    if "openprinthq" in wanted and "openprinthq" not in answers:
        # Left unanswered, OpenPrintHQ is one the user runs, as before the installer could install it.
        answers = {**answers, "openprinthq": ComponentChoice(choice="have")}
    if "store" in wanted and "store" not in answers:
        # Left unanswered, there is no store, as before the installer had one (v1).
        answers = {**answers, "store": ComponentChoice(choice="skip")}
    if "orcaslicer" in wanted and "orcaslicer" not in answers:
        # Left unanswered, there is no OrcaSlicer desktop: it is optional (round 30).
        answers = {**answers, "orcaslicer": ComponentChoice(choice="skip")}
    for app_id in comp.APP_CATALOG:
        if app_id in wanted and app_id not in answers:
            # Likewise every other desktop app (manager.desktop_apps).
            answers = {**answers, app_id: ComponentChoice(choice="skip")}
    if "mail" in wanted and "mail" not in answers:
        # Left unanswered, nothing sends email yet, as in v1.
        answers = {**answers, "mail": ComponentChoice(choice="skip")}
    missing = sorted(set(wanted) - set(answers))
    if missing:
        raise InstallerError("INTERVIEW_ANSWER_INVALID", f"no answer for {', '.join(missing)}")
    extra = sorted(set(answers) - set(wanted))
    if extra:
        raise InstallerError("INTERVIEW_ANSWER_INVALID", f"not a question here: {', '.join(extra)}")
    for name, answer in answers.items():
        comp.check_choice(name, answer.choice)
        if name == "database" and answer.choice == "have" and answer.method is None:
            raise InstallerError("INTERVIEW_ANSWER_INVALID", "database: choose adopt or manual")
    database = answers.get("database")
    if database and database.choice == "have" and database.method not in ("adopt", "manual"):
        raise InstallerError("INTERVIEW_ANSWER_INVALID", "database: choose adopt or manual")
    ophq = answers.get("openprinthq")
    if ophq and ophq.choice == "need":
        # Its router signs people in through the Authelia the installer runs (decision 127, round 29), and
        # it is served at /apps/farm of the hub's name (decision 129), so there is no name of its own to ask
        # for.
        if ophq.hostname:
            raise InstallerError("INTERVIEW_ANSWER_INVALID", "openprinthq: the farm uses the hub's name")
        # Every image of the farm is built for ARM too since round 30, its slicer included.
    proxy = answers.get("proxy")
    _check_store(state, answers.get("store"), proxy)
    orca = answers.get("orcaslicer")
    if orca and orca.choice == "need" and (not proxy or proxy.choice != "need"):
        # It has no sign-in of its own: the proxy the installer runs asks Authelia before it (round 30).
        raise InstallerError("ORCASLICER_NEEDS_MANAGED_PROXY")
    if "laser" in craft_picks and (not proxy or proxy.choice != "need"):
        # OpenPrintHQ Laser has no sign-in of its own either (V2-CRAFT-03).
        raise InstallerError("LASER_NEEDS_MANAGED_PROXY")
    if orca and orca.choice == "need":
        # A desktop per person needs the memory and the Docker for it (V2-ORCA-09).
        from manager import desktops

        refused = desktops.refused_by_preflight(preflight_results(state))
        if orca.orcaslicer_desktops == "per-person" and refused:
            raise InstallerError(refused)
        if orca.orcaslicer_desktops is None:
            chosen = "shared" if refused else "per-person"
            answers = {**answers, "orcaslicer": orca.model_copy(update={"orcaslicer_desktops": chosen})}
    elif orca and orca.orcaslicer_desktops is not None:
        answers = {**answers, "orcaslicer": orca.model_copy(update={"orcaslicer_desktops": None})}
    for app_id in comp.APP_CATALOG:
        # Every other desktop app, as OrcaSlicer just above.
        other = answers.get(app_id)
        if app_id == "orcaslicer" or other is None:
            continue
        if other.choice == "need" and (not proxy or proxy.choice != "need"):
            raise InstallerError("DESKTOP_APP_NEEDS_MANAGED_PROXY", app_id)
        if other.choice == "need":
            from manager import desktops

            refused = desktops.refused_by_preflight(preflight_results(state))
            if other.orcaslicer_desktops == "per-person" and refused:
                raise InstallerError(refused)
            if other.orcaslicer_desktops is None:
                chosen = "shared" if refused else "per-person"
                answers = {**answers, app_id: other.model_copy(update={"orcaslicer_desktops": chosen})}
        elif other.orcaslicer_desktops is not None:
            answers = {**answers, app_id: other.model_copy(update={"orcaslicer_desktops": None})}
    if proxy and proxy.choice == "need":
        busy = [
            k.removeprefix("preflight.port_")
            for k, v in preflight_results(state).items()
            if k.startswith("preflight.port_") and v.warning_code == "PRE_PORT_IN_USE"
        ]
        if busy:
            raise InstallerError("PROXY_PORTS_BUSY", ", ".join(sorted(busy)))
    # Step results for a component whose answer changed no longer apply.
    for step_id in required_steps(state):
        if step_id not in steps_for(answers, state.away_from_home):
            state.verifications.pop(step_id, None)
            state.outputs.pop(step_id, None)
    state.components = dict(sorted(answers.items()))
    state.crafts = craft_picks
    if desktop_files is not None:
        state.desktop_files = desktop_files  # type: ignore[assignment]
    _advance(state, Stage.COMPONENTS)


# Steps asked before the install that can also be done, or changed, from the summary: where backups go
# (V2-OWNER-03), which a person may leave for later.
ANY_TIME = ("backup.setup",)
# Steps after the install that need nothing from the person: run as soon as it finishes (V2-OWNER-03).
AUTOMATIC_CHECKS = ("store.owner",)


def steps_for(answers: dict[str, ComponentChoice], away_from_home: bool | None = None) -> list[str]:
    # The person's own login comes first: everything the installer sets up uses it (V2-OWNER-01).
    steps = ["owner.account"]
    database = answers.get("database")
    if database and database.choice == "have":
        steps.append(f"database.{database.method}")
    spoolman = answers.get("spoolman")
    if spoolman and spoolman.choice == "have":
        steps.append("spoolman.connect")
    proxy = answers.get("proxy")
    if proxy and proxy.choice == "have":
        steps.append("proxy.adopt")
    # Everyone signs in through the Authelia the installer runs (round 29): the owner chooses a password.
    steps.append("auth.signin")
    ophq = answers.get("openprinthq")
    if ophq and ophq.choice == "need":
        # Printers on another network join through OpenPrintHQ Link, optional (B33). Printers are added from
        # the installer's Printers page, during the install and after it, not verified as a step (B41).
        steps.append("link.site")
    store = answers.get("store")
    public_store = bool(store and store.choice == "need" and store.store_public is not False)
    if away_from_home or public_store:
        # Optional: deferred, the records are shown to copy (V2-CF-01, V2-CF-02). Required for a store
        # reached through a tunnel, which the installer makes with this token (V2-CF-07).
        steps.append("dns.cloudflare")
    mail_choice = answers.get("mail")
    if mail_choice and mail_choice.choice == "need":
        # After Cloudflare, whose token makes the sending domain's records (V2-MAIL-02).
        steps.append("mail.resend")
    elif mail_choice and mail_choice.choice == "have":
        steps.append("mail.smtp")
    if store and store.choice == "have":
        # An existing WooCommerce: its REST keys, made by its owner, verified before apply (V2-STORE-08).
        steps.append("store.connect")
    if store and store.choice == "need":
        # The owner chooses the store administrator's password from a one-time link (V2-STORE-07).
        steps.append("store.owner")
    # Checking from outside only matters for a hub used away from home; LAN only skips it (V1-PROXY-07).
    if away_from_home:
        steps.append("reach.outside")
    # A store customers reach from the internet, directly or through a tunnel, is checked from outside too
    # (V2-STORE-12).
    if public_store:
        steps.append("reach.store")
    # Where backups go is asked once the installation runs (decision 88, V1-BACK-03).
    steps.append("backup.setup")
    return steps


def required_steps(state: InterviewState) -> list[str]:
    return steps_for(state.components, state.away_from_home)


# Steps


# The hub's companions, offered on the summary once the hub runs (V2-ADD-01). Optional, and not part of the
# install's own steps.
COMPANION_STEPS = ("addon.orca", "addon.browser", "addon.phone")


def verify_step(state: InterviewState, step_id: str, values: dict[str, str], ctx: StepContext) -> StepResult:
    if step_id not in required_steps(state) and step_id not in COMPANION_STEPS:
        raise InstallerError("STEP_UNKNOWN", f"{step_id} is not part of this installation")
    if get_step(step_id).after_apply or step_id in state.rerun:
        # Checked against the running hub, so only once the installation has finished.
        _require(state, Stage.SUMMARY)
    elif step_id in ANY_TIME and state.stage is Stage.SUMMARY:
        pass  # asked before the install, and can still be done or changed from the summary
    else:
        _not_applied(state)
        _at_least(state, Stage.STEPS)
    result = evaluate_step(step_id, values, ctx)
    status = StepStatus.PASSED if result.ok else StepStatus.FAILED
    state.verifications[step_id] = Verification(
        status=status,
        at=ctx.clock(),
        error_code=result.error_code,
        warning_code=result.warning_code,
        detail=result.detail,
    )
    if result.ok and step_id in state.rerun:
        state.rerun.remove(step_id)
    if result.outputs:
        # Kept on a failure too: a step waiting on something (a check token) carries it to the next try.
        state.outputs[step_id] = dict(result.outputs)
    elif not result.ok:
        state.outputs.pop(step_id, None)
    return result


def defer_step(state: InterviewState, step_id: str, clock: Callable[[], datetime]) -> None:
    _not_applied(state)
    if not get_step(step_id).deferrable:
        raise InstallerError("STEP_NOT_DEFERRABLE", step_id)
    state.verifications[step_id] = Verification(status=StepStatus.DEFERRED, at=clock())


def pending_steps(state: InterviewState) -> tuple[list[str], list[str]]:
    """Steps still to do: (blocking, deferrable). A deferrable step that is deferred or failed is listed as
    pending on the summary and can be resumed from there."""
    block, later = [], []
    for step_id in required_steps(state):
        record = state.verifications.get(step_id)
        status = record.status if record else StepStatus.PENDING
        if status is StepStatus.PASSED:
            continue
        definition = get_step(step_id)
        if step_id in tunnel_steps(state):
            # The tunnel cannot be made without it: never optional, never left for later (V2-CF-07).
            block.append(step_id)
            continue
        if definition.optional:
            continue
        if (
            definition.after_apply
            or step_id in state.rerun
            or (definition.deferrable and status in (StepStatus.DEFERRED, StepStatus.FAILED))
        ):
            later.append(step_id)
        else:
            block.append(step_id)
    return block, later


# Plan and apply


def _passed(state: InterviewState, step_id: str) -> bool:
    found = state.verifications.get(step_id)
    return found is not None and found.status is StepStatus.PASSED


def _output(state: InterviewState, step_id: str, key: str) -> str:
    try:
        return state.outputs[step_id][key]
    except KeyError:
        raise InstallerError("INTERVIEW_INCOMPLETE", f"{step_id} has not passed") from None


def hostnames(state: InterviewState) -> dict[str, str]:
    """The names this installation serves: the hub's, with the other apps as paths of it (decision 133), and
    the store's own, since it is the business's public site (round 28)."""
    if not state.hub_hostname:
        return {}
    names = {"hub": state.hub_hostname}
    store = state.components.get("store")
    if store and store.choice == "need" and store.hostname:
        names["store"] = store.hostname
    return names


def tunnel_names(state: InterviewState) -> list[str]:
    """The names this installation serves through a Cloudflare Tunnel the installer makes: the store's, when
    customers reach it that way (V2-CF-07)."""
    store = state.components.get("store")
    if store and store.choice == "need" and store.hostname and store.store_public is not False:
        if store.store_tunnel:
            return [store.hostname]
    return []


def tunnel_steps(state: InterviewState) -> set[str]:
    """Steps that are required only because of a tunnel, though optional otherwise."""
    return {"dns.cloudflare"} if tunnel_names(state) else set()


def public_names(state: InterviewState) -> list[str]:
    """The names this installation serves on the internet through the proxy: the hub's when it is used away
    from home, and the store's when customers reach it directly. A tunnelled store's name is Cloudflare's."""
    names = []
    if state.away_from_home and state.hub_hostname:
        names.append(state.hub_hostname)
    store = state.components.get("store")
    if store and store.choice == "need" and store.hostname and store.store_public is not False:
        if not store.store_tunnel:
            names.append(store.hostname)
    return names


def _check_store(state: InterviewState, store: ComponentChoice | None, proxy: ComponentChoice | None) -> None:
    """The store the installer runs needs its own name, its settings, and the proxy the installer runs."""
    if store is None or store.choice != "need":
        return
    if not proxy or proxy.choice != "need":
        raise InstallerError("STORE_NEEDS_MANAGED_PROXY")
    host = (store.hostname or "").strip().lower().rstrip(".")
    if not valid_hostname(host) or "." not in host:
        raise InstallerError("INTERVIEW_ANSWER_INVALID", f"store: {store.hostname!r} is not a full host name")
    if host == state.hub_hostname:
        raise InstallerError("INTERVIEW_ANSWER_INVALID", "store: the store needs a name of its own")
    if store.store_public is not False and host.endswith(LOCAL_SUFFIXES):
        raise InstallerError("HOSTNAME_NOT_PUBLIC", host)
    if store.store_tunnel and store.store_public is False:
        raise InstallerError(
            "INTERVIEW_ANSWER_INVALID", "store: a tunnel is for a store reached from the internet"
        )
    missing = [
        name
        for name in ("store_title", "store_email", "store_country", "store_currency")
        if not getattr(store, name)
    ]
    if missing:
        raise InstallerError("INTERVIEW_ANSWER_INVALID", f"store: {', '.join(missing)} needed")


def _mail_component(state: InterviewState, answer: ComponentChoice) -> Component:
    """Both ways send by SMTP with STARTTLS: Resend's relay, or the owner's server (V2-MAIL-04)."""
    from manager import mail

    if answer.choice == "need":
        return Component(
            mode=Mode.CONNECT,
            url=f"smtp://{mail.RESEND_SMTP_HOST}:{mail.RESEND_SMTP_PORT}",
            options={
                "provider": "resend",
                "host": mail.RESEND_SMTP_HOST,
                "port": str(mail.RESEND_SMTP_PORT),
                "user": mail.RESEND_SMTP_USER,
                "from": _output(state, "mail.resend", "sender"),
            },
            secret_refs={"password": comp.MAIL_RESEND_KEY},
        )
    if answer.choice == "have":
        host, port = _output(state, "mail.smtp", "host"), _output(state, "mail.smtp", "port")
        user = state.outputs.get("mail.smtp", {}).get("user", "")
        return Component(
            mode=Mode.CONNECT,
            url=f"smtp://{host}:{port}",
            options={
                "provider": "smtp",
                "host": host,
                "port": port,
                "user": user,
                "from": _output(state, "mail.smtp", "sender"),
            },
            secret_refs={"password": comp.MAIL_SMTP_PASSWORD} if user else {},
        )
    return Component(mode=Mode.SKIP)


def build_plan(state: InterviewState, proxy_settings: dict[str, str] | None = None) -> Plan:
    """``proxy_settings`` are the manager's own settings for a proxy it runs, such as another ACME server."""
    if state.hub_hostname is None or state.away_from_home is None:
        raise InstallerError("INTERVIEW_INCOMPLETE", "the access answers are needed")
    # The hub, and signing in (Authelia, with LLDAP behind it), are part of every installation (round 29), and
    # so is the model library (round 34).
    # The person's own login (V2-OWNER-01): its username, name and email, never its password.
    owner = (
        {
            "owner": _output(state, "owner.account", "username"),
            "owner_name": _output(state, "owner.account", "name"),
            "owner_email": _output(state, "owner.account", "email"),
        }
        if _passed(state, "owner.account")
        else {}
    )
    components: dict[str, Component] = {
        "hub": Component(mode=Mode.MANAGED),
        "auth": Component(mode=Mode.MANAGED, options=owner),
        "directory": Component(mode=Mode.MANAGED),
        "models": Component(mode=Mode.MANAGED),
    }
    if "laser" in state.crafts:
        # Laser Crafting's tools (V2-CRAFT-03): installed only when the craft is chosen.
        components["laser"] = Component(mode=Mode.MANAGED)
    names = hostnames(state)
    for name, answer in state.components.items():
        if name == "openprinthq":
            # Installed: a component of this installation. Already run by the user: the hub's connection
            # to it is made in the hub, as before, so it is not part of the plan.
            if answer.choice == "need":
                options = {"owner_email": owner.get("owner_email") or f"admin@{state.hub_hostname}"}
                # What preflight recognised at the printer's address, for the step that adds printers.
                found = state.verifications.get("preflight.printer")
                if found is not None and found.status is StepStatus.PASSED and found.detail:
                    options["printer"] = found.detail
                components[name] = Component(mode=Mode.MANAGED, options=options)
                # OpenPrintHQ Link comes with the farm, so printers on another network can join it (B33).
                components["link"] = Component(mode=Mode.MANAGED)
            continue
        if name == "store":
            if answer.choice == "need":
                components[name] = Component(
                    mode=Mode.MANAGED,
                    options={
                        "title": answer.store_title or "",
                        "email": answer.store_email or "",
                        "country": answer.store_country or "US",
                        "currency": answer.store_currency or "USD",
                        "weight_unit": answer.store_weight_unit or "kg",
                        "dimension_unit": answer.store_dimension_unit or "cm",
                        "taxes": "true" if answer.store_taxes else "false",
                        "public": "false" if answer.store_public is False else "true",
                        "tunnel": "true" if answer.store_tunnel else "false",
                    },
                )
                if answer.store_tunnel and _passed(state, "dns.cloudflare"):
                    # The installer makes the tunnel in the account of the store's domain (V2-CF-07).
                    components["tunnel"] = Component(
                        mode=Mode.MANAGED,
                        options={
                            "account": _output(state, "dns.cloudflare", "tunnel_account"),
                            "name": f"artisanhub-{state.install_id}",
                        },
                        secret_refs={"token": comp.TUNNEL_TOKEN},
                    )
            elif answer.choice == "have":
                components[name] = Component(
                    mode=Mode.CONNECT,
                    url=_output(state, "store.connect", "url"),
                    secret_refs={"key": comp.STORE_CONNECT_KEY, "secret": comp.STORE_CONNECT_SECRET},
                )
            else:
                components[name] = Component(mode=Mode.SKIP)
            continue
        if name == "mail":
            components[name] = _mail_component(state, answer)
            continue
        if name == "auth":
            continue  # an answer from before round 29: signing in is always the installer's own now
        if answer.choice == "need" and name == "proxy":
            options = {"tls": "acme" if state.away_from_home else "lan"}
            if state.away_from_home:
                options.update({k: v for k, v in (proxy_settings or {}).items() if v})
            components[name] = Component(mode=Mode.MANAGED, options=options)
        elif answer.choice == "need" and name in comp.APP_CATALOG:
            # Only a desktop per person is written down: a plan without it shares one, as before (V2-ORCA-09).
            options = {}
            if answer.orcaslicer_desktops == comp.DESKTOPS_PER_PERSON:
                options[comp.ORCASLICER_DESKTOPS_OPTION] = comp.DESKTOPS_PER_PERSON
            components[name] = Component(mode=Mode.MANAGED, options=options)
        elif answer.choice == "need":
            components[name] = Component(mode=Mode.MANAGED)
        elif answer.choice == "skip":
            components[name] = Component(mode=Mode.SKIP)
        elif name == "database":
            components[name] = Component(
                mode=Mode.CONNECT,
                url=_output(state, f"database.{answer.method}", "url"),
                secret_refs={"password": comp.DATABASE_PASSWORD},
            )
        elif name == "proxy":
            options = {"hub_port": str(answer.hub_port or comp.DEFAULT_HUB_HOST_PORT)}
            if answer.upstream:
                options["upstream"] = answer.upstream
            options["auth_port"] = str(answer.auth_port or comp.DEFAULT_AUTH_HOST_PORT)
            if answer.auth_upstream:
                options["auth_upstream"] = answer.auth_upstream
            ophq = state.components.get("openprinthq")
            if ophq and ophq.choice == "need":
                options["ophq_port"] = str(answer.ophq_port or comp.DEFAULT_OPHQ_HOST_PORT)
            components[name] = Component(
                mode=Mode.CONNECT, url=f"https://{state.hub_hostname}", options=options
            )
        else:
            components[name] = Component(mode=Mode.CONNECT, url=_output(state, f"{name}.connect", "url"))
    database = components.get("database")
    if database is not None and database.mode is not Mode.MANAGED:
        # The user runs the hub's database; the stack's other databases still need a Postgres (round 29).
        components["stackdb"] = Component(mode=Mode.MANAGED)
    if _passed(state, "dns.cloudflare"):
        # The installer makes the records and proves names by DNS records (V2-CF-02, V2-CF-03).
        components["dns"] = Component(
            mode=Mode.CONNECT,
            url="https://api.cloudflare.com",
            options={"provider": "cloudflare", "zones": _output(state, "dns.cloudflare", "zones")},
            secret_refs={"token": comp.CLOUDFLARE_TOKEN},
        )
    try:
        return Plan(
            install_id=state.install_id,
            farm=state.farm,
            workspace_name=state.workspace_name,
            hostnames=names,
            components=components,
            features=comp.with_desktop_files(
                {
                    "away_from_home": state.away_from_home,
                    **{f"craft_{name}": True for name in check_crafts(state.crafts)},
                },
                state.desktop_files,
            ),
            verifications=dict(sorted(state.verifications.items())),
        )
    except ValidationError as exc:
        raise InstallerError("PLAN_INVALID", summarise_validation(exc)) from exc


def start_apply(state: InterviewState, proxy_settings: dict[str, str] | None = None) -> Plan:
    _require(state, Stage.STEPS, Stage.APPLY)
    if state.hub_setup_done and state.plan is not None:
        # After the hub's one-time setup, a retry applies the same plan rather than new answers.
        state.stage = Stage.APPLY
        state.apply_failed = False
        return state.plan
    if blocking(preflight_results(state)):
        raise InstallerError("PRE_BLOCKED", ", ".join(blocking(preflight_results(state))))
    block, _ = pending_steps(state)
    if block:
        raise InstallerError("STEP_REQUIRED_NOT_PASSED", ", ".join(block))
    # Built afresh each time, so a retry after a failed apply carries any changed answers.
    state.plan = build_plan(state, proxy_settings)
    state.stage = Stage.APPLY
    state.apply_failed = False
    return state.plan


def apply_finished(state: InterviewState, journal: dict) -> None:
    phases = {p["id"]: p["status"] for p in journal.get("phases", [])}
    if phases.get("hub_setup") == "done":
        state.hub_setup_done = True
    state.apply_failed = journal.get("state") == "failed"
    if journal.get("state") == "done":
        state.stage = Stage.SUMMARY
        state.installed = True


def go_back(state: InterviewState, stage: Stage) -> None:
    _not_applied(state)
    if ORDER.index(stage) > ORDER.index(state.stage):
        raise InstallerError("INTERVIEW_WRONG_STAGE", f"cannot skip ahead to {stage.value}")
    state.stage = stage
    if ORDER.index(stage) < ORDER.index(Stage.STEPS):
        state.accounts_seen = False


# The outside accounts the choices need (V2-OWNER-02), shown before any key is asked.

CLOUDFLARE_SIGNUP = "https://dash.cloudflare.com/sign-up"
RESEND_SIGNUP = "https://resend.com/signup"


def accounts_needed(state: InterviewState) -> list[dict[str, Any]]:
    """What to create outside before the keys: each with why, where, what to do there, and whether the
    installation needs it or it is only recommended."""
    found: list[dict[str, Any]] = []
    steps = required_steps(state)
    store = state.components.get("store")
    tunnel = bool(tunnel_names(state))
    if "dns.cloudflare" in steps:
        todo = [
            "Create a free Cloudflare account.",
            "Add your domain to it, change the domain's nameservers at your registrar to the two Cloudflare "
            "shows, "
            "and wait until Cloudflare says the domain is active.",
            'Create an API token (My Profile, API Tokens) from the "Edit zone DNS" template, for your '
            "domain's "
            "zone" + (", and add the permission Account, Cloudflare Tunnel, Edit." if tunnel else "."),
            "Keep the token at hand: the installer asks for it next.",
        ]
        found.append(
            {
                "id": "cloudflare",
                "name": "Cloudflare",
                "required": tunnel,
                "why": (
                    "Customers reach your store through a Cloudflare Tunnel the installer makes, so no port "
                    "has "
                    "to be open on your router; the installer also makes your DNS records."
                    if tunnel
                    else "The installer makes your DNS records and gets certificates without an open port."
                ),
                "link": CLOUDFLARE_SIGNUP,
                "todo": todo,
            }
        )
    mail = state.components.get("mail")
    if mail and mail.choice == "need":
        found.append(
            {
                "id": "resend",
                "name": "Resend",
                "required": True,
                "why": "The hub's alerts and invitations, and the store's order emails, are sent through it.",
                "link": RESEND_SIGNUP,
                "todo": [
                    "Create a Resend account.",
                    "Create an API key with Full access: the installer adds your sending domain with it.",
                ],
            }
        )
    elif mail and mail.choice == "have":
        found.append(
            {
                "id": "smtp",
                "name": "Your mail server",
                "required": True,
                "why": "The hub and the store send their email through it.",
                "link": "",
                "todo": [
                    "Have its address, a user name and password (or an app password for Gmail or Microsoft "
                    "365), and the address to send from.",
                ],
            }
        )
    found.append(
        {
            "id": "backups",
            "name": "Somewhere off this machine for backups",
            "required": False,
            "why": (
                "Nightly backups can go to a folder here, but a copy elsewhere survives losing this machine."
            ),
            "link": "",
            "todo": [
                "An S3-compatible bucket (Backblaze B2, Amazon S3, Wasabi and others) with an access key "
                "that may "
                "read, write and delete in it, or an SFTP server with a login.",
                "Or a folder on another disk or a network share mounted on this machine: nothing to create.",
            ],
        }
    )
    if store and store.choice == "need":
        found.append(
            {
                "id": "payments",
                "name": "Payments for your store",
                "required": False,
                "why": "Not needed to install: WooCommerce takes payments once you connect a provider.",
                "link": "https://woocommerce.com/document/premium-payment-gateway-extensions/",
                "todo": ["After the install, in the store's admin, set up WooPayments, Stripe or PayPal."],
            }
        )
    return found


def see_accounts(state: InterviewState) -> None:
    _not_applied(state)
    _at_least(state, Stage.STEPS)
    state.accounts_seen = True


def now() -> datetime:
    return datetime.now(UTC)

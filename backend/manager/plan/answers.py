"""Interview answers to plan.

The interview is a state machine over one document. Whatever screens ask the questions later, they
produce these answers, and this is the single place answers become a plan, which is what the golden
files test.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from manager.errors import InstallerError
from manager.plan import summarise_validation
from manager.plan.models import Component, Farm, Mode, Plan

# Decision 4: "I already have it", "I do not have it", "skip it".
CHOICE_TO_MODE = {"have": Mode.CONNECT, "need": Mode.MANAGED, "skip": Mode.SKIP}


class ComponentAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    choice: Literal["have", "need", "skip"]
    url: str | None = None


class InterviewAnswers(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    install_id: str
    farm: Farm = Farm.OPENPRINTHQ
    hub_hostname: str
    store_hostname: str | None = None
    components: dict[str, ComponentAnswer] = Field(default_factory=dict)
    features: dict[str, bool] = Field(default_factory=dict)


def plan_from_answers(answers: InterviewAnswers) -> Plan:
    hostnames = {"hub": answers.hub_hostname.strip().lower()}
    if answers.store_hostname:
        hostnames["store"] = answers.store_hostname.strip().lower()
    try:
        components = {
            name: Component(
                mode=CHOICE_TO_MODE[answer.choice],
                url=answer.url if answer.choice == "have" else None,
            )
            for name, answer in sorted(answers.components.items())
        }
        return Plan(
            install_id=answers.install_id,
            farm=answers.farm,
            hostnames=hostnames,
            components=components,
            features=dict(sorted(answers.features.items())),
        )
    except ValidationError as exc:
        raise InstallerError("PLAN_INVALID", summarise_validation(exc)) from exc

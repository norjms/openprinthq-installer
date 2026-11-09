"""Plan endpoints. Request and response bodies are typed models, so FastAPI validates them from the
annotations at runtime, which is what V0-BUILD-03 checks survives compilation."""

from fastapi import APIRouter
from pydantic import BaseModel

from manager.plan import Plan
from manager.plan.answers import InterviewAnswers, plan_from_answers

router = APIRouter(prefix="/api/v0/plans", tags=["plans"])


class PlanCheck(BaseModel):
    valid: bool
    install_id: str
    farm: str
    managed: list[str]


@router.post("/validate", response_model=PlanCheck)
def validate_plan(plan: Plan) -> PlanCheck:
    return PlanCheck(valid=True, install_id=plan.install_id, farm=plan.farm.value, managed=plan.managed())


@router.post("/from-answers", response_model=Plan)
def from_answers(answers: InterviewAnswers) -> Plan:
    return plan_from_answers(answers)

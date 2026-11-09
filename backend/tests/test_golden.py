"""Golden files (decision 47): answers to plan, and plan to stack.

To change behaviour on purpose, run with AHI_UPDATE_GOLDEN=1, review the diff, and commit it.
"""

import json
from dataclasses import asdict

import pytest

from manager.apply import apply_plan, desired_stack
from manager.driver.fake import FakeDriver
from manager.plan import dump_plan
from manager.plan.answers import InterviewAnswers, plan_from_answers
from tests.support.demo import DEMO_CATALOGUE, fake_world
from tests.support.samples import GOLDEN, check_golden

ANSWERS = sorted((GOLDEN / "answers").glob("*.json"))


def _plan(path):
    return plan_from_answers(InterviewAnswers.model_validate_json(path.read_text(encoding="utf-8")))


def test_there_are_answer_fixtures():
    assert len(ANSWERS) >= 2


@pytest.mark.req("V0-PLAN-06")
@pytest.mark.parametrize("path", ANSWERS, ids=lambda p: p.stem)
def test_answers_produce_the_expected_plan(path):
    check_golden(f"plans/{path.stem}.plan.json", dump_plan(_plan(path)))


@pytest.mark.req("V0-PLAN-07")
@pytest.mark.parametrize("path", ANSWERS, ids=lambda p: p.stem)
def test_a_plan_produces_the_expected_stack_and_driver_operations(path):
    plan = _plan(path)
    stack = json.dumps(asdict(desired_stack(plan, DEMO_CATALOGUE)), indent=2, sort_keys=True) + "\n"
    check_golden(f"stacks/{path.stem}.stack.json", stack)
    driver = FakeDriver(behaviour=fake_world)
    apply_plan(plan, driver, DEMO_CATALOGUE)
    check_golden(f"stacks/{path.stem}.ops.txt", "".join(f"{op} {name}\n" for op, name in driver.calls))

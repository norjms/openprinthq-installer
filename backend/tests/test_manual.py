import pytest

from manager.steps.base import registry
from manager.steps.manual import render_manual
from tests.support.samples import check_golden


@pytest.mark.req("V0-STEP-05")
def test_the_manual_guide_is_generated_from_the_step_definitions():
    steps = [registry()[k] for k in sorted(registry())]
    manual = render_manual(steps)
    check_golden("manual/steps.md", manual)
    for step in steps:
        assert f"## {step.title}" in manual
        assert step.verify_description in manual
        if step.act.link:
            assert f"]({step.act.link})" in manual
    assert "\u2014" not in manual

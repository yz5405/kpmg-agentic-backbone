import pytest

from agent.joint_retrieval import _position_period_end


@pytest.mark.parametrize(("question", "period"), [
    ("As of March 31, 2026, approximately what percentage of OpenAI does Microsoft own, and how does it account for the investment?", "2026-03-31"),
    ("What were Microsoft's total assets as of March 31, 2026?", "2026-03-31"),
    ("As of March 31, 2026, what was the latest disclosed investment carrying value?", None),
    ("What was known about ownership as of March 31, 2026?", None),
    ("Which 10-Ks were filed as of March 31, 2026?", None),
    ("Compare total assets as of March 31, 2026 and as of June 30, 2026.", None),
])
def test_position_period_scope(question, period):
    assert _position_period_end(question) == period

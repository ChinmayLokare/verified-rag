import pytest

from verified_rag.agent.guard import check_question, question_kind


@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("Why did Example Corp's net sales increase in fiscal 2024?", "reason"),
        ("What drove the change in Example Corp's costs?", "reason"),
        ("How does Example Corp manage cybersecurity risk?", "reason"),
        ("What does Example Corp say about competition?", "reason"),
        ("What was Example Corp's revenue in fiscal 2024?", "figure"),
        ("How much did Example Corp's net income grow from 2023 to 2024?", "figure"),
        ("How many employees does Example Corp have?", "figure"),
        ("How much revenue did Example Corp report and why did it change?", "mixed"),
        ("Example Corp lawsuits", "mixed"),
    ],
)
def test_question_kind(question: str, kind: str) -> None:
    assert question_kind(question) == kind


def test_guard_still_refuses_advice_and_forecasts() -> None:
    assert check_question("Should I buy Example Corp stock?") is not None
    assert check_question("Will Example Corp's revenue grow next year?") is not None
    assert check_question("Why did Example Corp's revenue grow?") is None

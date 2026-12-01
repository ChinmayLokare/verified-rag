"""Grade outcomes and summarize. Pure; no model calls.

- Answerable question, answered: correct if any number in the answer states the expected value
  at its written precision (same rule as the verifier); otherwise wrong.
- Answerable question, refused: a refusal. It costs coverage, not correctness.
- Should-refuse question: correct if refused; answering it is wrong.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from verified_rag.verify.numbers import WrittenNumber, find_numbers, matches

Grade = Literal["correct", "wrong", "refused", "correct_refusal", "wrong_answered"]


def grade(
    kind: str, status: str, answer_text: str | None, expected: Decimal | None, unit: str | None
) -> Grade:
    if kind == "refuse":
        return "correct_refusal" if status == "refused" else "wrong_answered"
    if status != "answered":
        return "refused"
    if expected is None or unit is None:
        raise ValueError("answerable questions need an expected value and unit")
    numbers = [n for n in find_numbers(answer_text or "") if not n.is_year]
    return "correct" if any(matches(n, expected, unit) for n in numbers) else "wrong"


@dataclass(frozen=True)
class Summary:
    answerable: int
    answered: int
    correct: int
    wrong: int
    refuse_questions: int
    correct_refusals: int

    @property
    def coverage(self) -> float:
        return self.answered / self.answerable if self.answerable else 0.0

    @property
    def wrong_answer_rate(self) -> float:
        return self.wrong / self.answered if self.answered else 0.0

    @property
    def accuracy_on_all(self) -> float:
        return self.correct / self.answerable if self.answerable else 0.0


def summarize(grades: list[tuple[str, Grade]]) -> Summary:
    answerable = [g for k, g in grades if k != "refuse"]
    refusals = [g for k, g in grades if k == "refuse"]
    return Summary(
        answerable=len(answerable),
        answered=sum(g in ("correct", "wrong") for g in answerable),
        correct=answerable.count("correct"),
        wrong=answerable.count("wrong"),
        refuse_questions=len(refusals),
        correct_refusals=refusals.count("correct_refusal"),
    )


# --- M4: one grading function for every eval set -------------------------------------------------

QuestionGrade = Literal[
    "correct",  # answered, and right
    "partial",  # answered; the grader says it covers part of the reference, contradicting none
    "wrong",  # answered, and wrong
    "wrong_section",  # answered from passages outside the expected sections (possibly wrong)
    "ungraded",  # answered, but nothing to grade it against
    "refused",  # an answerable question was refused (costs coverage, not correctness)
    "correct_refusal",  # a should-refuse question was refused
    "wrong_answered",  # a should-refuse question was answered
]

# Grades that count as answered, and which of them count as wrong (design.md section 4).
ANSWERED = {"correct", "partial", "wrong", "wrong_section", "ungraded"}
WRONG = {"wrong", "wrong_answered"}


def _within(written: WrittenNumber, value: Decimal, unit: str, tolerance: Decimal) -> bool:
    """Relative-tolerance match, for references that are rounded (FinanceBench)."""
    if unit == "percent" or written.percent:
        if not written.percent:
            return False
        target = value if unit == "percent" else value * 100
        return abs(written.value - target) <= tolerance * abs(target) + Decimal("0.05")
    amount = -written.amount if written.negative else written.amount
    return abs(amount - value) <= tolerance * abs(value)


def grade_figure(answer_text: str, value: Decimal, unit: str, tolerance: Decimal | None) -> bool:
    numbers = [n for n in find_numbers(answer_text) if not n.is_year]
    if tolerance is None:
        return any(matches(n, value, unit) for n in numbers)
    return any(_within(n, value, unit, tolerance) for n in numbers)


def grade_reason_by_sections(cited: set[str], expected: set[str]) -> QuestionGrade:
    return "correct" if cited and cited <= expected else "wrong_section"

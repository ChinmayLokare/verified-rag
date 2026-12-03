import pytest

from verified_rag.verify.confidence import Signals, confidence


def test_a_clean_numeric_answer_is_fully_confident() -> None:
    assert confidence(Signals(model_calls=2, numeric_claims=1, answer_coverage=1.0)) == 1.0


@pytest.mark.parametrize(
    ("signals", "expected"),
    [
        (Signals(model_calls=2, retries=1), 0.75),  # the first draft failed verification
        (Signals(model_calls=2, tool_errors=1), 0.9),
        (Signals(model_calls=2, tool_errors=9), 0.7),  # capped
        (Signals(model_calls=6), 0.8),  # four calls beyond the expected two
        (Signals(model_calls=2, min_resolution=0.9), 0.85),  # a fuzzy name match
        (Signals(model_calls=2, textual_claims=1), 0.9),
        (Signals(model_calls=2, answer_coverage=0.6), 0.8),
    ],
)
def test_each_warning_sign_costs_points(signals: Signals, expected: float) -> None:
    assert confidence(signals) == pytest.approx(expected)


def test_the_score_stays_between_zero_and_one() -> None:
    worst = Signals(model_calls=50, retries=3, nudges=1, tool_errors=20, min_resolution=0.5,
                    answer_coverage=0.0, textual_claims=3)  # fmt: skip
    assert confidence(worst) == 0.0


# --- choosing the threshold (evals/harness/calibrate.py) ----------------------------------------

from evals.harness.calibrate import Point, choose  # noqa: E402


def test_choose_takes_the_lowest_safe_threshold() -> None:
    points = [Point(1.0, False)] * 60 + [Point(0.7, True), Point(0.7, False), Point(0.9, False)]
    # At 0.0 the wrong rate is 1/63 (1.6%), already under 2%.
    assert choose(points, 0.02) == 0.0
    # Under a 1% target the wrong answer at 0.7 must be cut, and with it the right one.
    assert choose(points, 0.01) == 0.9


def test_choose_refuses_everything_when_nothing_is_safe() -> None:
    assert choose([Point(1.0, True)], 0.02) > 1.0

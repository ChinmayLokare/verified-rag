"""Confidence for a verified answer (design.md 8.6). Pure; no frameworks.

The verifier is a hard gate: an answer that fails it is never returned. Confidence ranks the
answers that pass: how smoothly the request went and how tightly the answer fits its evidence.
Below a calibrated threshold (M5, ``agent_min_confidence``) the system refuses anyway.

The score starts at 1.0 and loses points for warning signs. The weights are a hand-set,
readable starting point; the threshold, not the weights, is what calibration chooses, on a
held-out split (evals/harness/calibrate.py). Re-derive the threshold whenever the model,
prompts or retrieval change.
"""

from dataclasses import asdict, dataclass

# Penalties (score points out of 1.0).
RETRY = 0.25  # the first draft failed verification and had to be fixed
TOOL_ERROR = 0.10  # each tool call that returned an error, up to TOOL_ERROR_CAP
TOOL_ERROR_CAP = 0.30
NUDGE = 0.10  # the model replied without tools and had to be reminded
EXTRA_CALL = 0.05  # each model call beyond EXPECTED_CALLS, up to EXTRA_CALL_CAP
EXPECTED_CALLS = 2  # one tool round, then submit
EXTRA_CALL_CAP = 0.25
FUZZY_MATCH = 0.15  # a company or figure name matched only approximately
TEXTUAL = 0.10  # textual claims rest on a model judge, numeric ones on exact code checks
COVERAGE_FLOOR = 0.8  # answer prose below this share of words covered by claims loses the gap


@dataclass(frozen=True)
class Signals:
    model_calls: int = 0
    retries: int = 0
    nudges: int = 0
    tool_errors: int = 0
    min_resolution: float = 1.0  # lowest name-match score used (1.0 = exact)
    answer_coverage: float | None = None  # share of the prose's content words in its claims
    textual_claims: int = 0
    numeric_claims: int = 0

    def as_dict(self) -> dict[str, float | int | None]:
        return asdict(self)


def confidence(s: Signals) -> float:
    score = 1.0
    if s.retries:
        score -= RETRY
    score -= min(TOOL_ERROR_CAP, TOOL_ERROR * s.tool_errors)
    if s.nudges:
        score -= NUDGE
    score -= min(EXTRA_CALL_CAP, EXTRA_CALL * max(0, s.model_calls - EXPECTED_CALLS))
    if s.min_resolution < 1.0:
        score -= FUZZY_MATCH
    if s.textual_claims:
        score -= TEXTUAL
    if s.answer_coverage is not None and s.answer_coverage < COVERAGE_FLOOR:
        score -= COVERAGE_FLOOR - s.answer_coverage
    return round(max(0.0, min(1.0, score)), 4)

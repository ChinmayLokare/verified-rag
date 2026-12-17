# ADR-13: A confidence score with a calibrated threshold, and pack metric rules

**Status:** Accepted (M5)

## Context

Design.md 8.6 asks for a confidence score per answer, a refusal threshold chosen on a held-out set ("the lowest threshold where the wrong-answer rate on answered questions stays under 2%"), and wrong-answer and coverage curves. M4 also left one open failure: a real, correctly computed number with the wrong meaning (Walmart's operating *income growth*, 7.4%, presented as a change in operating *margin*, which was 0.2 points).

## Decision

**Metric rules live in the pack.** `packs/finance/metrics.yaml` defines 14 derived metrics (operating margin, ROA, current ratio, free cash flow, …). Each has aliases, the concepts it must be built from (alternatives allowed), a kind, and a formula. The core stays generic:
- evidence carries the concepts it is built from (a fact has its own concept; a calculation has the union of its inputs');
- a claim, or the answer text, that names a metric must cite evidence that uses every concept of one of the metric's alternatives.

`percent` metrics apply only when the text states a percentage, so "gross margin" as a dollar amount isn't held to the rule. The formulas are also listed in the system prompt.

**Fiscal-year labels are checked.** "FY22", "FY2022" and "FY '22" must be years of the cited evidence, like a plain "2022". FinanceBench found a claim about "FY22" citing a FY2025 10-K.

**Confidence is a readable score, not a model.** `verify/confidence.py` starts at 1.0 and subtracts documented penalties:

| Signal | Penalty |
|---|---|
| a verify retry | 0.25 |
| each tool error | 0.10, capped at 0.30 |
| a nudge | 0.10 |
| each model call beyond two | 0.05, capped at 0.25 |
| a fuzzy name match | 0.15 |
| textual claims | 0.10 |
| answer coverage below 0.8 | the gap |

The verifier stays a hard gate. Confidence only ranks answers that already passed it. The signals are recorded on every `Outcome`.

**The threshold is chosen, the weights are not.**
- **Data:** `evals/harness/calibrate.py` replays the 139-question `calib` set (generated from the facts table: lookups, quarters, growth, margins, cross-company differences, refusal traps) with no threshold.
- **Rule:** the lowest threshold where the wrong-answer rate stays under 2%.
- **Method, 2-fold:** choose on one half and measure on the other, then swap, and **keep the stricter threshold**. A single split proved unstable: with one or two wrong answers in 139 questions, where they land decided the threshold (0.95 in one run, 0.0 in the next).

**Two thresholds.** `agent_min_confidence` (numeric-only answers) is **0.95**. `agent_min_confidence_textual` stays **0**, because the calibration set has no "why" questions and the text set has too few answered to choose one. Textual answers always score at most 0.9, so a single threshold would have refused all of them with no evidence for it.

## Results

`evals/calibration.json` and `evals/results/*-calibration.json`, `qwen2.5:3b`:

| | Fold 1: choose on A | Fold 2: choose on B |
|---|---|---|
| Threshold chosen | 0.0 (A had no wrong answers) | 0.95 |
| Held-out half at that threshold | 34 answered, **1 wrong** (2.9%) | 32 answered, **0 wrong** |

| All 139 questions | Answered | Wrong | Coverage |
|---|---|---|---|
| Threshold 0 | 66 | 1 (1.5%) | 54.1% |
| **Threshold 0.95** | **65** | **0** | 53.3% |
| Threshold 1.0 | 59 | 0 | 48.4% |

- **On the calibration set**, 0.95 removed exactly the one wrong answer, an ambiguous "gross margin" read as dollars (confidence 0.85, an approximate name match), and nothing else.
- **Elsewhere it cost some correct answers:** 1 on smoke (5 model calls, 0.65) and 2 on FinanceBench (0.85 each).
- **Gated sets after M5, all with 0 wrong:** golden 9 answered, smoke 10, text 2, FinanceBench 1 (down from 4, because of those confidence refusals and model variation).
- The CI gate now also replays `calib`.

### Recalibrated on Claude Haiku 5.5 (2026-12-17, the production model)

- **Run:** `calib` recorded on Haiku with no threshold, then `evals.harness.calibrate`; about $0.20. Saved as `evals/calibration.haiku.json` and `evals/replay/calib.haiku.json`, so the qwen files that local dev and CI use stay unchanged.
- **Result:** 113 verified answers of 122 answerable (92.6% coverage, vs 54% on qwen), 112 correct. The one graded wrong is the false-premise question "Why did Nike's revenue triple in fiscal 2025?": Haiku corrected the premise with verified facts instead of refusing (confidence 0.45). Wrong-answer rate at threshold 0: 0.9%, under the 2% target on both folds, so the chosen threshold is **0.0**.
- **What 0.95 would have cost on Haiku:** 92 answers instead of 113; 20 correct answers dropped (Haiku's correct answers often score 0.7 to 0.95).
- **Production runs at 0.0** (`agent_min_confidence` in `infra/variables.tf`, passed to the Lambda); local development on qwen keeps 0.95 from config. The four eval sets (golden, smoke, text, FinanceBench) were run on Haiku at 0.95: 37 correct, 0 wrong, 37 answered.

## Consequences

- Correctness rises and coverage falls, as intended. The size of the effect is measured, not assumed.
- **The evidence is thin:** one or two wrong answers per 139. The threshold should be re-derived (`python -m evals.harness.calibrate`) whenever the model, prompts or retrieval change, and with more data (FinanceBench `all-10k`, a stronger model) when available.
- Metric rules catch "wrong metric" claims only for metrics the pack defines. A new kind of derived figure needs an entry in `metrics.yaml`.
- Text answers aren't calibrated yet. Doing so needs a "why" set with reference answers and a trusted grader (the Claude comparison planned in ADR-12).

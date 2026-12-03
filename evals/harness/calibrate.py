"""Choose the confidence threshold on a held-out split (design.md 8.6, M5).

    python -m uv run python -m evals.harness.calibrate [--set calib] [--target 0.02]

1. Replay the recorded set (free, no model) with no threshold, so every verified answer keeps
   its confidence score.
2. Split the questions in two by position (A = even, B = odd).
3. Two folds: on A, pick the lowest threshold at which the wrong-answer rate of the answers
   at or above it stays under the target (2% by default), and measure it on held-out B; then
   the other way round. Keep the stricter of the two thresholds.
4. Report each fold's held-out result, the chosen threshold on all answers, and the curve
   (coverage and wrong-answer rate for every threshold).

Writes evals/results/<stamp>-calibration.json and evals/calibration.json (the chosen threshold
and how it was chosen). Copy the threshold into config (``agent_min_confidence``) and re-record
the gated sets; re-calibrate whenever the model, prompts or retrieval change.
"""

import argparse
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.harness.eval import RESULTS, run_eval
from evals.harness.grade import ANSWERED, WRONG
from verified_rag.config import get_settings

ROOT = Path(__file__).resolve().parent.parent
GRID = [round(i * 0.05, 2) for i in range(21)]


@dataclass(frozen=True)
class Point:
    confidence: float
    wrong: bool


def _stats(points: list[Point], answerable: int, threshold: float) -> dict[str, Any]:
    kept = [p for p in points if p.confidence >= threshold]
    wrong = sum(p.wrong for p in kept)
    return {
        "threshold": threshold,
        "answered": len(kept),
        "wrong": wrong,
        "wrong_rate": round(wrong / len(kept), 4) if kept else 0.0,
        "coverage": round(len(kept) / answerable, 4) if answerable else None,
    }


def choose(points: list[Point], target: float) -> float:
    """Lowest threshold whose kept answers have a wrong-answer rate under ``target``."""
    for t in sorted({0.0, *(p.confidence for p in points)}):
        kept = [p for p in points if p.confidence >= t]
        if not kept or sum(p.wrong for p in kept) / len(kept) < target:
            return t
    return 1.01  # nothing is safe enough: refuse everything


def calibrate(set_name: str = "calib", target: float = 0.02) -> dict[str, Any]:
    # No threshold while measuring, so every verified answer keeps its score.
    settings = get_settings().model_copy(
        update={"agent_min_confidence": 0.0, "agent_min_confidence_textual": 0.0}
    )
    run = run_eval(set_name, "replay", settings=settings)
    halves: dict[str, tuple[list[Point], int]] = {"A": ([], 0), "B": ([], 0)}
    for i, r in enumerate(run.results):
        half = "A" if i % 2 == 0 else "B"
        points, answerable = halves[half]
        if r.question.kind != "refuse":
            answerable += 1
        if r.grade in ANSWERED or r.grade == "wrong_answered":
            assert r.outcome is not None  # noqa: S101
            conf = r.outcome.confidence if r.outcome.confidence is not None else 0.0
            points.append(Point(conf, r.grade in WRONG))
        halves[half] = (points, answerable)
    (a_points, a_answerable), (b_points, b_answerable) = halves["A"], halves["B"]
    # Two folds: choose on one half, measure on the other, then swap. Wrong answers are rare
    # (one or two per 140 questions), so a single split decides the threshold by where they
    # happen to land; keeping the stricter fold's threshold is the conservative choice.
    fold_ab = choose(a_points, target)
    fold_ba = choose(b_points, target)
    threshold = max(fold_ab, fold_ba)
    every = a_points + b_points
    answerable = a_answerable + b_answerable
    return {
        "set": set_name,
        "model": run.model_id,
        "target_wrong_rate": target,
        "threshold": threshold,
        "stale": sum(r.grade == "stale" for r in run.results),
        "folds": [
            {
                "choose_on": "A",
                "threshold": fold_ab,
                "on_A": _stats(a_points, a_answerable, fold_ab),
                "held_out_B": _stats(b_points, b_answerable, fold_ab),
            },
            {
                "choose_on": "B",
                "threshold": fold_ba,
                "on_B": _stats(b_points, b_answerable, fold_ba),
                "held_out_A": _stats(a_points, a_answerable, fold_ba),
            },
        ],
        "all_at_threshold": _stats(every, answerable, threshold),
        "all_at_zero": _stats(every, answerable, 0.0),
        "curve": [_stats(every, answerable, t) for t in GRID],
        "confidences": {
            "correct": sorted(p.confidence for p in every if not p.wrong),
            "wrong": sorted(p.confidence for p in every if p.wrong),
        },
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="evals.harness.calibrate")
    p.add_argument("--set", default="calib")
    p.add_argument("--target", type=float, default=0.02, help="wrong-answer rate to stay under")
    args = p.parse_args(argv)
    report = calibrate(args.set, args.target)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{stamp}-calibration.json").write_text(json.dumps(report, indent=2) + "\n")
    chosen = {k: report[k] for k in ("set", "model", "target_wrong_rate", "threshold")}
    chosen |= {"folds": report["folds"], "date": stamp}
    (ROOT / "calibration.json").write_text(json.dumps(chosen, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "curve"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

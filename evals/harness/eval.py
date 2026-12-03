"""One eval runner for every set (M4, design.md section 11).

    python -m uv run python -m evals.harness.eval --set golden [--mode live|record|replay]
        [--scope ours|all-10k] [--rebuild] [--limit N] [--paid]

Sets: smoke (M2 figures), text (M3 "why"), golden (hard cases), financebench (acceptance test).

Modes:
- ``live``: real model and data; nothing is stored.
- ``record``: like live, but every model reply, tool result, evidence load, judge verdict and
  grade is stored in a replay file, and the summary becomes that set's gate baseline.
- ``replay``: the stored results stand in for the model and data: free, offline, deterministic.
  This is what CI runs. A miss (the code now sends something new) means: re-record.

Paid providers (answer model or grader) need ``--paid`` (CLAUDE.md). Results go to
evals/results/; replay files and baselines to evals/replay/ (FinanceBench: the gitignored raw
store, because of its license).
"""

import argparse
import json
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

import psycopg

from evals.harness.build import (
    build_calib,
    build_financebench,
    build_golden,
    build_smoke,
    build_text,
)
from evals.harness.grade import (
    ANSWERED,
    WRONG,
    QuestionGrade,
    grade_figure,
    grade_reason_by_sections,
)
from evals.harness.grader import AnswerGrader, build_grader, grader_settings
from evals.harness.replay import Mode as ReplayMode
from evals.harness.replay import (
    ReplayChatModel,
    ReplayGrader,
    ReplayJudge,
    ReplayMiss,
    ReplayStore,
    ReplayTools,
    replay_evidence,
)
from evals.harness.sets import SETS_DIR, EvalQuestion, load_set, save_set
from verified_rag.agent.ask import AskHooks, EvidenceLoader, ask, text_tools
from verified_rag.agent.graph import Outcome
from verified_rag.agent.judge import ModelSupportJudge
from verified_rag.agent.models import build_chat_model
from verified_rag.agent.tools import ToolRunner
from verified_rag.config import Settings, get_settings
from verified_rag.packs.loader import load_pack
from verified_rag.store.db import QueryLimits, connect

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
REPLAY_DIR = ROOT / "replay"
SET_NAMES = ("smoke", "text", "golden", "financebench", "calib")
Mode = Literal["live", "record", "replay"]


@dataclass
class QuestionResult:
    question: EvalQuestion
    grade: QuestionGrade | Literal["stale"]
    outcome: Outcome | None
    detail: str = ""


@dataclass
class EvalRun:
    set_name: str
    mode: str
    model_id: str
    grader_id: str
    system: str = "verifiedrag"
    results: list[QuestionResult] = field(default_factory=list[QuestionResult])
    minutes: float = 0.0

    def summary(self) -> dict[str, Any]:
        graded = [r for r in self.results if r.grade != "stale"]
        answerable = [r for r in graded if r.question.kind != "refuse"]
        refusable = [r for r in graded if r.question.kind == "refuse"]
        answered = [r for r in answerable if r.grade in ANSWERED]
        wrong = [r for r in graded if r.grade in WRONG]
        wrong_answerable = [r for r in answered if r.grade in WRONG]
        timed = [r.outcome.elapsed_s for r in graded if r.outcome and r.outcome.elapsed_s > 0]
        counts: dict[str, int] = {}
        for r in self.results:
            counts[r.grade] = counts.get(r.grade, 0) + 1
        by_kind: dict[str, dict[str, int]] = {}
        for r in graded:
            kind = by_kind.setdefault(r.question.kind, {})
            kind[r.grade] = kind.get(r.grade, 0) + 1
        return {
            "set": self.set_name,
            "system": self.system,
            "mode": self.mode,
            "model": self.model_id,
            "grader": self.grader_id,
            "questions": len(self.results),
            "stale": counts.get("stale", 0),
            "answerable": len(answerable),
            "answered": len(answered),
            "correct": sum(r.grade == "correct" for r in answered),
            "partial": sum(r.grade == "partial" for r in answered),
            "wrong": len(wrong),
            "wrong_section": sum(r.grade == "wrong_section" for r in answered),
            "coverage": round(len(answered) / len(answerable), 4) if answerable else None,
            "wrong_answer_rate": round(len(wrong_answerable) / len(answered), 4)
            if answered
            else 0.0,
            "correct_refusals": f"{sum(r.grade == 'correct_refusal' for r in refusable)}"
            f"/{len(refusable)}",
            "grades": dict(sorted(counts.items())),
            "by_kind": by_kind,
            "latency_p50_s": round(statistics.median(timed), 1) if timed else None,
            "latency_p95_s": round(_p95(timed), 1) if timed else None,
            "cost_usd": round(sum(r.outcome.cost_usd for r in graded if r.outcome), 4),
            "minutes": round(self.minutes, 1),
        }


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]


# --- grading -------------------------------------------------------------------------------------


def grade(
    q: EvalQuestion, outcome: Outcome, grader: AnswerGrader | None
) -> tuple[QuestionGrade, str]:
    if q.kind == "refuse":
        return ("correct_refusal", "") if outcome.status == "refused" else ("wrong_answered", "")
    if outcome.status != "answered":
        return "refused", outcome.refusal_reason or ""
    answer = outcome.answer_text or ""
    e = q.expected
    if q.kind == "figure":
        if e is None or e.value is None or e.unit is None:
            return "ungraded", "no expected value"
        ok = grade_figure(answer, e.value, e.unit, e.tolerance)
        return ("correct" if ok else "wrong"), f"expected {e.value} {e.unit}"
    if e is not None and e.answer and grader is not None:
        label, reason = grader(q.question, e.answer, answer)
        mapped: dict[str, QuestionGrade] = {
            "correct": "correct",
            "partial": "partial",
            "incorrect": "wrong",
        }
        return mapped[label], reason
    if e is not None and e.sections:
        cited = {s for c in outcome.claims for s in c.sections}
        return grade_reason_by_sections(cited, set(e.sections)), f"cited {sorted(cited)}"
    return "ungraded", "no reference"


# --- sets and stores -----------------------------------------------------------------------------


def _paths(settings: Settings, set_name: str, scope: str) -> tuple[Path, Path, Path]:
    """Frozen question set, replay store and gate baseline for a set."""
    if set_name == "financebench":  # CC BY-NC: keep it out of git
        base = settings.raw_dir / "benchmarks" / "financebench"
        stem = f"financebench-{scope}"
        return base / f"{stem}.jsonl", base / f"{stem}.replay.json", base / f"{stem}.baseline.json"
    return (
        SETS_DIR / f"{set_name}.jsonl",
        REPLAY_DIR / f"{set_name}.json",
        REPLAY_DIR / f"{set_name}.baseline.json",
    )


def build_set(
    set_name: str, settings: Settings, scope: str, conn: psycopg.Connection
) -> list[EvalQuestion]:
    pack = load_pack("finance", settings.packs_dir)
    limits = QueryLimits(settings.query_timeout_ms, settings.query_max_rows)
    if set_name == "smoke":
        return build_smoke(conn, pack, limits)
    if set_name == "text":
        return build_text(conn, pack)
    if set_name == "golden":
        return build_golden(conn, pack, limits)
    if set_name == "calib":
        return build_calib(conn, pack, limits)
    subset = build_financebench(settings.raw_dir, pack, scope)  # type: ignore[arg-type]
    print(f"FinanceBench '{scope}': {len(subset.questions)} kept, {len(subset.excluded)} excluded")
    return subset.questions


def model_id(settings: Settings) -> str:
    return f"{settings.llm_provider}:{settings.llm_model}"


# --- running -------------------------------------------------------------------------------------


def replay_hooks(store: ReplayStore, mode: Mode, question: str) -> AskHooks:
    """Record or replay the data side of one question (replay never touches the real one)."""
    replay_mode = cast(ReplayMode, mode)

    def tools(inner: ToolRunner) -> ToolRunner:
        return ReplayTools(None if mode == "replay" else inner, store, replay_mode, question)

    def evidence(inner: EvidenceLoader) -> EvidenceLoader:
        return replay_evidence(None if mode == "replay" else inner, store, replay_mode)

    return AskHooks(wrap_tools=tools, wrap_evidence=evidence)


def _naive_runner(
    settings: Settings, conn: psycopg.Connection, chat: Any
) -> Callable[[str], Outcome]:
    from evals.baseline.naive import naive_answer
    from verified_rag.text.models import FastEmbedder

    embedder = FastEmbedder(settings.embedding_model, settings.model_cache_dir)
    # The baseline searches every company's chunks at once (an exact scan of ~24k vectors), so it
    # gets a longer statement timeout than the agent, which always searches one company.
    limits = QueryLimits(max(settings.query_timeout_ms, 20_000), settings.query_max_rows)

    def answer(question: str) -> Outcome:
        return naive_answer(
            question, conn=conn, chat=chat, embedder=embedder, pack_id="finance", limits=limits
        )

    return answer


def run_eval(
    set_name: str,
    mode: Mode = "replay",
    *,
    settings: Settings | None = None,
    scope: str = "ours",
    rebuild: bool = False,
    limit: int | None = None,
    progress: bool = False,
    system: str = "verifiedrag",
) -> EvalRun:
    settings = settings or get_settings()
    if system == "naive" and mode != "live":
        raise ValueError("the naive baseline runs live only")
    set_path, store_path, _ = _paths(settings, set_name, scope)
    conn = connect(settings.database_url)
    try:
        if rebuild or not set_path.is_file():
            if mode == "replay":
                raise FileNotFoundError(f"{set_path} is missing; record the set first")
            questions = build_set(set_name, settings, scope, conn)
            save_set(set_path, questions)
        else:
            questions = load_set(set_path)
        if limit is not None:
            questions = questions[:limit]

        store = ReplayStore(store_path) if mode != "live" else None
        real_chat = build_chat_model(settings) if mode != "replay" else None
        grader_cfg = grader_settings(settings)
        grader_id = model_id(grader_cfg)
        real_grader = build_grader(settings) if mode != "replay" else None

        if store is None:
            chat: Any = real_chat
            judge: Any = ModelSupportJudge(real_chat) if real_chat is not None else None
            grader: AnswerGrader | None = real_grader
        else:
            chat = ReplayChatModel(
                model_id=model_id(settings), mode=mode, store=store, inner=real_chat
            )
            inner_judge = ModelSupportJudge(real_chat) if real_chat is not None else None
            judge = ReplayJudge(inner_judge, store, cast(ReplayMode, mode))
            grader = ReplayGrader(real_grader, store, cast(ReplayMode, mode), grader_id)

        run = EvalRun(set_name, mode, model_id(settings), grader_id, system=system)
        naive = _naive_runner(settings, conn, real_chat) if system == "naive" else None
        # One set of search tools for the whole run: the models load once, not per question.
        pack = load_pack("finance", settings.packs_dir)
        shared_text = (
            text_tools(settings, pack.spec.text.sections) if pack.spec.text is not None else None
        )
        started = time.monotonic()
        for i, q in enumerate(questions, 1):
            hooks = replay_hooks(store, mode, q.question) if store is not None else None
            try:
                if naive is not None:
                    outcome = naive(q.question)
                else:
                    outcome = ask(
                        q.question,
                        settings,
                        model=chat,
                        conn=conn,
                        judge=judge,
                        hooks=hooks,
                        text=shared_text,
                    )
                g, detail = grade(q, outcome, grader)
                run.results.append(QuestionResult(q, g, outcome, detail))
            except ReplayMiss as exc:
                run.results.append(QuestionResult(q, "stale", None, str(exc)))
            if progress:
                last = run.results[-1]
                took = last.outcome.elapsed_s if last.outcome else 0.0
                print(f"[{i:>3}/{len(questions)}] {last.grade:<15} {took:5.1f}s  {q.question[:90]}",
                      flush=True)  # fmt: skip
        run.minutes = (time.monotonic() - started) / 60
        if store is not None and mode == "record":
            store.save(prune=limit is None)
        return run
    finally:
        conn.close()


def write_results(run: EvalRun, scope: str) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    set_label = run.set_name if run.set_name != "financebench" else f"financebench-{scope}"
    safe_model = run.model_id.replace(":", "_").replace("/", "_")
    name = f"{stamp}-{set_label}-{safe_model}"
    if run.system != "verifiedrag":
        name += f"-{run.system}"
    RESULTS.mkdir(exist_ok=True)
    with (RESULTS / f"{name}.jsonl").open("w", encoding="utf-8") as out:
        for r in run.results:
            row = {
                "id": r.question.id,
                "kind": r.question.kind,
                "question": r.question.question,
                "grade": r.grade,
                "detail": r.detail,
                "outcome": r.outcome.model_dump(mode="json") if r.outcome else None,
            }
            out.write(json.dumps(row, default=str) + "\n")
    path = RESULTS / f"{name}.summary.json"
    path.write_text(json.dumps(run.summary(), indent=2) + "\n", encoding="utf-8")
    return path


def _paid(settings: Settings) -> bool:
    return settings.llm_provider != "ollama" or grader_settings(settings).llm_provider != "ollama"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="evals.harness.eval")
    p.add_argument("--set", required=True, choices=SET_NAMES)
    p.add_argument("--mode", choices=["live", "record", "replay"], default="live")
    p.add_argument("--scope", choices=["ours", "all-10k"], default="ours", help="FinanceBench")
    p.add_argument("--rebuild", action="store_true", help="rebuild the set from the database")
    p.add_argument("--limit", type=int, help="first N questions only")
    p.add_argument("--paid", action="store_true", help="allow a paid answer model or grader")
    p.add_argument(
        "--system",
        choices=["verifiedrag", "naive"],
        default="verifiedrag",
        help="naive: the chunk-embed-generate baseline on the same questions (live only)",
    )
    args = p.parse_args(argv)

    settings = get_settings()
    if args.mode != "replay" and _paid(settings) and not args.paid:
        print("a paid answer model or grader is configured; pass --paid to run it", file=sys.stderr)
        return 1
    run = run_eval(
        args.set,
        args.mode,
        settings=settings,
        scope=args.scope,
        rebuild=args.rebuild,
        limit=args.limit,
        progress=True,
        system=args.system,
    )
    summary = run.summary()
    path = write_results(run, args.scope)
    if args.mode == "record" and args.limit is None and args.system == "verifiedrag":
        _, _, baseline = _paths(settings, args.set, args.scope)
        baseline.parent.mkdir(parents=True, exist_ok=True)
        gate = {k: summary[k] for k in ("questions", "answered", "correct", "wrong", "grades")}
        baseline.write_text(json.dumps(gate, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"wrote {path}")
    if summary["stale"]:
        print(f"{summary['stale']} question(s) need re-recording (replay misses)", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

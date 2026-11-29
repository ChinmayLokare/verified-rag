"""Agent eval for text questions (M3): "why" and "how" questions answered from filing text.

    python -m uv run python -m evals.harness.text_run [--answerable 8 --unanswerable 2]

Answerable questions come from the retrieval templates (evals/harness/retrieval.py), sampled
deterministically across companies. Unanswerable ones ask about things 10-Ks don't discuss;
the right outcome is a refusal.

Grading, for answerable questions:
- correct:        answered, verified, and every cited passage is from an expected section
- wrong_section:  answered and verified, but a cited passage is from another section
                  (counted as possibly wrong: the quote is real, the topic may not be)
- refused:        no answer
For unanswerable questions: refused is correct; any answer is wrong.

Same paid-call rule as the M2 eval: a paid provider needs --paid.
"""

import argparse
import json
import random
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.harness.retrieval import TEMPLATES, RetrievalQuestion, build
from verified_rag.agent.ask import ask
from verified_rag.config import get_settings
from verified_rag.packs.loader import load_pack
from verified_rag.refs import parse_ref
from verified_rag.store.db import QueryLimits, connect
from verified_rag.store.templates import chunks_by_id

RESULTS = Path(__file__).resolve().parent.parent / "results"
ASKABLE = {"revenue_why", "cyber", "fx", "competition", "legal", "rates"}
UNANSWERABLE = [
    "What does {c} say about its plans to build a base on the Moon?",
    "Why did {c} decide to stop selling products in Antarctica?",
]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="evals.harness.text_run")
    p.add_argument("--pack", default="finance")
    p.add_argument("--answerable", type=int, default=8)
    p.add_argument("--unanswerable", type=int, default=2)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--paid", action="store_true", help="allow a paid model provider")
    args = p.parse_args(argv)

    settings = get_settings()
    if settings.llm_provider != "ollama" and not args.paid:
        print("refusing to run a paid provider without --paid", file=sys.stderr)
        return 1
    pack = load_pack(args.pack, settings.packs_dir)
    names = {e.ref.upper(): (e.aliases[0] if e.aliases else e.ref) for e in pack.spec.entities}
    limits = QueryLimits(settings.query_timeout_ms, settings.query_max_rows)
    rng = random.Random(args.seed)  # noqa: S311 - sampling questions, not security

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    name = f"{stamp}-text-{settings.llm_model.replace(':', '_').replace('/', '_')}"
    RESULTS.mkdir(exist_ok=True)
    detail_path = RESULTS / f"{name}.jsonl"

    with connect(settings.database_url) as conn:
        pool = [q for q in build(conn, pack.spec.id, names) if q.id.split("-", 1)[1] in ASKABLE]
        rng.shuffle(pool)
        picked: list[RetrievalQuestion] = []
        used = set[str]()
        for q in pool:  # spread across companies and templates
            key = q.id.split("-", 1)[1]
            if q.ticker in used or key in {x.id.split("-", 1)[1] for x in picked[-2:]}:
                continue
            picked.append(q)
            used.add(q.ticker)
            if len(picked) == args.answerable:
                break
        tickers = sorted(names)
        rng.shuffle(tickers)
        unanswerable = [
            (t, UNANSWERABLE[i % len(UNANSWERABLE)].format(c=names[t]))
            for i, t in enumerate(tickers[: args.unanswerable])
        ]
        print(f"{len(picked)} answerable + {len(unanswerable)} unanswerable questions", flush=True)

        rows: list[dict[str, Any]] = []
        started = time.monotonic()
        items: list[tuple[str, str, frozenset[str] | None]] = [
            (q.id, q.text, q.sections) for q in picked
        ]
        items += [(f"{t}-unanswerable", text, None) for t, text in unanswerable]
        with detail_path.open("w", encoding="utf-8") as out:
            for i, (qid, text, sections) in enumerate(items, 1):
                outcome = ask(text, settings, args.pack, conn=conn)
                cited = sorted({r for c in outcome.claims for r in c.evidence})
                chunk_ids = [parse_ref(r).id for r in cited if r.startswith("chunk_")]
                found = chunks_by_id(conn, chunk_ids, limits) if chunk_ids else {}
                cited_sections = sorted({str(c.section) for c in found.values()})
                if sections is None:
                    result = "correct_refusal" if outcome.status == "refused" else "wrong"
                elif outcome.status == "refused":
                    result = "refused"
                elif cited_sections and set(cited_sections) <= sections:
                    result = "correct"
                else:
                    result = "wrong_section"
                row = {
                    "id": qid,
                    "question": text,
                    "expected_sections": sorted(sections) if sections else None,
                    "result": result,
                    "status": outcome.status,
                    "answer": outcome.answer_text,
                    "claims": [c.model_dump() for c in outcome.claims],
                    "cited_sections": cited_sections,
                    "refusal_reason": outcome.refusal_reason,
                    "problems": outcome.verification_problems[:5],
                    "model_calls": outcome.model_calls,
                    "seconds": round(outcome.elapsed_s, 1),
                }
                rows.append(row)
                out.write(json.dumps(row) + "\n")
                print(f"[{i}/{len(items)}] {result:<15} {outcome.elapsed_s:5.0f}s  {text}",
                      flush=True)  # fmt: skip

    answerable = [r for r in rows if r["expected_sections"] is not None]
    answered = [r for r in answerable if r["status"] == "answered"]
    correct = [r for r in answered if r["result"] == "correct"]
    refusals = [r for r in rows if r["expected_sections"] is None]
    summary = {
        "model": settings.llm_model,
        "provider": settings.llm_provider,
        "seed": args.seed,
        "answerable": len(answerable),
        "answered": len(answered),
        "correct": len(correct),
        "wrong_section": len(answered) - len(correct),
        "coverage": round(len(answered) / max(len(answerable), 1), 3),
        "section_precision": round(len(correct) / max(len(answered), 1), 3),
        "correct_refusals": f"{sum(r['result'] == 'correct_refusal' for r in refusals)}"
        f"/{len(refusals)}",
        "minutes": round((time.monotonic() - started) / 60, 1),
        "templates": len(TEMPLATES),
    }
    (RESULTS / f"{name}.summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

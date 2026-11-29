"""Retrieval eval for the text path (M3). Free: no answer-model calls.

    python -m uv run python -m evals.harness.retrieval [--embedders A,B,...]

Questions come from fixed templates, filled in for every company whose filing text is indexed
(its most recent indexed 10-K). Each template names the 10-K sections where the answer lives;
those labels come from the form's structure (cybersecurity is Item 1C), not from memory.

A query "hits" at rank k if one of the top k passages is from an expected section. This is a
coarse label (right section, not proven right passage); the agent eval and M4's golden set
check answers. Reported per retriever: keyword only, vector only, hybrid (RRF), hybrid plus
reranker.

``--embedders`` also compares embedding models by vector-only search over the same documents,
embedded in memory, so the database doesn't need re-indexing (design.md open question 3).
"""

import argparse
import json
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from verified_rag.agent.ask import text_tools
from verified_rag.config import get_settings
from verified_rag.packs.loader import load_pack
from verified_rag.store.db import QueryLimits, connect
from verified_rag.store.templates import SearchMode
from verified_rag.text.models import Embedder, FastEmbedder, Reranker
from verified_rag.text.search import SearchConfig, search_passages

RESULTS = Path(__file__).resolve().parent.parent / "results"
TOP = 10

# (id, question template, sections where the answer lives)
TEMPLATES: list[tuple[str, str, frozenset[str]]] = [
    ("cyber", "How does {c} manage cybersecurity risk?", frozenset({"item_1c"})),
    ("competition", "What does {c} say about competition?", frozenset({"item_1", "item_1a"})),
    ("fx", "How do foreign currency exchange rates affect {c}?",
     frozenset({"item_1a", "item_7", "item_7a"})),
    ("revenue_why", "What drove the change in {c}'s revenue in fiscal {y}?",
     frozenset({"item_7"})),
    ("properties", "Where are {c}'s principal properties and headquarters?",
     frozenset({"item_2"})),
    ("legal", "What legal proceedings does {c} report?", frozenset({"item_3", "item_8"})),
    ("employees", "How many employees does {c} have?", frozenset({"item_1"})),
    ("rates", "How exposed is {c} to changes in interest rates?",
     frozenset({"item_7a", "item_7", "item_1a"})),
    ("controls", "Did {c}'s management conclude its internal control over financial"
     " reporting was effective?", frozenset({"item_9a"})),
    ("capital_return", "Does {c} pay dividends or buy back its shares?",
     frozenset({"item_5", "item_7"})),
]  # fmt: skip


@dataclass(frozen=True)
class RetrievalQuestion:
    id: str
    entity_id: int
    ticker: str
    fiscal_year: int
    text: str
    sections: frozenset[str]


def build(conn: psycopg.Connection, pack_id: str, names: dict[str, str]) -> list[RetrievalQuestion]:
    rows = conn.execute(
        "SELECT DISTINCT ON (d.entity_id) d.entity_id, e.attributes->>'ticker', t.fiscal_year"
        " FROM document_texts t JOIN documents d USING (document_id)"
        " JOIN entities e ON e.entity_id = d.entity_id"
        " WHERE t.status = 'indexed' AND t.pack_id = %s"
        " ORDER BY d.entity_id, d.filed_at DESC",
        (pack_id,),
    ).fetchall()
    out: list[RetrievalQuestion] = []
    for entity_id, ticker, year in sorted(rows, key=lambda r: str(r[1])):
        name = names.get(str(ticker), str(ticker))
        for qid, template, sections in TEMPLATES:
            text = template.format(c=name, y=year)
            out.append(
                RetrievalQuestion(
                    f"{ticker}-{qid}", int(entity_id), str(ticker), int(year), text, sections
                )
            )
    return out


def _first_hit(sections: list[str | None], expected: frozenset[str]) -> int | None:
    return next((i + 1 for i, s in enumerate(sections) if s in expected), None)


def _metrics(ranks: list[int | None]) -> dict[str, float]:
    n = len(ranks) or 1
    return {
        "hit@1": round(sum(1 for r in ranks if r == 1) / n, 3),
        "hit@4": round(sum(1 for r in ranks if r is not None and r <= 4) / n, 3),
        "mrr@10": round(sum(1 / r for r in ranks if r is not None) / n, 3),
    }


def run_retrievers(
    conn: psycopg.Connection,
    questions: list[RetrievalQuestion],
    embedder: Embedder,
    reranker: Reranker | None,
    pack_id: str,
    limits: QueryLimits,
) -> dict[str, Any]:
    configs: list[tuple[str, SearchMode, bool]] = [
        ("keyword", "keyword", False),
        ("vector", "vector", False),
        ("hybrid", "hybrid", False),
        ("hybrid+rerank", "hybrid", True),
    ]
    out: dict[str, Any] = {}
    for label, mode, rerank in configs:
        ranks: list[int | None] = []
        per_template: dict[str, list[int | None]] = defaultdict(list)
        started = time.monotonic()
        for q in questions:
            rows = search_passages(
                conn,
                embedder,
                reranker if rerank else None,
                pack_id=pack_id,
                entity_id=q.entity_id,
                query=q.text,
                fiscal_year=q.fiscal_year,
                sections=None,
                limits=limits,
                config=SearchConfig(candidates=20, rerank_pool=20, top_k=TOP),
                mode=mode,
            )
            rank = _first_hit([r.section for r in rows], q.sections)
            ranks.append(rank)
            per_template[q.id.split("-", 1)[1]].append(rank)
        ms = (time.monotonic() - started) * 1000 / max(len(questions), 1)
        out[label] = {
            **_metrics(ranks),
            "ms_per_query": round(ms),
            "per_template_hit@4": {k: _metrics(v)["hit@4"] for k, v in per_template.items()},
        }
        print(f"{label:<14} {out[label]['hit@1']:.2f} hit@1  {out[label]['hit@4']:.2f} hit@4"
              f"  {out[label]['mrr@10']:.2f} MRR  {ms:6.0f} ms/query", flush=True)  # fmt: skip
    return out


def compare_embedders(
    conn: psycopg.Connection, questions: list[RetrievalQuestion], models: list[str], cache: Path
) -> dict[str, Any]:
    """Vector-only search per model, over the same chunks, embedded in memory."""
    chunks: dict[tuple[int, int], list[tuple[str, str | None]]] = defaultdict(list)
    for entity_id, year, header, text, section in conn.execute(
        "SELECT entity_id, fiscal_year, context_header, text, section FROM v_chunks"
        " ORDER BY chunk_id"
    ):
        chunks[(int(entity_id), int(year))].append((f"{header}\n{text}", section))
    wanted = {(q.entity_id, q.fiscal_year) for q in questions}
    out: dict[str, Any] = {}
    for model in models:
        started = time.monotonic()
        embedder = FastEmbedder(model, cache)
        vectors = {k: embedder.embed_documents([t for t, _ in chunks[k]]) for k in wanted}
        indexed_s = time.monotonic() - started
        ranks: list[int | None] = []
        for q in questions:
            qv = embedder.embed_query(q.text)
            docs = vectors[(q.entity_id, q.fiscal_year)]
            scored = sorted(
                range(len(docs)),
                key=lambda i: -sum(a * b for a, b in zip(qv, docs[i], strict=True)),
            )[:TOP]
            sections = [chunks[(q.entity_id, q.fiscal_year)][i][1] for i in scored]
            ranks.append(_first_hit(sections, q.sections))
        count = sum(len(chunks[k]) for k in wanted)
        out[model] = {**_metrics(ranks), "chunks": count,
                      "chunks_per_s": round(count / indexed_s, 1)}  # fmt: skip
        print(f"{model:<45} {out[model]}", flush=True)
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="evals.harness.retrieval")
    p.add_argument("--pack", default="finance")
    p.add_argument("--embedders", help="comma-separated models to compare (vector only)")
    args = p.parse_args(argv)

    settings = get_settings()
    pack = load_pack(args.pack, settings.packs_dir)
    if pack.spec.text is None:
        print(f"pack {args.pack} has no text path")
        return 1
    names = {e.ref.upper(): (e.aliases[0] if e.aliases else e.ref) for e in pack.spec.entities}
    limits = QueryLimits(settings.query_timeout_ms, settings.query_max_rows)
    tools = text_tools(settings, pack.spec.text.sections)
    embedder, reranker = tools.models()
    with connect(settings.database_url) as conn:
        questions = build(conn, pack.spec.id, names)
        print(f"{len(questions)} questions over {len(questions) // len(TEMPLATES)} companies")
        summary: dict[str, Any] = {
            "questions": len(questions),
            "companies": sorted({q.ticker for q in questions}),
            "embedding_model": embedder.name,
            "reranker_model": reranker.name if reranker else None,
            "retrievers": run_retrievers(conn, questions, embedder, reranker, pack.spec.id, limits),
        }
        if args.embedders:
            models = [m.strip() for m in args.embedders.split(",") if m.strip()]
            summary["embedders_vector_only"] = compare_embedders(
                conn, questions, models, settings.model_cache_dir
            )
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"{stamp}-retrieval.summary.json"
    path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

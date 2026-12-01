"""Hybrid passage search with reranking (design.md 8.3: ``search_text``).

1. Embed each query.
2. For each query, one fixed SQL template ranks the entity's passages by keywords and by
   vector distance and fuses the two lists with reciprocal rank fusion
   (``store.templates.text_search``).
3. The pools are merged (first appearance wins), and a cross-encoder reranker re-scores them
   against ``rerank_query``; the best ``top_k`` are returned.

Why several queries: a small agent model often rewrites "Why did Nike's revenue change in fiscal
2024?" into a vague "reasons revenue changed". The agent passes the user's own question as an
extra query and as the rerank query, so retrieval can't drift from what was actually asked.

Plain module: no LangChain or LangGraph.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace

import psycopg

from verified_rag.store.db import QueryLimits
from verified_rag.store.templates import ChunkRow, SearchMode, TextSearchParams, text_search
from verified_rag.text.models import Embedder, Reranker


@dataclass(frozen=True)
class SearchConfig:
    candidates: int = 20  # per retriever, per query
    rerank_pool: int = 20  # fused results per query passed to the reranker
    top_k: int = 4


def search_passages(
    conn: psycopg.Connection,
    embedder: Embedder,
    reranker: Reranker | None,
    *,
    pack_id: str,
    entity_id: int | None,
    query: str,
    fiscal_year: int | None,
    sections: list[str] | None,
    limits: QueryLimits,
    config: SearchConfig = SearchConfig(),
    mode: SearchMode = "hybrid",
    extra_queries: Sequence[str] = (),
    rerank_query: str | None = None,
) -> list[ChunkRow]:
    queries = list(dict.fromkeys(q.strip() for q in [query, *extra_queries] if len(q.strip()) >= 2))
    pool: dict[int, ChunkRow] = {}
    for q in queries:
        params = TextSearchParams(
            pack_id=pack_id,
            entity_id=entity_id,
            query=q,
            embedding=embedder.embed_query(q),
            fiscal_year=fiscal_year,
            sections=sections,
            mode=mode,
            candidates=config.candidates,
            limit=config.rerank_pool if reranker is not None else config.top_k,
        )
        for row in text_search(conn, params, limits):
            pool.setdefault(row.chunk_id, row)
    rows = list(pool.values())
    if reranker is None or not rows:
        return rows[: config.top_k]
    target = rerank_query or query
    scores = reranker.score(target, [f"{r.context_header}\n{r.text}" for r in rows])
    ranked = sorted(zip(scores, rows, strict=True), key=lambda p: (-p[0], p[1].chunk_id))
    return [replace(row, score=score) for score, row in ranked[: config.top_k]]

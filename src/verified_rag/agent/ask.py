# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# LangGraph's generics are loose under strict mode; the correctness modules stay fully strict.
"""Answer one question end to end. The single entry point for the CLI, evals, and later the API."""

import time
from collections.abc import Callable, Mapping
from typing import Any
from uuid import uuid4

import httpx
import psycopg
from langchain_core.language_models import BaseChatModel

from verified_rag.agent.graph import AgentDeps, Outcome, build_graph
from verified_rag.agent.judge import ModelSupportJudge
from verified_rag.agent.models import ModelConfigError, build_chat_model
from verified_rag.agent.prompts import system_prompt
from verified_rag.agent.tools import AgentTools, TextTools
from verified_rag.config import Settings
from verified_rag.packs.interface import SectionSpec
from verified_rag.packs.loader import load_pack
from verified_rag.store.db import QueryLimits, connect
from verified_rag.text.models import Embedder, FastEmbedder, FastReranker, Reranker
from verified_rag.text.search import SearchConfig
from verified_rag.verify.evidence import load_evidence
from verified_rag.verify.verifier import AnyEvidence, SupportJudge


def text_tools(settings: Settings, sections: tuple[SectionSpec, ...]) -> TextTools:
    def load() -> tuple[Embedder, Reranker | None]:
        cache = settings.model_cache_dir
        return FastEmbedder(settings.embedding_model, cache), FastReranker(
            settings.reranker_model, cache
        )

    return TextTools(
        sections=sections,
        load_models=load,
        config=SearchConfig(
            candidates=settings.search_candidates,
            rerank_pool=settings.search_rerank_pool,
            top_k=settings.search_top_k,
        ),
    )


def ask(
    question: str,
    settings: Settings,
    pack_id: str = "finance",
    model: BaseChatModel | None = None,
    conn: psycopg.Connection | None = None,
    progress: Callable[[str], None] | None = None,
    text: TextTools | None = None,
    judge: SupportJudge | None = None,
) -> Outcome:
    """Answer ``question`` with a verified answer or a refusal. Never raises for model failures."""
    started = time.monotonic()
    pack = load_pack(pack_id, settings.packs_dir)
    limits = QueryLimits(settings.query_timeout_ms, settings.query_max_rows)
    try:
        chat = model or build_chat_model(settings)
    except ModelConfigError as exc:
        return Outcome(status="refused", refusal_reason=str(exc))

    own_conn = conn is None
    db = conn or connect(settings.database_url)
    try:

        def evidence(refs: list[str]) -> Mapping[str, AnyEvidence]:
            return load_evidence(db, refs, limits)

        text_path = text
        if text_path is None and pack.spec.text is not None:
            text_path = text_tools(settings, pack.spec.text.sections)

        deps = AgentDeps(
            model=chat,
            tools=AgentTools(
                db, pack.spec.id, limits, request_id=None, text=text_path, question=question
            ),
            system_prompt=system_prompt(pack.spec.display_name, pack.prompt),
            load_evidence=evidence,
            max_model_calls=settings.agent_max_model_calls,
            timeout_s=settings.agent_timeout_s,
            max_cost_usd=settings.agent_max_cost_usd,
            max_retries=settings.agent_max_retries,
            input_usd_per_mtok=settings.llm_input_usd_per_mtok,
            output_usd_per_mtok=settings.llm_output_usd_per_mtok,
            progress=progress,
            judge=judge or (ModelSupportJudge(chat) if settings.verify_text_judge else None),
        )
        graph = build_graph(deps)
        config: Any = {
            "recursion_limit": settings.agent_max_model_calls * 4 + 10,
            "run_name": "vrag-ask",
            "metadata": {"question_id": str(uuid4()), "model": settings.llm_model},
        }
        try:
            final = graph.invoke({"question": question}, config=config)
        except (httpx.HTTPError, ConnectionError, OSError) as exc:
            return Outcome(
                status="refused",
                refusal_reason=f"the answer model is unavailable ({exc.__class__.__name__})",
                elapsed_s=time.monotonic() - started,
            )
        outcome = final.get("outcome")
        if not isinstance(outcome, Outcome):
            return Outcome(status="refused", refusal_reason="no verified answer")
        return outcome
    finally:
        if own_conn:
            db.close()

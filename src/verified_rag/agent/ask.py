# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# LangGraph's generics are loose under strict mode; the correctness modules stay fully strict.
"""Answer one question end to end. The single entry point for the CLI, evals, and later the API."""

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
from langchain_core.language_models import BaseChatModel

from verified_rag.agent.graph import AgentDeps, Outcome, build_graph
from verified_rag.agent.judge import ModelSupportJudge
from verified_rag.agent.models import ModelConfigError, build_chat_model
from verified_rag.agent.prompts import system_prompt
from verified_rag.agent.tools import AgentTools, TextTools, ToolRunner
from verified_rag.config import Settings
from verified_rag.packs.interface import MetricSpec, SectionSpec
from verified_rag.packs.loader import load_pack
from verified_rag.store.db import QueryLimits, connect
from verified_rag.text.models import Embedder, FastEmbedder, FastReranker, Reranker
from verified_rag.text.search import SearchConfig
from verified_rag.verify.evidence import load_evidence
from verified_rag.verify.verifier import AnyEvidence, MetricRule, SupportJudge

EvidenceLoader = Callable[[list[str]], Mapping[str, AnyEvidence]]


@dataclass
class AskHooks:
    """Wrap the data side of one request, e.g. to record or replay it in evals."""

    wrap_tools: Callable[[ToolRunner], ToolRunner] | None = None
    wrap_evidence: Callable[[EvidenceLoader], EvidenceLoader] | None = None


def metric_rules(metrics: tuple[MetricSpec, ...]) -> tuple[MetricRule, ...]:
    return tuple(
        MetricRule(
            name=m.name,
            aliases=m.aliases,
            requires=tuple(frozenset(option) for option in m.requires),
            percent_only=m.kind == "percent",
        )
        for m in metrics
    )


def metric_hints(metrics: tuple[MetricSpec, ...]) -> str:
    return "\n".join(f"- {m.aliases[0]} = {m.formula}" for m in metrics if m.formula)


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
    hooks: AskHooks | None = None,
    request_id: UUID | None = None,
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

        runner: ToolRunner = AgentTools(
            db, pack.spec.id, limits, request_id=request_id, text=text_path, question=question
        )
        loader: EvidenceLoader = evidence
        if hooks is not None and hooks.wrap_tools is not None:
            runner = hooks.wrap_tools(runner)
        if hooks is not None and hooks.wrap_evidence is not None:
            loader = hooks.wrap_evidence(loader)

        deps = AgentDeps(
            model=chat,
            tools=runner,
            system_prompt=system_prompt(
                pack.spec.display_name, pack.prompt, metric_hints(pack.spec.metrics)
            ),
            load_evidence=loader,
            max_model_calls=settings.agent_max_model_calls,
            timeout_s=settings.agent_timeout_s,
            max_cost_usd=settings.agent_max_cost_usd,
            max_retries=settings.agent_max_retries,
            input_usd_per_mtok=settings.llm_input_usd_per_mtok,
            output_usd_per_mtok=settings.llm_output_usd_per_mtok,
            progress=progress,
            judge=judge or (ModelSupportJudge(chat) if settings.verify_text_judge else None),
            metrics=metric_rules(pack.spec.metrics),
            min_confidence=settings.agent_min_confidence,
            min_confidence_textual=settings.agent_min_confidence_textual,
        )
        graph = build_graph(deps)
        config: Any = {
            "recursion_limit": settings.agent_max_model_calls * 4 + 10,
            "run_name": "vrag-ask",
            "metadata": {
                "question_id": str(request_id or uuid4()),
                "model": settings.llm_model,
            },
        }
        try:
            final = graph.invoke({"question": question}, config=config)
        except (httpx.HTTPError, ConnectionError, OSError) as exc:
            return Outcome(
                status="refused",
                refusal_reason=f"the answer model is unavailable ({exc.__class__.__name__})",
                elapsed_s=time.monotonic() - started,
            )
        except psycopg.Error as exc:  # never crash on the data side: refuse instead
            return Outcome(
                status="refused",
                refusal_reason=f"the database is unavailable ({exc.__class__.__name__})",
                elapsed_s=time.monotonic() - started,
            )
        outcome = final.get("outcome")
        if not isinstance(outcome, Outcome):
            return Outcome(status="refused", refusal_reason="no verified answer")
        return outcome
    finally:
        if own_conn:
            db.close()

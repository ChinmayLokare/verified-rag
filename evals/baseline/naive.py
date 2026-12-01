# pyright: reportUnknownMemberType=false
# LangChain's chat-model interface is loosely typed.
"""The naive RAG baseline (design.md 11): chunk, embed, top-k, generate. Nothing else.

Same corpus, same embedding model, same answer model as VerifiedRAG, but:
- no tools, no facts table, no calculator: only the k passages most similar to the question,
  searched across every company (vector search, no keyword side, no reranker);
- no guard, no routing, no verifier, no refusal path beyond what the model writes itself.

It exists so improvements are measured, not asserted: the same questions and the same grading
run against both systems. Its "refusals" are answers that say the context doesn't contain the
answer (a simple phrase check, below); everything else counts as answered.
"""

import re
import time

import psycopg
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from verified_rag.agent.graph import Outcome
from verified_rag.store.db import QueryLimits
from verified_rag.text.models import Embedder
from verified_rag.text.search import SearchConfig, search_passages

TOP_K = 5
_SYSTEM = (
    "Answer the question using the context passages from company filings. Be concise. If the"
    " context does not contain the answer, say you don't know."
)
_DONT_KNOW = re.compile(
    r"\b(i don'?t know|do not know|not (contain|provide|mention|include)|no information"
    r"|cannot (be )?(determine|answer|find))",
    re.IGNORECASE,
)


def naive_answer(
    question: str,
    *,
    conn: psycopg.Connection,
    chat: BaseChatModel,
    embedder: Embedder,
    pack_id: str,
    limits: QueryLimits,
    k: int = TOP_K,
) -> Outcome:
    started = time.monotonic()
    rows = search_passages(
        conn,
        embedder,
        None,
        pack_id=pack_id,
        entity_id=None,
        query=question,
        fiscal_year=None,
        sections=None,
        limits=limits,
        config=SearchConfig(candidates=k, rerank_pool=k, top_k=k),
        mode="vector",
    )
    context = "\n\n".join(f"[{i}] {r.context_header}\n{r.text}" for i, r in enumerate(rows, 1))
    reply = chat.invoke(
        [
            SystemMessage(_SYSTEM),
            HumanMessage(f"CONTEXT:\n{context}\n\nQUESTION: {question}"),
        ]
    )
    text = reply.content if isinstance(reply.content, str) else str(reply.content)
    elapsed = time.monotonic() - started
    if _DONT_KNOW.search(text):
        return Outcome(
            status="refused", refusal_reason=text[:500], model_calls=1, elapsed_s=elapsed
        )
    return Outcome(status="answered", answer_text=text, model_calls=1, elapsed_s=elapsed)

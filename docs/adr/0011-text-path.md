# ADR-11: Text path on local CPU models, hybrid search in Postgres, quote-checked claims

**Status:** Accepted (M3)

## Context

M3 answers "why" and "how" questions from filing text, and must keep the project's rules: nothing unverified, no per-call cost (ADR-7), domain knowledge in the pack, retrieved text treated as untrusted. The design (sections 7 and 8.5) names Docling for layout, an open embedding model chosen after a small eval, hybrid search with a reranker, and a small model to check textual claims, with code confirming its quotes.

The development machine has a GTX 1650 (4 GB VRAM) already used by the answer model, and 8 GB RAM.

## Decision

**Parsing: the standard library's HTML parser, not Docling.** 10-K primary documents are XHTML with inline XBRL. Block boundaries, tables and hidden XBRL headers are all in the markup, so no layout model is needed (ADR-3: structured sources first). It parses a 2.6 MB Nike 10-K in about 0.4 s with no new dependency. Rules: drop `ix:header`, `display:none`, scripts and styles; merge SEC table cells (`$`, `)`, `%` in their own cells); one-row tables are layout and become text.

**Sections come from the pack.** `packs/finance/pack.yaml` lists 10-K Items with heading regexes, titles, aliases the agent may use ("md&a", "risk factors"), and two switches: `index` (Items 10-14 are usually incorporated by reference, so skipped) and `tables` (Item 8's financial statement tables are skipped because those figures are already exact in `facts`; Item 8's notes are kept). Headings inside tables are ignored, which removes the table of contents, and sections only move forward, so a cross-reference can't jump back. The core has no finance knowledge.

**Chunks:** prose packed by paragraph up to 1,000 characters (split at sentences when needed, never across sections); each table its own markdown chunk, split by rows with the header repeated. Each chunk is embedded with a context header ("NIKE, Inc. | 10-K for fiscal 2024 (filed 2024-07-25) | Item 7. ...") so a passage still says whose numbers and which year.

**Models: fastembed (ONNX on CPU).** `BAAI/bge-small-en-v1.5` for embeddings (384 dimensions, which matches the `vector(384)` column from M0) and `Xenova/ms-marco-MiniLM-L-6-v2` as the cross-encoder reranker. No PyTorch, no GPU contention with the answer model, no API cost. Both are config (`EMBEDDING_MODEL`, `RERANKER_MODEL`); an embedder with the wrong dimension is rejected at load.

**Search: one fixed SQL template.** Keyword ranks (Postgres full-text, the question's words OR'ed, `ts_rank_cd`) and vector ranks (exact cosine distance over one company's chunks) are fused with reciprocal rank fusion (k = 60) in the same query. The reranker re-scores the top 20 and the tool returns 4. It runs through the read-only role on the new `v_chunks` view, like every other template. The vector side deliberately avoids the HNSW index ("+ 0" in the ORDER BY): pgvector filters after the index's top-k, which can return too few rows for one company, and one company's ~1,500 chunks are cheap to scan exactly.

**Textual claims: code checks first, then a support judge, then code again.**
- A textual claim cites `chunk_` refs returned in this request. A `quote` from the answer model is optional; if given, it must appear word for word in a cited passage (ignoring case, spacing and quote-mark style; at least 4 words; no "..."). The 3B model pasted whole passages when asked for quotes, so the quote moved to the judge, which is where design.md 8.5 puts it.
- **Textual claims may not state amounts** (user decision, 2026-11-28: keep the rule). Figures still come only from `facts` through numeric claims. Years must be years of the passage. This blocked a real wrong claim: the model wrote "Nike's revenue increased by 1% in fiscal 2024" from a passage about *currency-neutral* growth; reported growth was 0.28% (`calc_6`).
- **Code grounding before the judge:** every proper noun in the claim (capitalized, not sentence-initial, possessive stripped) must appear in the passage or the company's names, and at least 60% of the claim's content words must appear in it. Answer-level: every proper noun in `answer_text` must appear in a verified passage or the company's names. Added after the text eval found a false-premise answer (below).
- The judge (the answer model, with the passage fenced as data) labels support and must quote the passage; code checks that quote is verbatim and at least 4 words. Only `supported` passes by default (`partial` is configurable). Up to 3 cited passages are tried per claim. If the judge fails, the verifier can't run, so the answer is refused.

**Routing in code.** The guard classifies each question with plain English cue words (no domain terms) as *figure*, *reason* or *mixed*. Reason questions are offered only `search_text` and `submit_answer`; figure questions exactly the M2 tools; mixed all of them. Prompt wording alone kept flipping the 3B model between tools.

**Search uses the user's question too.** The tool searches with the model's query and the user's own question, merges the pools, and reranks against the user's question. A year filter is kept only if the user's question names that year (the model invented "fiscal 2022" for a question naming none, and found nothing).

**Scope:** the three most recent 10-Ks per company (30 filings, about 13,500 chunks). Text ingestion is tracked per document in `document_texts` (raw-HTML hash, parser version, embedding model), separate from the facts path, and is skipped when nothing changed.

## Consequences

- Zero per-call cost and no new services. Full ingestion is a one-time CPU job of about 30 minutes; re-runs skip unchanged filings.
- Sections follow each filing's own headings. PepsiCo, for example, puts market risk inside Item 7 and its statements under Item 15, so its Item 7A and Item 8 hold one chunk each. Searches filtered by section inherit that.
- The judge is the same 3B model as the answer model. A small judge is noisy, which shows up as refusals (safe), not wrong answers, because the quote check runs first and is exact.
- The verifier proves the quote is real and the claim is supported by it, not that it was the most relevant passage (design.md 8.5 limitation). The retrieval eval measures relevance separately.
- Not built yet: the prompt-injection classifier at ingestion (M6); `injection_flagged` stays false. Retrieved text is labeled as data in every prompt.

## Results

All from runs recorded in `evals/results/` (2026-11-28/29), local models only.

**Retrieval** (`evals/harness/retrieval.py`, 100 template questions over 10 companies' latest 10-K; a hit means a top passage is from an expected section):

| Retriever | hit@1 | hit@4 | MRR@10 | ms/query |
|---|---|---|---|---|
| Keyword | 0.49 | 0.84 | 0.66 | 26 |
| Vector | 0.87 | 0.98 | 0.92 | 21 |
| Hybrid (RRF) | 0.77 | 0.98 | 0.87 | 26 |
| Hybrid + rerank | 0.86 | 0.99 | 0.92 | 2,360 |

Keyword-only fails "properties" questions (0.3 hit@4), vector-only fails "internal controls" (0.8); hybrid plus rerank is ≥ 0.9 on every template. The labels are section-level, which is coarse.

**Embedding model** (vector only, same 4,298 chunks): `bge-small-en-v1.5` 0.98 hit@4 / 0.92 MRR, `all-MiniLM-L6-v2` 0.97 / 0.91, `snowflake-arctic-embed-s` 0.96 / 0.89. Keep `bge-small` (design.md open question 3).

**Agent, "why" questions** (`evals/harness/text_run.py`, 8 answerable plus 2 false-premise, seed 7, `qwen2.5:3b`):

| | First run | Final (grounding + year fix, idle machine) |
|---|---|---|
| Wrong answers | 1 (false premise accepted) | **0** |
| False-premise questions refused | 1 / 2 | **2 / 2** |
| Answered | 2 / 8 | 3 / 8 |

**M2 regression** (figure questions, same seed): wrong-answer rate 0%, coverage 81% (13/16, up from 75%), refusals 4/4.

Coverage of "why" questions is limited by the 3B answer model (refusals, and numbers written into reason claims, which the rule blocks). A stronger model is the lever; it's evaluated in M4 against this baseline.

# VerifiedRAG

[![CI](https://github.com/ChinmayLokare/verified-rag/actions/workflows/ci.yml/badge.svg)](https://github.com/ChinmayLokare/verified-rag/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![LangGraph](https://img.shields.io/badge/agent-LangGraph-1C3C3C)
![Postgres + pgvector](https://img.shields.io/badge/db-Postgres%2017%20%2B%20pgvector-336791)

**An agentic RAG system that refuses to guess.** It answers questions over SEC filings (10-K, 10-Q): exact figures from structured XBRL data, and "why" questions from the filing text. Every number is traced to its source filing, and every claim is checked by code against the passage it cites, before it is returned. If the system can't verify an answer, it refuses and shows the evidence it found.

**Live demo:** [chinmaylokare.github.io/verified-rag](https://chinmaylokare.github.io/verified-rag/). Sign-in is invite-only; ask me for an account.

> **The first question after a quiet period is slow (about two minutes).** The API runs on AWS Lambda, which scales to zero to stay inside a $10-a-month budget. A fresh instance has to load three local models (embeddings, reranker, prompt-injection classifier) before it answers. After that, answers take a few seconds while the instance stays warm. The deployed answer model is Claude Haiku; its eval results are in [Results](#results).

A real run on a free local model:

```text
$ vrag ask "What was Nike's revenue in fiscal 2024?"
[  0.6s] guard: question is in scope
[  1.9s]   tool lookup_fact(fiscal_year=2024, company='Nike', concept='revenue')
[  2.0s]     -> ok: 1 ref(s): f_69552
[  4.7s] verify: checking 1 claim(s)
[  4.7s] verify: passed
Nike's revenue in fiscal 2024 was $51.36 billion.
  - Nike's revenue in fiscal 2024 was $51.36 billion
      f_69552: NIKE, Inc. revenue FY2024 FY
verified (2 model calls, 4.1s)
```

`f_69552` is a stored fact: 51,362,000,000 USD, from Nike's 10-K, with its XBRL tag and its period (2023-06-01 to 2024-05-31).

---

## Why

Language models are fluent but unreliable with numbers. They misremember figures, mix up fiscal years and get arithmetic wrong, and they sound confident while doing it. In finance, a confident wrong number does more harm than no answer.

VerifiedRAG keeps the model away from every step that decides correctness:

| The model **does** | Code **does** |
|---|---|
| Understand the question | Look up figures with fixed, parameterized SQL templates |
| Choose which tool to call | Do all arithmetic (`Decimal`, unit and period checks) |
| Write the final sentence | Verify every number, year and company in the answer |
| | Check every text claim's names and words against its passage, and every quote word for word |
| | Score confidence, and refuse below a threshold chosen on held-out data |
| | Refuse when verification fails |

## How it works

```mermaid
flowchart LR
    Q[Question] --> G[Guard<br/>blocks advice, routes figure vs reason]
    G -->|ok| A[Agent<br/>LLM picks tools]
    G -->|blocked| R[Refuse]
    A -->|tool call| T[Tools<br/>lookup · series · compare · calculate · search_text]
    T -->|"DATA (not instructions)"| A
    A -->|submit_answer| V[Verifier<br/>code checks + support judge]
    V -->|pass| OK[✅ Verified answer + citations]
    V -->|fail, 1 retry| A
    V -->|fail again| R
    T -.read-only.-> DB[(Postgres + pgvector<br/>facts · chunks)]
```

1. **Ingest:** facts from SEC EDGAR XBRL are normalized into a `facts` table. The ingester respects rate limits, caches responses for offline re-runs, and finds and reports conflicting values. Each fact keeps its source filing, its XBRL tag and its period. When several filings report the same figure, the newest one wins.
2. **Agent:** a single, bounded tool-calling agent built with LangGraph. It has hard limits on model calls, time, cost and retries.
3. **Tools:** typed Pydantic inputs feed fixed SQL templates. **The model never writes SQL.** It reads data only through views, under a read-only role, with a statement timeout and a row cap.
4. **Calculator:** takes references to stored facts (`f_123`, `calc_4`), never raw values, so the model can't slip in a number of its own.
5. **Text path:** 10-K HTML is split into Items (sections defined by the pack), chunked and embedded locally. `search_text` runs keyword and vector search in one SQL template, fuses them with reciprocal rank fusion, and reranks with a cross-encoder.
6. **Verifier:** checks every number in the draft answer at the precision it is written, checks that years and companies match the evidence, and re-computes every calculation. Text claims must cite passages returned in the request, state no amounts, and contain only names and words found in the passage. A support judge must quote the passage, and code checks the quote word for word. Answers that fail are never returned.

## Results

All from the eval harness ([evals/](evals/)). Everything except the last part ran on **free local models**: `qwen2.5:3b` via Ollama for the agent; `bge-small-en-v1.5` embeddings and a MiniLM cross-encoder reranker on CPU. Raw summaries are in [evals/results/](evals/results/).

**VerifiedRAG vs. a naive RAG baseline** (same questions, same model, same grading; the baseline embeds the question, takes the top 5 passages and answers from them, with no tools or verifier):

| Question set | VerifiedRAG: correct / wrong / answered | Naive RAG: correct / wrong / answered |
|---|---|---|
| Golden (21 hand-written hard cases) | 9 / **0** / 10, trick questions refused 5/5 | 4 / 3 / 10, refused 2/5 |
| Smoke (20 generated from the data) | 13 / **0** / 13, refusals 4/4 | 2 / 6 / 8, refusals 3/4 |
| [FinanceBench](https://huggingface.co/datasets/PatronusAI/financebench) (39 10-K questions on our companies) | 4 / **1** / 5 | 1 / 12 / 13 |
| **Wrong-answer rate, all answered** | **3.6% (1 of 28)** | **68% (21 of 31)** |

Both systems answer about as often (28 vs 31 of the same 71 answerable questions); VerifiedRAG is right when it answers. Its one wrong FinanceBench answer reports income growth as a "margin change": a real number with the wrong meaning ([ADR-12](docs/adr/0012-eval-harness-and-replay-gate.md)). FinanceBench also found four other ways a verified answer could be wrong, each now blocked by a code check. Coverage is low on hard questions because the 3B model often can't produce a verifiable answer, and the system refuses instead of guessing. These are small sets; counts are shown alongside rates.

**Calibration** (139 generated questions; threshold chosen 2-fold on held-out halves, [ADR-13](docs/adr/0013-confidence-and-metric-rules.md)): every verified answer gets a confidence score. The threshold **0.95** keeps 65 of 66 verified answers and removes the only wrong one (wrong-answer rate 1.5% → 0%). On other sets it cost a few correct answers (smoke 1, FinanceBench 2). Metric definitions in the finance pack (operating margin = operating income ÷ revenue, …) now block a real number presented as the wrong metric, the one wrong FinanceBench answer from M4.

**Retrieval** (100 template questions over 10 companies; a hit means a top passage is from the right 10-K section): hybrid search plus reranker reaches **0.99 hit@4** (keyword only 0.84, vector only 0.98).

**Claude Haiku 5.5, the deployed model** (a paid run on 2026-12-17; the same question sets, the same verifier, Haiku also grading; about $0.37 in total, roughly $0.001 a question):

| Question set | Haiku: correct / wrong / answered | `qwen2.5:3b` after M5 |
|---|---|---|
| Golden (21) | 14 / **0** / 14, trick questions refused 5/5 | 9 / 0 / 9 |
| Smoke (20) | 10 / **0** / 10, refusals 4/4 | 10 / 0 / 10 |
| Text, "why" questions (10) | 5 / **0** / 5, refusals 2/2 | 2 / 0 / 2 |
| FinanceBench (39) | 8 / **0** / 8 | 1 / 0 / 1 |

Haiku answers more of the hard questions, and still none wrong. These four sets ran at the 0.95 threshold chosen for qwen. Calibrating on Haiku itself (the same 139 questions, 2-fold): it verified 113 answers, 112 correct. The one counted wrong is a trick question, "Why did Nike's revenue *triple* in fiscal 2025?"; Haiku didn't refuse but corrected the premise with verified figures (revenue fell from $51.36 billion to $46.31 billion), and the set expects a refusal. Its wrong-answer rate at threshold 0 is 0.9%, under the 2% target, so the calibrated threshold for Haiku is **0.0**. At 0.95 it would have dropped 20 correct answers. Production runs at 0.0; local development on qwen keeps 0.95.

## Engineering practices

- **Safety by design:** bound SQL parameters only, least-privilege database role, retrieved text labeled as untrusted content (a prompt-injection boundary), no secrets in the repo.
- **Testing:** 286 tests, including integration tests against a real Postgres. Agent tests run on a scripted fake model, so the suite is deterministic and makes no paid API calls.
- **Evals in CI, for free:** a record-and-replay harness stores every model reply and tool result from a local run; CI replays them through the real agent and verifier code (about 9 s, no model, no cost) and fails if answers get worse. A test proves the gate catches a deliberately broken verifier.
- **Red-team suite in CI:** a scripted *compromised* model tries prompt injection, SQL and code in tool arguments, and figures from memory; every case is blocked by a code defense (OWASP LLM01/05/06/09).
- **CI:** Ruff lint and format checks, strict Pyright, and pytest against a Postgres service on every push to `main` and every pull request.
- **Docs:** a [design doc](docs/design.md), [architecture decision records](docs/adr/), and a [code map](docs/code-map.md) whose diagrams are kept in sync with the code.
- **Production hardening:** Cognito access tokens verified in the app (signature, issuer, expiry, token type, client); per-user rate limits and daily spend caps enforced in Postgres *before* any model call; questions and ingested passages screened by a local prompt-injection classifier; one structured log line per request with CloudWatch metrics and alarms; infrastructure in Terraform, secrets in SSM ([ADR-14](docs/adr/0014-production-on-lambda.md), [runbook](docs/runbook.md)).
- **Pluggable domains:** all finance knowledge (concepts, units, connector, prompt) lives in [packs/finance/](packs/finance/), not in the core code.

## Tech stack

Python 3.12 · LangGraph · LangChain · Ollama (local) / Claude Haiku (production) · fastembed (ONNX embeddings + reranker) · ONNX Runtime (DeBERTa prompt-injection classifier) · PostgreSQL 17 + pgvector · FastAPI (SSE) · Pydantic · psycopg 3 · MCP Python SDK · React + Vite + TypeScript · AWS Lambda (container) · Cognito · SSM Parameter Store · CloudWatch · Terraform · Docker · pytest · Ruff · Pyright · GitHub Actions · uv

## Roadmap

| | Milestone | |
|---|---|---|
| ✅ | **M0** Skeleton | Tooling, schema, forward-only migrations, CI |
| ✅ | **M1** Facts path | SEC XBRL → normalized facts → query templates + calculator |
| ✅ | **M2** Agent + verifier | LangGraph agent, deterministic verifier, refusal path, eval harness |
| ✅ | **M3** Text path | 10-K text → sections → chunks; hybrid search + reranker; text claims checked against their passages |
| ✅ | **M4** Evals | FinanceBench, golden set, naive baseline, replay CI gate, red team |
| ✅ | **M5** Calibration | Confidence score, threshold chosen on held-out data, pack metric rules |
| ✅ | **M6** Production | FastAPI + SSE, Cognito auth, spend caps, injection classifier, MCP server, React UI, Lambda via Terraform, deployed |

## Quickstart

Requires Python 3.12, [uv](https://docs.astral.sh/uv/), Docker, and [Ollama](https://ollama.com/) for the agent.

```sh
cp .env.example .env          # set VRAG_FINANCE_SEC_USER_AGENT (SEC requires a contact)
docker compose up -d          # Postgres 17 + pgvector on localhost:5433
uv sync --all-extras
uv run vrag migrate
uv run pytest

uv run vrag ingest                                   # SEC EDGAR → facts
uv run vrag lookup NKE revenue --year 2024           # exact lookup, no AI
uv run vrag calc "(a - b) / b * 100" a=f_12 b=f_9    # calculator by reference
uv run vrag ingest-text                              # 10-K text → chunks + embeddings (CPU)
uv run vrag search NKE "why revenue changed" --year 2024   # hybrid search, no AI

ollama pull qwen2.5:3b
uv run vrag ask "What was Nike's revenue in fiscal 2024?"
uv run vrag ask "How exposed is Coca-Cola to changes in interest rates?"
uv run python -m evals.harness.eval --set golden --mode replay   # replayed eval, no model needed
uv run python -m evals.harness.eval --set golden --system naive  # the naive RAG baseline
uv run python -m evals.harness.retrieval             # retrieval eval (no model calls)
uv run python -m evals.harness.calibrate             # choose the confidence threshold (replayed, free)
```

Run the API, the web app and the MCP server locally (dev auth lets every request in as one user; it refuses to start on Lambda):

```sh
API_AUTH_MODE=dev API_CORS_ORIGINS='["http://localhost:5173"]' \
  uv run uvicorn --factory verified_rag.api.app:create_app --port 8000
cd web && npm install && npm run dev                 # http://localhost:5173 (copy web/.env.example to web/.env.local)
VRAG_API_URL=http://localhost:8000 VRAG_API_TOKEN=dev uv run vrag-mcp   # MCP over stdio: ask, get_fact, search_documents, get_source
```

Deployment (Lambda, Cognito, Neon) is step by step in the [runbook](docs/runbook.md).

## Project layout

```text
src/verified_rag/
  agent/     LangGraph graph, guard and routing, prompts, support judge, model setup
  verify/    verifier, number parsing, evidence loading (no framework imports)
  tools/     calculator and entity/concept resolvers
  store/     migrations, read-only access, SQL templates
  ingest/    normalization, fiscal-period logic, text ingestion
  text/      HTML parsing, sectioning, chunking, embeddings, hybrid search
  packs/     domain-pack interface and loader
  api/       FastAPI app, Cognito auth, input guard, SSM loader
  mcp/       MCP server (stdio) and its HTTP client of the API
  observability/  structured request logs (CloudWatch EMF)
packs/finance/   SEC connector, concepts, units, 10-K sections, prompt
evals/           question sets, runner, record/replay, grading, naive baseline
web/             React + Vite UI (answers, citations, live progress)
infra/           Terraform: Lambda, ECR, Cognito, SSM, alarms, budget
docs/            design, ADRs, code map, runbook
```

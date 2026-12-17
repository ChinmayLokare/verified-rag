# VerifiedRAG

Agentic RAG over documents that mix prose and structured data. Every number and claim in an answer is traced to its source, and the system refuses when it can't verify. The first domain pack is SEC filings (10-K, 10-Q).

**Read [docs/design.md](docs/design.md) before making design decisions.** It holds the architecture, schema, tools, verifier, threat model, eval plan, and milestone order (section 15).

## Non-negotiable rules

- **The model never does arithmetic or states figures from memory.** Numbers come from the `facts` table; math goes through the `calculate` tool, which takes fact or calc IDs, not values.
- **No model-written SQL.** The agent fills typed parameters into fixed templates in `src/verified_rag/store/`. Bind parameters; never format values into SQL strings.
- **Data access from the agent is read-only,** through views, with a timeout and a row limit.
- **Retrieved document text is untrusted input.** Keep it labeled as content in prompts, never as instructions.
- **Nothing is returned unverified.** If the verifier can't run, refuse.
- **Domain knowledge lives in `packs/<pack>/`.** Don't hard-code finance concepts in the core.
- **No secrets in the repo** (keys, tokens, SEC contact details). Use environment config locally and SSM Parameter Store in AWS.
- **Stay within the cost budget (under $10 a month, ADR-7 in the design doc).** Don't add always-on or per-call paid services (Aurora, Fargate, NAT gateways, managed guardrails, Secrets Manager) without updating that ADR. Tests and evals must not make paid model calls unless the run is explicitly a paid eval.
- **Don't commit dependencies or build artifacts.** Dependencies are declared in `pyproject.toml` and locked by `uv`.
- **No metric goes in the README unless it came from an eval run.**

## Conventions

- Python 3.12, `uv` for dependencies, Ruff for lint and format, Pyright for types, pytest for tests.
- Stack: FastAPI and Pydantic for the API, LangGraph for the agent graph, LangChain for model and tool interfaces, LangSmith for tracing and eval experiments, the MCP Python SDK for the MCP server.
- Keep `src/verified_rag/verify/`, the calculator, and the query templates free of LangChain and LangGraph imports. Graph nodes are thin wrappers around them.
- Pin LangChain and LangGraph versions; they change often.
- Model IDs, versions, and parameters live in config, not in code. Check the provider's current docs before adding sampling parameters; newer Claude models reject some of them.
- Every change to retrieval, prompts, or models runs the eval suite (`evals/`).
- Infrastructure changes go through Terraform in `infra/`. Nothing is created by hand in the AWS console.
- Record significant decisions as a short ADR in `docs/adr/`.
- **Keep [docs/code-map.md](docs/code-map.md) current. This is mandatory.** Any change that adds, renames, or removes a module, public function, class, or Protocol, changes dependencies between packages, adds a user-facing flow (CLI command, endpoint, graph path, pipeline), or changes the schema must update the matching diagram in the same change. A change is not done until the map matches the code. The checklist is at the bottom of that file.

- **Keep [interview/](interview/) current. This is mandatory.** One plain-language doc per milestone (`interview/M<n>-<name>.md`) for the user's interview prep. When a milestone is done, write its doc before committing; when any later change alters a milestone's behavior, update that doc too. **When the user asks a question about a past milestone, answer it and add the question and answer to that milestone's "Q&A log" section in the same turn.** Each doc follows the flow-friendly format in [interview/README.md](interview/README.md): levels with a goal and a check question, one running example (Nike's FY2024 revenue) with real values from the database (never from memory), a "Problems & fixes" section (symptom → cause → fix → result), interview Q&A, and diagrams where they help.

## Current status

M0 (skeleton), M1 (facts path), M2 (agent and verifier), M3 (text path, ADR-11), M4 (evals, ADR-12), and M5 (calibration, ADR-13) are done. M6 (production, ADR-14) is deployed (2026-12-16): Lambda in us-east-1, Neon Postgres, Claude Haiku, web app on GitHub Pages, sign-in invite-only. Cold starts take about 2 minutes (model loading), warm answers about 2 s; the user chose to accept the cold start rather than add a warm-up ping. The paid Haiku eval and recalibration ran on 2026-12-17 (37 correct, 0 wrong on the four sets; calibrated threshold 0.0, results in `evals/calibration.haiku.json`). Deploy as the IAM user `vrag-deployer` (keys in `.env` as `ACCESS_KEY`/`SECRET_ACCESS_KEY`), never root. Development runs on free local models (Ollama `qwen2.5:3b`, ADR-10; fastembed `bge-small` and a MiniLM reranker on CPU); production is set up for Claude Haiku 5.5. LangSmith tracing is not wired yet (needs a free key). Confidence thresholds: numeric answers 0.95 for local qwen and 0.0 for production Haiku (both calibrated; production sets `AGENT_MIN_CONFIDENCE` through `infra/variables.tf`), textual answers 0 (not calibrated yet; needs a "why" set with a trusted grader).

```sh
docker compose up -d          # Postgres 17 + pgvector on localhost:5433 (5432 is often taken by a native install)
uv sync --all-extras          # install dependencies incl. the Lambda-only `aws` extra (uv.lock is committed; CI uses --locked)
uv run vrag migrate           # apply migrations; `--status` to list them
uv run ruff check . && uv run ruff format --check . && uv run pyright
uv run pytest                 # integration tests skip if Postgres is unreachable

uv run vrag ingest [AAPL ...] [-v] [--offline]   # EDGAR -> facts; needs VRAG_FINANCE_SEC_USER_AGENT
uv run vrag lookup AAPL revenue --year 2024 [--period Q1]
uv run vrag series AAPL "net income" --from 2020 --to 2024
uv run vrag compare "operating income" --entities AAPL MSFT --from 2022 --to 2024
uv run vrag calc "(a - b) / b * 100" a=f_12 b=f_9
uv run vrag source f_12
uv run vrag resolve-entity "apple" ; uv run vrag resolve-concept "sales"
uv run vrag ingest-text [NKE ...] [--offline] [--dry-run]   # 10-K text -> chunks + embeddings (after ingest)
uv run vrag search NKE "why revenue changed" --year 2024 [--section "md&a"] [--mode hybrid|keyword|vector]
uv run vrag source chunk_123                                 # a passage and its filing
uv run vrag ask "What was Apple's revenue in fiscal 2024?"   # agent + verifier; needs Ollama
uv run vrag scan-injection [--rescan] [--limit N]            # score passages with the injection classifier (M6)
API_AUTH_MODE=dev uv run uvicorn --factory verified_rag.api.app:create_app --port 8000   # the API locally
cd web && npm run dev                                        # the web UI on :5173 (VITE_API_URL in web/.env.local)
uv run vrag login --username USER ; uv run vrag-mcp          # Cognito sign-in, then the MCP server (stdio) against VRAG_API_URL
terraform -chdir=infra plan                                  # read-only; `apply` only with the user's approval (docs/runbook.md)
uv run python -m evals.harness.eval --set golden|smoke|text|financebench [--mode live|record|replay] [--system naive] [--scope ours|all-10k] [--paid]
uv run python -m evals.harness.financebench         # ingest the older 10-K text FinanceBench needs
uv run python -m evals.harness.retrieval [--embedders A,B]   # M3 retrieval eval, no model calls
uv run python -m evals.harness.calibrate          # M5: choose the confidence threshold (2-fold, replayed)
uv run python -m evals.harness.run ; uv run python -m evals.harness.text_run   # the M2/M3 scripts (older; eval.py supersedes them)
```

- On this Windows machine `uv` may not be on PATH; use `python -m uv ...` with no venv active.
- `vrag ask` needs the Ollama server (`ollama serve`, or the Ollama app) and the model pulled: `ollama pull qwen2.5:3b`. Ollama answers on 127.0.0.1, not `localhost`.
- Agent code (`agent/`) wraps LangGraph; `verify/`, `tools/`, and `store/` must stay free of LangChain/LangGraph imports. Tests use a scripted fake model (`tests/test_agent_graph.py`), never a real one.
- If a command can't reach the database, Docker Desktop is probably not running (common after a reboot): start it, then `docker compose up -d`. Connections time out after 5 s.
- Bump `NORMALIZER_VERSION` (core) or the pack's `parser_version` when normalization output changes, so `vrag ingest --offline` rewrites every document.
- The user has ADHD: explain and report in small, goal-first chunks with a runnable check after each.
- Config comes from the environment or `.env` (copy `.env.example`): `DATABASE_URL`, `PACKS_DIR`, `RAW_DIR`, `QUERY_TIMEOUT_MS`, `QUERY_MAX_ROWS`. Packs read their own settings (finance: `VRAG_FINANCE_*`).
- Raw downloads are cached in `data/raw/<pack>/` (gitignored). `--offline` re-runs from the cache.
- CLI exit codes: 0 ok, 1 error, 2 refused (ambiguous entity/concept or no clean value).
- Tests use a synthetic company in `tests/fixtures/edgar/` (made-up numbers). Never put real figures from memory in fixtures or docs.
- Text path (M3, ADR-11): embeddings and reranking run on CPU through fastembed (weights cached in `data/models/`, first use downloads them). Sections come from `text:` in `packs/finance/pack.yaml`. Bump `TEXT_PARSER_VERSION` (core, `ingest/text_pipeline.py`) or the pack's `text.parser_version` when parsing or chunking output changes.
- Textual claims cite `chunk_` passages returned in the request and may not state amounts (figures stay in numeric claims from `facts`; user decision). They pass a code grounding check (proper nouns and key words in the passage), then a support judge whose quote code checks word for word. Proper nouns in `answer_text` must appear in a verified passage. The agent's own `quote` is optional but must be verbatim if given.
- Evals (M4, ADR-12): `tests/test_eval_gate.py` replays `evals/replay/<set>.json` in CI (no model, no data). After any change to prompts, tool schemas, routing or what the model is sent, re-record locally (`--mode record`) and commit `evals/sets/*.jsonl` and `evals/replay/*`. FinanceBench is CC BY-NC: its files stay in `data/` (gitignored). The grader defaults to the answer model; `EVAL_GRADER_PROVIDER`/`EVAL_GRADER_MODEL` switch it (paid needs `--paid`).
- Confidence (M5, ADR-13): `verify/confidence.py` scores verified answers; `agent_min_confidence` (0.95) and `agent_min_confidence_textual` (0) come from `evals/calibration.json`. Re-run `evals.harness.calibrate` after recording `calib` whenever the model, prompts or retrieval change, and copy the threshold into config. Metric rules live in `packs/finance/metrics.yaml`.
- Migrations are forward-only numbered SQL files in `src/verified_rag/store/migrations/`. Never edit an applied one; add a new file (ADR-8, `docs/adr/0008-plain-sql-migrations.md`).
- New ADRs go in `docs/adr/`, continuing from ADR-7 in the design doc.
- Production (M6, ADR-14): routes in `api/app.py` stay thin (authenticate → limits → run → log); logic lives in `api/service.py` and `store/usage.py`. Every `ask` reserves its worst-case cost in Postgres before any model call; never add a model-calling path that skips `start_request`. Auth defaults to `cognito` (fails closed); `dev` refuses to start on Lambda. The MCP server is a client of the HTTP API, never of the database. Production secrets come from SSM via `SSM_PARAMETERS`; `infra/terraform.tfvars` and Terraform state are gitignored. On Claude, send no sampling parameters.
- Injection classifier (M6): passages are scored into `chunks.injection_score`; flagged ones are hidden from `v_chunks`. Never unflag a passage without the user's review. Run `vrag scan-injection --rescan` after changing the classifier model or threshold.
- `uv run` fails with "vrag.exe ... used by another process" while a `vrag` command is running; use `uv run --no-sync` for checks in the meantime.

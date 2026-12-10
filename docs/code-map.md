# Code map

How the code fits together: packages, classes, functions, and the calls between them. This file is updated in the same change as the code it describes (rule in [CLAUDE.md](../CLAUDE.md)). For *why* things are designed this way, see [design.md](design.md).

**Last updated:** M6 (production).

## Legend

The code is mixed: plain functions for logic, classes for data shapes and swappable interfaces. The diagrams show functions as members of a `<<module>>` box.

| Marker | Meaning |
|---|---|
| `<<module>>` | A Python module. Its "methods" are module-level functions |
| `<<dataclass>>`, `<<pydantic>>` | Data shapes |
| `<<protocol>>` | An interface that packs or providers implement (`typing.Protocol`) |
| `<<external>>` | A third-party class, shown only where our code depends on it |
| `<<pack>>` | Code in `packs/<pack>/`, loaded at runtime, not part of the core |
| `+name` / `-name` | Public / private (leading underscore) |
| `A --> B` | A calls or uses B |
| `A <\|-- B` | B subclasses A |
| `A ..\|> B` | A implements protocol B |
| `A ..> B : returns` | A produces B |
| Dashed grey box (package map) | Planned, not built yet |

## 1. Package map

Which packages exist and which depend on which. Solid boxes are built; dashed boxes are planned, with the milestone that builds them.

```mermaid
flowchart TD
    classDef built fill:#d6f5d6,stroke:#2e7d32,color:#111
    classDef planned fill:#f2f2f2,stroke:#999,stroke-dasharray:4 3,color:#666
    classDef ext fill:#e8eefc,stroke:#5470c6,color:#111

    cli["cli<br/>vrag command"]:::built
    config["config<br/>Settings"]:::built
    refs["refs<br/>f_12, calc_3, chunk_88"]:::built
    store["store<br/>migrate, db, templates"]:::built
    ingest["ingest<br/>periods, normalize, pipeline,<br/>text_pipeline"]:::built
    packs["packs<br/>interface, loader"]:::built
    tools["tools<br/>resolve, calculator, calculate"]:::built
    finance["packs/finance<br/>EDGAR connector, concepts,<br/>10-K sections, metrics"]:::built
    text["text<br/>html, chunk, models, search,<br/>injection"]:::built

    agent["agent<br/>graph, tools, guard, judge, ask"]:::built
    verify["verify<br/>numbers, verifier, evidence,<br/>confidence"]:::built
    evals["evals/harness<br/>sets, eval runner, replay,<br/>grading, FinanceBench"]:::built
    baseline["evals/baseline<br/>naive RAG"]:::built
    gate["tests/test_eval_gate<br/>CI replay gate"]:::built
    ollama[("Ollama (local model)")]:::ext
    claude[("Anthropic API<br/>Claude Haiku 5.5 (production)")]:::ext
    fastembed[("fastembed / ONNX<br/>embedder, reranker,<br/>injection classifier (local)")]:::ext
    obs["observability<br/>request log + EMF metrics (M6)"]:::built
    tracing["LangSmith tracing<br/>(pending key)"]:::planned
    api["api<br/>FastAPI app, auth, guard,<br/>service, aws"]:::built
    mcp["mcp<br/>MCP server, API client"]:::built
    web["web/<br/>React app (GitHub Pages)"]:::built
    infra["infra/<br/>Terraform: Lambda, Cognito,<br/>SSM, alarms, budget"]:::built
    cognito[("Amazon Cognito")]:::ext

    pg[("Postgres + pgvector")]:::ext
    edgar[("SEC EDGAR APIs")]:::ext

    cli --> config
    cli --> store
    cli --> ingest
    cli --> packs
    cli --> tools
    ingest --> packs
    packs -->|"loads at runtime"| finance
    finance --> edgar
    store --> pg
    ingest --> pg
    tools --> store
    tools --> refs
    store --> refs

    cli --> agent
    agent --> tools
    agent --> store
    agent --> verify
    agent --> ollama
    verify --> store
    verify --> tools
    evals --> agent
    evals --> verify
    evals --> text
    baseline --> text
    evals --> baseline
    gate --> evals
    ingest --> text
    text --> store
    text --> fastembed
    agent --> text
    cli --> text
    agent --> claude
    agent -.-> tracing
    api --> agent
    api --> store
    api --> text
    api --> obs
    api --> cognito
    mcp -->|"HTTP"| api
    web -->|"HTTP + SSE"| api
    web --> cognito
    ingest --> text
    cli --> mcp
    infra -.->|"deploys"| api
```

## 2. Classes and functions

Built code only. A planned component is added here when its code lands.

### 2a. Ingestion: packs, connector, normalization

```mermaid
classDiagram
    direction LR

    class loader {
        <<module>>
        +load_spec(pack_id, packs_dir) PackSpec
        +load_pack(pack_id, packs_dir) Pack
    }
    class Pack {
        <<dataclass>>
        +spec: PackSpec
        +root: Path
        +create_connector: ConnectorFactory
    }
    class PackSpec {
        <<pydantic>>
        +id: str
        +parser_version: str
        +document_types: tuple
        +entities: tuple~EntityConfig~
        +concepts: tuple~ConceptSpec~
        +units: dict
        +text: TextSpec or None
        +metrics: tuple~MetricSpec~
    }
    class MetricSpec {
        <<pydantic>>
        +name: str  e.g. operating_margin
        +aliases: tuple
        +requires: tuple  alternatives of concept sets
        +kind: percent or ratio
        +formula: str  prompt hint
    }
    class TextSpec {
        <<pydantic>>
        +parser_version: str
        +document_types: tuple
        +documents_per_entity: int
        +sections: tuple~SectionSpec~
        +noise: tuple  regexes
    }
    class SectionSpec {
        <<pydantic>>
        +name: str  e.g. item_7
        +title: str
        +heading: str  regex
        +aliases: tuple
        +index: bool
        +tables: bool
    }
    class TextConnector {
        <<protocol>>
        +fetch_document(TextDocumentRef) bytes
    }
    class ConceptSpec {
        <<pydantic>>
        +name: str
        +unit_kind: str
        +tags: tuple  priority order
        +aliases: tuple
    }
    class EntityConfig {
        <<pydantic>>
        +ref: str
        +aliases: tuple
    }
    class PackContext {
        <<dataclass>>
        +raw_dir: Path
        +document_types: frozenset
        +offline: bool
    }
    class Connector {
        <<protocol>>
        +fetch_entity(entity, wanted_tags) EntityBatch
    }
    class EntityBatch {
        <<pydantic>>
        +entity: EntityRecord
        +documents: tuple~DocumentRecord~
        +facts: tuple~SourceFact~
    }
    class SourceFact {
        <<pydantic>>
        +document_external_id: str
        +tag: str
        +unit: str
        +value: Decimal
        +period_start: date
        +period_end: date
        +reported_fiscal_year: int
    }
    class EdgarConnector {
        <<pack>>
        +fetch_entity(entity, wanted_tags) EntityBatch
        +fetch_document(doc) bytes  own filing folder only, cached
        -_get(url) bytes  rate limit + retry
        -_cached(relative, url) Any
        -_cik(ref) int
        -_submissions(cik)
        -_facts(companyfacts, wanted) list
        -_documents(...) list
    }
    class EdgarSettings {
        <<pack>>
        +sec_user_agent: str  from env only
        +requests_per_second: float
        +max_attempts: int
    }

    class periods {
        <<module>>
        +derive(start, end, fye) FiscalPeriod
        +fiscal_year_of(day, fye) int
    }
    class FiscalYearEnd {
        <<dataclass>>
        +month: int
        +day: int
        +parse(mmdd) FiscalYearEnd
        +anchor(year) date
    }
    class normalize {
        <<module>>
        +normalize(batch, spec) NormalizedEntity
        +tag_mappings(spec) dict
        +wanted_tags(spec) frozenset
        +parser_version(spec) str
        -_cross_check(fact, derived, doc, report)
        -_content_hash(doc, facts) str
    }
    class NormalizedEntity {
        <<dataclass>>
        +entity: EntityRecord
        +documents: tuple~NormalizedDocument~
        +report: NormalizeReport
    }
    class NormalizedDocument {
        <<dataclass>>
        +record: DocumentRecord
        +facts: tuple~NormalizedFact~
        +content_hash: str
    }
    class NormalizeReport {
        <<dataclass>>
        +conflicts: list
        +fiscal_year_mismatches: list
        +bad_unit: int
        +superseded: int
    }
    class pipeline {
        <<module>>
        +ingest(conn, pack, ctx, entities) IngestReport
        +sync_concepts(conn, spec) dict
        +write_entity(conn, spec, normalized, concept_ids, result)
        +mark_latest(conn, entity_id)
        -_write_document(...)  COPY facts
    }
    class IngestReport {
        <<dataclass>>
        +results: list~EntityResult~
        +ok: bool
    }

    loader ..> Pack : returns
    Pack *-- PackSpec
    PackSpec *-- ConceptSpec
    PackSpec *-- EntityConfig
    PackSpec *-- TextSpec
    PackSpec *-- MetricSpec
    TextSpec *-- SectionSpec
    EdgarConnector ..|> Connector
    EdgarConnector ..|> TextConnector
    EdgarConnector --> EdgarSettings
    EdgarConnector --> PackContext
    Connector ..> EntityBatch : returns
    EntityBatch *-- SourceFact
    pipeline --> loader : via Pack
    pipeline --> Connector : fetch_entity()
    pipeline --> normalize : normalize()
    normalize --> periods : derive()
    periods --> FiscalYearEnd
    normalize ..> NormalizedEntity : returns
    NormalizedEntity *-- NormalizedDocument
    NormalizedEntity *-- NormalizeReport
    pipeline ..> IngestReport : returns
```

### 2b. Query path: database access, templates, tools

Everything the agent will call in M2. `store/` and `tools/` have no LangChain or LangGraph imports.

```mermaid
classDiagram
    direction LR

    class db {
        <<module>>
        +connect(url) Connection  autocommit
        +read_only(conn, limits)  context manager
        +returned_id(row) int
    }
    class QueryLimits {
        <<dataclass>>
        +timeout_ms: int
        +max_rows: int
    }
    class templates {
        <<module>>
        +run_template(conn, params, limits) QueryResult
        +facts_by_id(conn, ids, limits) dict
        +calculations_by_id(conn, ids, limits) dict
        +list_entities(conn, pack_id, limits) list
        +list_concept_aliases(conn, pack_id, limits) list
        +text_search(conn, TextSearchParams, limits) list~ChunkRow~
        +chunks_by_id(conn, ids, limits) dict
    }
    class TextSearchParams {
        <<pydantic>>
        +entity_id or None  (None: naive baseline only)
        +query, embedding
        +fiscal_year, sections
        +mode: hybrid, keyword, vector
        keyword + vector ranks fused by RRF in SQL
    }
    class ChunkRow {
        <<dataclass>>
        +chunk_id: int
        +entity_name: str
        +fiscal_year: int
        +section, section_title
        +text: str
        +context_header: str
        +score: float
        +ref() str  chunk_N
    }
    class TemplateParams {
        <<pydantic>>
        discriminated on template
        LookupParams
        TimeSeriesParams
        CompareEntitiesParams
        BreakdownParams
        FactSourceParams
    }
    class QueryResult {
        <<dataclass>>
        +rows: list~FactRow~
        +truncated: bool
    }
    class FactRow {
        <<dataclass>>
        +fact_id: int
        +entity_name: str
        +concept_name: str
        +value: Decimal
        +unit: str
        +fiscal_year: int
        +fiscal_period: str
        +document_external_id: str
        +source_uri: str
        +ref() str
        +scaled_value() Decimal
    }
    class resolve {
        <<module>>
        +resolve_entity(conn, pack_id, name, limits) list~EntityCandidate~
        +resolve_concept(conn, pack_id, phrase, limits) list~ConceptCandidate~
        +unambiguous(candidates) candidate or None
        +normalize_text(text) str
    }
    class calculate {
        <<module>>
        +calculate(conn, expression, inputs, limits, request_id) CalcResult
        +load_operands(conn, inputs, limits) dict
    }
    class calculator {
        <<module>>
        +evaluate(expression, operands) Evaluated
        +parse_unit(unit) Dims
        +format_unit(dims) str
        -_Evaluator  ast whitelist
        -_check_inputs_matter()  every input must move the result
    }
    class Operand {
        <<dataclass>>
        +ref: str
        +value: Decimal
        +unit: str
        +period_type: str
    }
    class CalcResult {
        <<dataclass>>
        +calc_id: int
        +value: Decimal
        +unit: str
        +ref() str
    }
    class CalculationError {
        <<exception>>
    }
    class refs {
        <<module>>
        +parse_ref(text) Ref
        +fact_ref(id) str
        +calc_ref(id) str
        +chunk_ref(id) str
    }

    templates --> db : read_only()
    templates --> TextSearchParams
    templates ..> ChunkRow : returns
    ChunkRow --> refs : ref()
    db --> QueryLimits
    templates --> TemplateParams
    templates ..> QueryResult : returns
    QueryResult *-- FactRow
    FactRow --> refs : ref()
    resolve --> templates : list_entities(), list_concept_aliases()
    calculate --> refs : parse_ref()
    calculate --> templates : facts_by_id(), calculations_by_id()
    calculate --> calculator : evaluate()
    calculator --> Operand
    calculate ..> CalcResult : returns
    calculator ..> CalculationError : raises
```

### 2b+. Text path (M3): parse, chunk, embed, search

`text/` and `ingest/text_pipeline.py` have no LangChain or LangGraph imports. Finance knowledge (which sections a 10-K has, which to skip) comes from the pack's `TextSpec`.

```mermaid
classDiagram
    direction LR

    class html {
        <<module>>
        +parse_html(raw) list~Block~
        +decode_html(raw) str  declared, utf-8, cp1252
        +to_markdown(rows) str
        +clean(text) str
        -_BlockParser  stdlib HTMLParser
    }
    class Block {
        <<dataclass>>
        +kind: text or table
        +text: str
        +rows: tuple
    }
    class chunk {
        <<module>>
        +assign_sections(blocks, spec) list~SectionedBlock~
        +chunk_document(blocks, spec, table_prefix) list~ChunkDraft~
    }
    class ChunkDraft {
        <<dataclass>>
        +ordinal: int
        +section, section_title
        +table_id: str
        +text: str
    }
    class models {
        <<module>>
        EMBEDDING_DIM = 384
    }
    class Embedder {
        <<protocol>>
        +name
        +embed_documents(texts) list
        +embed_query(text) list
    }
    class Reranker {
        <<protocol>>
        +name
        +score(query, texts) list~float~
    }
    class FastEmbedder {
        bge-small-en-v1.5 via fastembed
    }
    class FastReranker {
        ms-marco-MiniLM-L-6-v2 cross-encoder
    }
    class search {
        <<module>>
        +search_passages(conn, embedder, reranker, ..., extra_queries, rerank_query) list~ChunkRow~
        one template run per query, pools merged, reranked once
    }
    class SearchConfig {
        <<dataclass>>
        +candidates: 20
        +rerank_pool: 20
        +top_k: 4
    }
    class text_pipeline {
        <<module>>
        +ingest_text(conn, pack, ctx, embedder, entities, progress, fiscal_years) TextIngestReport
        +context_header(row, fiscal_year, section_title) str
        +text_parser_version(spec) str
        -_one(...)  fetch, hash, skip if unchanged
        -_write(...)  one transaction, COPY chunks
    }
    class TextIngestReport {
        <<dataclass>>
        +results: list~DocumentTextResult~
        +ok: bool
    }

    html ..> Block : returns
    chunk --> html : Block
    chunk ..> ChunkDraft : returns
    chunk --> TextSpec : sections, noise
    FastEmbedder ..|> Embedder
    FastReranker ..|> Reranker
    search --> Embedder : embed_query()
    search --> templates : text_search()
    search --> Reranker : score()
    search --> SearchConfig
    text_pipeline --> TextConnector : fetch_document()
    text_pipeline --> html : parse_html()
    text_pipeline --> chunk : chunk_document()
    text_pipeline --> Embedder : embed_documents()
    text_pipeline ..> TextIngestReport : returns

    class templates {
        <<module>>
        see 2b
    }
    class TextSpec {
        <<pydantic>>
        see 2a
    }
    class TextConnector {
        <<protocol>>
        see 2a
    }
```

### 2c. Agent and verifier (M2, extended in M3)

Nodes in `graph.py` are thin; the guard, tools, verifier and evidence loader are plain modules. `verify/` has no LangChain or LangGraph imports.

```mermaid
classDiagram
    direction LR

    class ask {
        <<module>>
        +ask(question, settings, pack_id, model, conn, progress, text, judge, hooks) Outcome
        +text_tools(settings, sections) TextTools
        +metric_rules(metrics) tuple~MetricRule~
        +metric_hints(metrics) str  formulas for the prompt
    }
    class AskHooks {
        <<dataclass>>
        +wrap_tools(ToolRunner) ToolRunner
        +wrap_evidence(EvidenceLoader) EvidenceLoader
        evals record and replay through these
    }
    class ToolRunner {
        <<protocol>>
        +run(name, args) ToolOutcome
    }
    class judge {
        <<module>>
        ModelSupportJudge(model)  structured output
        __call__(claim, passage) SupportVerdict
    }
    class TextTools {
        <<dataclass>>
        +sections: tuple~SectionSpec~
        +load_models()  lazy: embedder, reranker
        +config: SearchConfig
        +section_names(phrase) list or None
    }
    class graph {
        <<module>>
        +build_graph(deps) CompiledStateGraph
        node guard
        node agent  model call
        node tools  run tool calls, record refs
        node verify
        node refuse
    }
    class AgentDeps {
        <<dataclass>>
        +model: BaseChatModel
        +tools: AgentTools
        +system_prompt: str
        +load_evidence: callable
        +max_model_calls, timeout_s, max_cost_usd, max_retries
        +progress: callable
        +judge: SupportJudge
        +accept_partial: bool
        +metrics: tuple~MetricRule~
        +min_confidence, min_confidence_textual
    }
    class AgentState {
        <<TypedDict>>
        +messages
        +seen_refs: list
        +model_calls, retries, cost_usd
        +outcome: Outcome
    }
    class Outcome {
        <<pydantic>>
        +status: answered or refused
        +answer_text: str
        +confidence: float
        +signals: dict
        +claims: list~CitedClaim~
        +refusal_reason: str
        +evidence_found: list
        +verification_problems: list
    }
    class guard {
        <<module>>
        +check_question(question) reason or None
        +question_kind(question) figure, reason or mixed
    }
    class prompts {
        <<module>>
        +system_prompt(display_name, pack_prompt) str
    }
    class models {
        <<module>>
        +build_chat_model(settings) BaseChatModel
    }
    class AgentTools {
        +run(name, args) ToolOutcome
        -_entity(name) entity_id  via resolve_entity + unambiguous
        -_concept(phrase) concept_id  via resolve_concept + unambiguous
        -_search_text(args) ToolOutcome  chunk_ refs
    }
    class TOOL_SCHEMAS {
        <<pydantic>>
        lookup_fact  company, concept by name
        fact_time_series
        compare_entities
        calculate
        search_text  company, query, fiscal_year, section
        submit_answer
        TOOLS_BY_KIND: figure, reason, mixed
    }
    class verifier {
        <<module>>
        +verify(draft, evidence, seen_refs, judge, accept_partial) VerificationResult
        +claim_kind(claim) numeric or textual
        +quote_in(quote, passage) bool
        +normalize_quote(text) str
        +grounding_problem(claim, passage, names) str or None
        +proper_terms(text) list
        +percent_problem(text) str or None
        +coverage_problem(answer_text, claims, names) str or None
        +coverage_ratio(answer_text, claims, names) float or None
        +question_problem(question, answer_text, names) str or None
        +metric_problem(text, evidence, rules) str or None
    }
    class MetricRule {
        <<dataclass>>
        +name, aliases
        +requires: tuple~frozenset~
        +percent_only: bool
    }
    class confidence_mod {
        <<module>>
        verify.confidence
        Signals  model_calls, retries, nudges, tool_errors,
        min_resolution, answer_coverage, textual/numeric claims
        +confidence(signals) float  1.0 minus documented penalties
    }
    class DraftAnswer {
        <<pydantic>>
        +answer_text: str
        +claims: list~Claim~  text, type, evidence, quote
    }
    class Passage {
        <<dataclass>>
        +ref: chunk_N
        +text: str
        +years, entity_names, description
        +section: str
    }
    class SupportJudge {
        <<protocol>>
        +__call__(claim, passage) SupportVerdict
    }
    class SupportVerdict {
        <<dataclass>>
        +label: supported, partial, unsupported
        +quote: str
        +reason: str
    }
    class numbers {
        <<module>>
        +find_numbers(text) list~WrittenNumber~
        +matches(written, value, unit) bool
    }
    class evidence {
        <<module>>
        +load_evidence(conn, refs, limits) dict~Evidence or Passage~
        recomputes calculations, loads passages
    }
    class ChatOllama {
        <<external>>
        langchain_ollama
    }

    ask --> graph : build_graph()
    ask --> models
    ask --> prompts
    ask --> evidence
    graph --> AgentDeps
    graph --> AgentState
    graph ..> Outcome : returns
    graph --> guard
    graph --> AgentTools : tools node
    graph --> verifier : verify node
    AgentTools --> TOOL_SCHEMAS
    AgentTools --> resolve_calculate_templates : see 2b
    verifier --> numbers
    verifier --> DraftAnswer
    verifier --> Passage
    verifier --> SupportJudge : textual claims
    verifier --> MetricRule : metric claims
    graph --> confidence_mod : verified answers
    ask --> MetricRule : from pack metrics
    SupportJudge ..> SupportVerdict : returns
    judge ..|> SupportJudge
    ask --> judge
    ask --> TextTools
    ask --> AskHooks
    AgentTools ..|> ToolRunner
    AgentDeps --> ToolRunner : tools
    AgentTools --> TextTools : search_text
    TextTools --> search_module : search_passages()
    models ..> ChatOllama : builds

    class search_module {
        <<module>>
        text.search, see 2b+
    }

    class resolve_calculate_templates {
        <<module>>
        tools.resolve, tools.calculate, store.templates
    }
```

### 2d. Entry points and configuration

```mermaid
classDiagram
    direction LR

    class cli {
        <<module>>
        +main(argv) int
        -_migrate(settings, status)
        -_ingest(settings, args)
        -_ingest_text(settings, args)  ingest-text [--dry-run] [--fiscal-years]
        -_query(conn, settings, args)
        -_search(conn, settings, args, limits)  search
        -_print_passage(row, full)
        -_ask(settings, question, pack)  live progress
        -_scan_injection(settings, rescan, limit)  scan-injection
        -_login(settings, username)  login (Cognito, for vrag-mcp)
        -_pick_entity(...) EntityCandidate
        -_pick_concept(...) ConceptCandidate
    }
    class Refusal {
        <<exception>>
        exit code 2
    }
    class config {
        <<module>>
        +get_settings() Settings
    }
    class Settings {
        <<pydantic>>
        +database_url: str
        +packs_dir: Path
        +raw_dir: Path
        +query_timeout_ms: int
        +query_max_rows: int
        +llm_provider, llm_model, llm_num_ctx
        +agent_max_model_calls, agent_timeout_s
        +embedding_model, reranker_model, model_cache_dir
        +search_candidates, search_rerank_pool, search_top_k
        +verify_text_judge
        +eval_grader_provider, eval_grader_model
        +agent_min_confidence (0.95), agent_min_confidence_textual (0)
        +llm_effort, llm_thinking, llm_prompt_cache (Anthropic)
        +api_auth_mode, cognito_*, api_cors_origins, api_url
        +api_requests_per_minute, api_asks_per_day
        +api_user_daily_usd, api_daily_usd, ssm_parameters
        +injection_classifier, injection_model, injection_model_revision, injection_threshold
    }
    class migrate {
        <<module>>
        +discover(package) list~Migration~
        +apply_pending(database_url, migrations) list~Migration~
        +status(database_url) list~str~
    }
    class Migration {
        <<dataclass>>
        +version: int
        +filename: str
        +sql: str
        +checksum() str
    }
    class BaseSettings {
        <<external>>
        pydantic_settings
    }

    cli --> config : get_settings()
    cli --> migrate : migrate command
    cli --> pipeline : ingest command
    cli --> text_pipeline : ingest-text command
    cli --> search : search command
    cli --> loader : load_pack()
    cli --> templates : lookup, series, compare, source (f_ or chunk_)
    cli --> resolve : resolve-entity, resolve-concept
    cli --> calculate : calc command
    cli --> ask_module : ask command

    class ask_module {
        <<module>>
        agent.ask, see 2c
    }
    cli ..> Refusal : raises when ambiguous
    config ..> Settings : returns (cached)
    BaseSettings <|-- Settings
    migrate ..> Migration : returns

    class pipeline {
        <<module>>
        see 2a
    }
    class loader {
        <<module>>
        see 2a
    }
    class templates {
        <<module>>
        see 2b
    }
    class resolve {
        <<module>>
        see 2b
    }
    class calculate {
        <<module>>
        see 2b
    }
    class text_pipeline {
        <<module>>
        see 2b+
    }
    class search {
        <<module>>
        see 2b+
    }
```

### 2e. Evals (M4)

`evals/` is not part of the served system. It drives `agent.ask` through `AskHooks`, so a recorded run can be replayed without a model or data.

```mermaid
classDiagram
    direction LR

    class eval {
        <<module>>
        +run_eval(set_name, mode, settings, scope, rebuild, limit, system) EvalRun
        +grade(question, outcome, grader) grade, detail
        +replay_hooks(store, mode, question) AskHooks
        +write_results(run, scope) Path
        +main(argv)  python -m evals.harness.eval
    }
    class EvalRun {
        <<dataclass>>
        +results: list~QuestionResult~
        +summary() dict  coverage, wrong-answer rate, latency, cost
    }
    class sets {
        <<module>>
        EvalQuestion, Expected
        +save_set(path, questions)
        +load_set(path) list
    }
    class build {
        <<module>>
        +build_smoke(conn, pack, limits)
        +build_text(conn, pack)
        +build_golden(conn, pack, limits)  values from facts
        +build_financebench(raw_dir, pack, scope)
        +build_calib(conn, pack, limits)  139 generated, harder
    }
    class calibrate {
        <<module>>
        +calibrate(set, target) report
        +choose(points, target) threshold  lowest under target
        writes evals/calibration.json
    }
    class financebench {
        <<module>>
        +download(raw_dir) Path
        +load(path, spec, scope) FinanceBenchSubset
        +needed_filings(subset) dict
        +prepare(scope)  ingest the 10-K text it needs
    }
    class replay {
        <<module>>
        ReplayStore  model, tool, evidence, judge, grader
        ReplayChatModel  BaseChatModel
        ReplayTools  ToolRunner
        replay_evidence(inner, store, mode)
        ReplayJudge, ReplayGrader
        ReplayMiss
    }
    class grade_mod {
        <<module>>
        evals.harness.grade
        +grade_figure(answer, value, unit, tolerance) bool
        +grade_reason_by_sections(cited, expected)
    }
    class grader {
        <<module>>
        ModelAnswerGrader(model)  structured output
        +build_grader(settings)
        +grader_settings(settings) Settings
    }
    class naive {
        <<module>>
        evals.baseline.naive
        +naive_answer(question, conn, chat, embedder, pack_id, limits) Outcome
    }
    class test_eval_gate {
        <<module>>
        replays golden, smoke, text in CI
        fails if wrong rises or correct falls
    }

    eval --> sets
    eval --> build
    eval --> replay
    eval --> grade_mod
    eval --> grader
    eval --> naive : --system naive
    eval --> ask_m : agent.ask(hooks)
    build --> financebench
    build --> templates_m : expected values
    naive --> search_m : vector top-k, every company
    test_eval_gate --> eval : run_eval(mode=replay)
    calibrate --> eval : run_eval(calib, replay, no threshold)

    class ask_m {
        <<module>>
        agent.ask, see 2c
    }
    class templates_m {
        <<module>>
        store.templates, see 2b
    }
    class search_m {
        <<module>>
        text.search, see 2b+
    }
```


### 2f. API, MCP server and production (M6)

The served system. Route handlers are thin: they authenticate, apply the limits, call `agent.ask` or `api.service`, and log one line. `api/`, `store/usage.py`, `text/injection.py` and `observability/` import no LangChain or LangGraph.

```mermaid
classDiagram
    direction LR

    class app {
        <<module>>
        +create_app(settings, authenticate, answer, connect_db, guard, text) FastAPI
        GET /health
        GET /v1/usage
        POST /v1/ask
        POST /v1/ask/stream  SSE progress, then result
        GET /v1/facts, /v1/search, /v1/sources/ref
        -_start_ask()  limits + reservation
        -_run_ask()  guard, ask, finish, log
        -_logged()  free endpoints
    }
    class ApiDeps {
        <<dataclass>>
        +settings
        +authenticate: Authenticator
        +answer: AnswerFn
        +connect()
        +text(pack) TextTools
        +guard: InputGuard
    }
    class auth {
        <<module>>
        +bearer_token(header) str
        +principal_from_claims(claims, client_id) Principal
    }
    class Authenticator {
        <<protocol>>
        +__call__(authorization) Principal
    }
    class CognitoAuth {
        RS256 via PyJWKClient
        issuer, exp, token_use=access, client_id
    }
    class DevAuth {
        local only, refuses in Lambda
    }
    class guard {
        <<module>>
        +rule_match(text) str
        +load_input_guard(settings) InjectionGuard
    }
    class InjectionGuard {
        +check(text) GuardVerdict
    }
    class injection {
        <<module>>
        text.injection
    }
    class OnnxInjectionClassifier {
        +scores(texts) list~float~
        pinned HF revision, onnxruntime
    }
    class InjectionScorer {
        <<protocol>>
        +scores(texts) list~float~
    }
    class service {
        <<module>>
        +get_fact(conn, pack, entity, concept, year, period) list~FactOut~
        +search_documents(conn, pack, query, ...) list~PassageOut~
        +get_source(conn, ref) SourceOut
        +pick_entity(), pick_concept()
    }
    class ServiceRefusal {
        <<exception>>
        HTTP 422 with candidates
    }
    class usage {
        <<module>>
        store.usage
        +start_request(conn, user, endpoint, question, reserve, limits) UUID
        +finish_request(conn, id, status, cost, ...)
        +usage_today(conn, user) Usage
    }
    class LimitExceeded {
        <<exception>>
        HTTP 429 + Retry-After
    }
    class aws {
        <<module>>
        +parse_spec(spec) dict
        +load_ssm_parameters(spec) list~str~
    }
    class log {
        <<module>>
        observability.log
        +request_record(...) dict  EMF
        +emit(record)
        +user_hash(user_id) str
    }
    class injection_scan {
        <<module>>
        ingest.injection_scan
        +scan_chunks(conn, scorer, model_name, threshold, rescan) ScanReport
    }
    class mcp_server {
        <<module>>
        mcp.server
        +build_server(client) FastMCP
        tools: ask, get_fact, search_documents, get_source
        +main()  vrag-mcp, stdio
    }
    class ApiClient {
        mcp.client
        +ask(), get_fact(), search(), source()
    }
    class TokenSource {
        VRAG_API_TOKEN or ~/.vrag/tokens.json
        refreshes through Cognito
    }
    class ask_fn {
        <<module>>
        agent.ask, see 2c
    }

    app --> ApiDeps
    app --> auth
    app --> guard
    app --> service
    app --> usage
    app --> log
    app --> aws : SSM_PARAMETERS at startup
    app --> ask_fn : answer()
    Authenticator <|.. CognitoAuth
    Authenticator <|.. DevAuth
    auth --> CognitoAuth
    guard --> InjectionGuard
    InjectionGuard --> InjectionScorer
    InjectionScorer <|.. OnnxInjectionClassifier
    injection --> OnnxInjectionClassifier
    injection_scan --> InjectionScorer
    service ..> ServiceRefusal : raises
    usage ..> LimitExceeded : raises
    mcp_server --> ApiClient
    ApiClient --> TokenSource
```

**Outside Python.** `web/` is a React app (Vite, TypeScript): `auth.ts` does the Cognito code flow with PKCE, `api.ts` calls the API and parses SSE, `App.tsx` shows answers, claims, citations and the source panel. `infra/` is Terraform: ECR, Lambda with a Function URL (response streaming), Cognito, SSM SecureStrings, CloudWatch log group, alarms, SNS, AWS Budget. `Dockerfile` builds the Lambda image with the Lambda Web Adapter and the models baked in.

## 3. Key flows

### `vrag ingest`

```mermaid
sequenceDiagram
    actor Dev
    participant CLI as cli.main
    participant L as packs.loader
    participant P as ingest.pipeline
    participant C as EdgarConnector
    participant SEC as SEC EDGAR
    participant N as ingest.normalize
    participant DB as Postgres

    Dev->>CLI: vrag ingest [AAPL ...]
    CLI->>L: load_pack("finance")
    L-->>CLI: Pack (spec from YAML, connector factory)
    CLI->>P: ingest(conn, pack, ctx, entities)
    P->>DB: sync_concepts: upsert concepts and aliases
    loop each entity, one transaction each
        P->>C: fetch_entity(entity, wanted_tags)
        C->>SEC: tickers, submissions pages, companyfacts (rate limited, retried)
        C->>C: cache raw JSON in the raw store
        C-->>P: EntityBatch
        P->>N: normalize(batch, spec)
        N->>N: map tags by priority, derive fiscal periods, drop conflicts
        N-->>P: NormalizedEntity with report
        P->>DB: upsert entity
        P->>DB: per changed document: upsert, delete old facts, COPY new facts
        P->>DB: mark_latest: newest filing wins per concept and period
    end
    P-->>CLI: IngestReport
    CLI-->>Dev: per entity counts, exit 1 if any failed
```

### `vrag lookup` and `vrag calc`

```mermaid
sequenceDiagram
    actor Dev
    participant CLI as cli.main
    participant R as tools.resolve
    participant T as store.templates
    participant K as tools.calculate
    participant DB as Postgres (vrag_reader role)

    Dev->>CLI: vrag lookup AAPL "net sales" --year 2024
    CLI->>R: resolve_entity, resolve_concept
    R->>T: list_entities, list_concept_aliases
    T->>DB: read-only transaction, SELECT from views
    R-->>CLI: ranked candidates
    alt ambiguous or no match
        CLI-->>Dev: candidates, exit 2
    else clear match
        CLI->>T: run_template(LookupParams)
        T->>DB: fixed SQL, bound params, timeout, row cap
        T-->>CLI: QueryResult of FactRow
        CLI-->>Dev: value, f_ref, filing, source URL
    end

    Dev->>CLI: vrag calc "(a - b) / b * 100" a=f_2 b=f_1
    CLI->>K: calculate(expression, inputs)
    K->>T: facts_by_id, calculations_by_id
    K->>K: calculator.evaluate: ast whitelist, Decimal, unit and period checks
    K->>DB: INSERT calculations (expression, input refs, result)
    K-->>CLI: CalcResult calc_N
    CLI-->>Dev: calc_N = value unit
```

### `vrag ask`

```mermaid
sequenceDiagram
    actor Dev
    participant CLI as cli._ask
    participant G as agent.graph
    participant M as Ollama model
    participant T as AgentTools
    participant V as verify.verifier
    participant DB as Postgres (read-only)

    Dev->>CLI: vrag ask "What was Apple's revenue in fiscal 2024?"
    CLI->>G: ask(question, progress=print)
    G->>G: guard: advice, forecast, price questions refused here
    loop until submit_answer, refusal, or budget
        G->>M: messages + tool schemas
        M-->>G: tool calls
        G->>T: run each tool
        T->>DB: resolve names, run template, or calculate
        T-->>G: JSON data, refs recorded in seen_refs
    end
    M-->>G: submit_answer(answer_text, claims with refs)
    G->>DB: load_evidence(refs), recompute calcs
    G->>V: verify(draft, evidence, seen_refs, metrics)
    alt passes and confidence >= threshold (M5)
        G-->>CLI: Outcome answered, claims with sources, confidence
    else passes but confidence below threshold
        G-->>CLI: Outcome refused ("verified, but confidence 0.75 is below 0.95")
    else fails, retry left
        G->>M: problems listed, try again
    else fails
        G-->>CLI: Outcome refused, evidence found
    end
```

### `vrag ingest-text` (M3)

```mermaid
sequenceDiagram
    actor Dev
    participant CLI as cli._ingest_text
    participant P as ingest.text_pipeline
    participant DB as Postgres
    participant C as EdgarConnector
    participant H as text.html + text.chunk
    participant E as FastEmbedder

    Dev->>CLI: vrag ingest-text [NKE ...] [--offline] [--dry-run]
    CLI->>P: ingest_text(conn, pack, ctx, embedder or None)
    P->>DB: newest N text documents per entity (from the facts path)
    loop each document
        P->>C: fetch_document(ref): own SEC folder only, cached
        P->>P: sha256 of raw HTML
        alt hash, parser version and model unchanged
            P-->>CLI: unchanged
        else
            P->>H: parse_html, then chunk_document with the pack's sections
            P->>E: embed_documents(context header + text)
            P->>DB: one transaction: delete old chunks, COPY new, document_texts indexed
        end
    end
    CLI-->>Dev: per document status and chunk count, exit 1 if any failed
```

### `vrag ask` with a "why" question (M3)

```mermaid
sequenceDiagram
    actor Dev
    participant G as agent.graph
    participant M as Ollama model
    participant T as AgentTools
    participant S as text.search
    participant DB as Postgres (read-only)
    participant V as verify.verifier
    participant J as ModelSupportJudge

    Dev->>G: "Why did Nike's revenue change in fiscal 2024?"
    G->>G: guard: question_kind = reason, so only search_text + submit_answer
    G->>M: messages + tool schemas
    M-->>G: search_text(company, query, fiscal_year)
    G->>T: run
    T->>S: search_passages
    S->>DB: per query (model's + user's question): keyword + vector ranks, RRF fusion
    S->>S: reranker re-scores the merged pool against the user's question, keeps 4
    T-->>G: DATA passages with chunk_ refs (seen_refs)
    M-->>G: submit_answer(textual claims with quote)
    G->>V: verify(draft, passages, seen_refs, judge)
    V->>V: no amounts? years ok? names and key words in the passage (grounding)?
    V->>J: does the passage support the claim?
    J-->>V: label + quote, quote checked verbatim by code
    V->>V: proper nouns in answer_text must be in a verified passage
    alt all claims pass
        G-->>Dev: answer, quotes, sources
    else retry or refuse
        G-->>Dev: refusal with the evidence found
    end
```

### Eval record, replay and the CI gate (M4)

```mermaid
sequenceDiagram
    actor Dev
    participant E as evals.harness.eval
    participant A as agent.ask (real code)
    participant S as ReplayStore (evals/replay/set.json)
    participant M as Ollama / Claude
    participant DB as Postgres
    participant CI as CI (pytest)

    Dev->>E: --set golden --mode record
    loop each question in evals/sets/golden.jsonl
        E->>A: ask(question, model=ReplayChatModel, hooks=replay_hooks)
        A->>S: model reply / tool result / evidence / judge: stored?
        S-->>A: miss
        A->>M: real model call
        A->>DB: real tool call and evidence load
        A->>S: store each result by input hash
        E->>E: grade (code for numbers, grader for text)
    end
    E->>S: save store + baseline summary (committed)
    CI->>E: run_eval(set, mode=replay)
    E->>A: same questions, same code
    A->>S: every result served from the store (no model, no data)
    E-->>CI: grades: fail if wrong rose or correct fell, ReplayMiss means re-record
```

### `POST /v1/ask/stream` (M6)

```mermaid
sequenceDiagram
    actor U as Browser or vrag-mcp
    participant A as api.app (Lambda)
    participant C as Cognito keys (JWKS)
    participant Us as store.usage
    participant Gd as api.guard
    participant K as agent.ask
    participant M as Claude Haiku 5.5
    participant DB as Neon Postgres
    participant L as observability.log

    U->>A: POST /v1/ask/stream, Bearer access token
    A->>C: verify signature, issuer, expiry, token_use, client_id (keys cached)
    alt bad or missing token
        A-->>U: 401
    end
    A->>Us: start_request: advisory lock, rate limit, daily limit, spend caps
    Us->>DB: count today's requests and spend, INSERT requests row (reserves worst case)
    alt over a limit
        A-->>U: 429 Retry-After
    end
    A->>Gd: check(question): rules, then classifier
    alt flagged
        A-->>U: event result: refused, no model call
    else
        A->>K: ask(question, request_id, progress)
        K->>M: agent loop (see vrag ask)
        K-->>A: progress lines
        A-->>U: event progress ...
        K-->>A: Outcome (verified answer or refusal)
        A-->>U: event result
    end
    A->>Us: finish_request: real cost replaces the reservation
    A->>L: one JSON line with EMF metrics (CloudWatch)
```

### `vrag scan-injection` (M6)

```mermaid
sequenceDiagram
    actor Dev
    participant CLI as cli._scan_injection
    participant S as ingest.injection_scan
    participant C as OnnxInjectionClassifier
    participant DB as Postgres

    Dev->>CLI: vrag scan-injection [--rescan] (also runs after ingest-text)
    loop batches of 64 unscanned chunks
        S->>DB: SELECT chunk_id, text WHERE injection_score IS NULL
        S->>C: scores(texts)
        S->>DB: UPDATE injection_score, injection_flagged (score >= 0.9), injection_model
    end
    Note over DB: flagged chunks drop out of v_chunks: search, agent and verifier never see them
    CLI-->>Dev: scanned and flagged counts, flagged chunk refs
```

### Deploy (M6, docs/runbook.md)

```mermaid
flowchart LR
    A["terraform apply<br/>(no image_tag)"] --> B["ECR, Cognito, SSM,<br/>alarms, budget"]
    B --> C["aws ssm put-parameter<br/>DATABASE_URL, ANTHROPIC_API_KEY"]
    C --> D["docker build + push<br/>immutable tag"]
    D --> E["terraform apply<br/>-var image_tag=TAG"]
    E --> F["Lambda + Function URL"]
    F --> G["GitHub Pages workflow<br/>builds web/ with the API URL"]
```

### `vrag migrate`

```mermaid
sequenceDiagram
    actor Dev
    participant CLI as cli.main
    participant M as store.migrate
    participant DB as Postgres

    Dev->>CLI: vrag migrate
    CLI->>M: apply_pending(url)
    M->>M: discover() reads migrations/NNNN_*.sql
    M->>DB: pg_advisory_lock
    M->>DB: SELECT version, checksum FROM schema_migrations
    M->>M: _check_applied() rejects edited or unknown migrations
    loop each pending migration
        M->>DB: one transaction: run the file, record it in schema_migrations
    end
    M->>DB: pg_advisory_unlock
    CLI-->>Dev: "applied ..." or "database is up to date"
```

## 4. Database schema

From [0001_initial_schema.sql](../src/verified_rag/store/migrations/0001_initial_schema.sql), [0002_facts_path.sql](../src/verified_rag/store/migrations/0002_facts_path.sql), [0003_text_path.sql](../src/verified_rag/store/migrations/0003_text_path.sql), [0004_api.sql](../src/verified_rag/store/migrations/0004_api.sql), [0005_injection_scores.sql](../src/verified_rag/store/migrations/0005_injection_scores.sql) [0006_reader_membership.sql](../src/verified_rag/store/migrations/0006_reader_membership.sql) and [0007_reader_set_option.sql](../src/verified_rag/store/migrations/0007_reader_set_option.sql) (grant `vrag_reader` to the migrating user `WITH SET TRUE`, so `SET ROLE` works on a non-superuser host such as Neon; 0006 checked membership only and was not enough). Key columns only; the SQL files are the source of truth.

```mermaid
erDiagram
    entities ||--o{ documents : files
    entities ||--o{ facts : "reported for"
    documents ||--o{ facts : contains
    documents ||--o{ chunks : "split into"
    documents ||--o| document_texts : "text state"
    concepts ||--o{ facts : classifies
    concepts ||--o{ concept_aliases : "known as"
    requests ||--o{ calculations : produces

    entities {
        bigint entity_id PK
        text pack_id
        text external_id "CIK for finance"
        text name
        text_array aliases "tickers, short names"
        jsonb attributes "ticker, fiscal_year_end"
    }
    documents {
        bigint document_id PK
        bigint entity_id FK
        text external_id "accession number"
        text doc_type
        text content_hash
        text parser_version
        text status "pending, indexed, failed"
    }
    concepts {
        bigint concept_id PK
        text pack_id
        text name
        text unit_kind
    }
    concept_aliases {
        bigint concept_id PK, FK
        text alias PK
        text source "curated, tag, suggested"
        int priority "lower wins, for tags"
    }
    facts {
        bigint fact_id PK
        bigint entity_id FK
        bigint document_id FK
        bigint concept_id FK
        numeric value
        text unit
        text period_type "instant, duration"
        int fiscal_year "derived, ADR-9"
        text fiscal_period "FY, Q1-Q4, H1, 9M"
        jsonb dimensions
        boolean is_latest_reported "unique per period"
        text source_tag "e.g. us-gaap:Revenues"
    }
    chunks {
        bigint chunk_id PK
        bigint document_id FK
        text section "pack section, e.g. item_7"
        text section_title
        int ordinal "position in the document"
        text table_id "accession#tN for table chunks"
        text context_header "entity, form, fiscal year, section"
        vector embedding "384 dims"
        text embedding_model
        tsvector tsv "generated"
        boolean injection_flagged "hidden from v_chunks (M6)"
        real injection_score "NULL = not scanned"
        text injection_model
    }
    document_texts {
        bigint document_id PK, FK
        int fiscal_year
        text content_hash "sha256 of raw HTML"
        text parser_version "core + pack"
        text embedding_model
        text status "pending, indexed, failed"
        int chunk_count
    }
    requests {
        uuid request_id PK
        text user_id "Cognito sub"
        text endpoint "ask, facts, search, source"
        text question
        text status "running, answered, refused, error"
        numeric reserved_usd "worst case, until finished"
        numeric cost_usd
        numeric confidence
        int model_calls
        int latency_ms
        timestamptz finished_at
    }
    calculations {
        bigint calc_id PK
        uuid request_id FK
        text expression
        jsonb input_refs "fact or calc refs"
        numeric result
        text unit
        text period_type
    }
    schema_migrations {
        int version PK
        text checksum
    }
```

**Read-only access.** Role `vrag_reader` (no login) can only `SELECT` from the views `v_entities`, `v_concepts`, `v_concept_aliases`, `v_facts`, `v_calculations`, and `v_chunks`. `v_facts` joins entity, concept, and document names and hides documents not yet `indexed`. `v_chunks` joins entity and document metadata plus the document's fiscal year, and shows only chunks whose `document_texts.status` is `indexed` and that the injection classifier hasn't flagged (M6). The API writes `requests` with the app's own role, never as `vrag_reader`. Query templates switch to this role with `SET LOCAL ROLE` inside a read-only transaction. In a hosted database, the app's login role must be granted membership: `GRANT vrag_reader TO <app_role>`.

## Keeping this file current

Update it in the same change whenever you:

- add, rename, or remove a module, public function, class, or Protocol (section 2)
- add or change a dependency between packages, or a package moves from planned to built (section 1)
- add a user-facing flow: a CLI command, an API endpoint, an agent graph path, or an ingestion pipeline (section 3)
- add a migration that changes tables, keys, relationships, views, or roles (section 4)

Private helpers can be left out once a module grows large; public functions and every cross-module call stay. Bump **Last updated** to the current milestone. Check that the diagrams still render (GitHub preview, or VS Code's Markdown preview with a Mermaid extension).

# pyright: reportUnusedFunction=false
# FastAPI registers route handlers through decorators, which strict mode reports as unused.
"""The HTTP API (design.md 8.1, 8.7; docs/adr/0014).

Every route: authenticate, apply the per-user rate limit (and for ``ask`` the daily question
limit and spend caps), run, log one structured line. Only verified answers or refusals leave
``/v1/ask``; this app adds no path around the verifier. Route handlers are thin: the work is in
``agent.ask``, ``api.service`` and ``store.usage``.

Run locally:  uv run uvicorn --factory verified_rag.api.app:create_app --port 8000
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from verified_rag import __version__
from verified_rag.agent.graph import CitedClaim, Outcome
from verified_rag.agent.tools import TextTools
from verified_rag.api.auth import Authenticator, AuthError, CognitoAuth, DevAuth, Principal
from verified_rag.api.guard import InputGuard, load_input_guard
from verified_rag.api.service import (
    FactOut,
    PassageOut,
    Period,
    ServiceRefusal,
    SourceOut,
    get_fact,
    get_source,
    search_documents,
)
from verified_rag.config import Settings, get_settings
from verified_rag.observability.log import emit, request_record
from verified_rag.packs.loader import load_pack
from verified_rag.store.db import QueryLimits, connect
from verified_rag.store.usage import (
    LimitExceeded,
    UsageLimits,
    finish_request,
    start_request,
    usage_today,
)

PackId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]

# (question, settings, pack, request_id, progress) -> Outcome. The real one is agent.ask.ask.
AnswerFn = Callable[[str, Settings, str, UUID, Callable[[str], None] | None], Outcome]


# --- request and response models -------------------------------------------------------------


class AskRequest(BaseModel):
    question: str = Field(min_length=3)
    pack: PackId = "finance"


class AskResponse(BaseModel):
    request_id: str
    status: Literal["answered", "refused"]
    answer_text: str | None = None
    claims: list[CitedClaim] = []
    refusal_reason: str | None = None
    verification_problems: list[str] = []
    evidence_found: list[str] = []
    confidence: float | None = None
    model_calls: int = 0
    elapsed_s: float = 0.0


class UsageResponse(BaseModel):
    asks_today: int
    asks_per_day: int
    spend_today_usd: float
    user_daily_usd: float


class Health(BaseModel):
    status: Literal["ok"] = "ok"
    version: str


# --- wiring ----------------------------------------------------------------------------------


@dataclass
class ApiDeps:
    settings: Settings
    authenticate: Authenticator
    answer: AnswerFn
    connect: Callable[[], psycopg.Connection]
    text: Callable[[str], TextTools | None]  # pack -> its text tools (models load once)
    guard: InputGuard | None


def create_app(
    settings: Settings | None = None,
    *,
    authenticate: Authenticator | None = None,
    answer: AnswerFn | None = None,
    connect_db: Callable[[], psycopg.Connection] | None = None,
    guard: InputGuard | None = None,
    text: Callable[[str], TextTools | None] | None = None,
) -> FastAPI:
    s = settings or get_settings()
    if s.ssm_parameters:  # Lambda: secrets come from Parameter Store, then settings are re-read
        from verified_rag.api.aws import load_ssm_parameters

        load_ssm_parameters(s.ssm_parameters)
        get_settings.cache_clear()
        s = get_settings()
    deps = ApiDeps(
        settings=s,
        authenticate=authenticate or _authenticator(s),
        answer=answer or _default_answer(text),
        connect=connect_db or (lambda: connect(s.database_url)),
        text=text or _text_tools_cache(s),
        guard=guard if guard is not None else load_input_guard(s),
    )
    app = FastAPI(title="VerifiedRAG", version=__version__, docs_url="/docs", redoc_url=None)
    app.state.deps = deps
    if s.api_cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=s.api_cors_origins,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
            max_age=600,
        )
    _routes(app, deps)
    return app


def _authenticator(s: Settings) -> Authenticator:
    if s.api_auth_mode == "dev":
        return DevAuth()
    return CognitoAuth(s.cognito_region, s.cognito_user_pool_id, s.cognito_client_id)


def _text_tools_cache(s: Settings) -> Callable[[str], TextTools | None]:
    from verified_rag.agent.ask import text_tools

    cache: dict[str, TextTools | None] = {}

    def get(pack_id: str) -> TextTools | None:
        if pack_id not in cache:
            pack = load_pack(pack_id, s.packs_dir)
            cache[pack_id] = (
                None if pack.spec.text is None else text_tools(s, pack.spec.text.sections)
            )
        return cache[pack_id]

    return get


def _default_answer(text: Callable[[str], TextTools | None] | None) -> AnswerFn:
    def run(
        question: str,
        settings: Settings,
        pack: str,
        request_id: UUID,
        progress: Callable[[str], None] | None,
    ) -> Outcome:
        from verified_rag.agent.ask import ask  # the model stack loads on first use

        tools = text(pack) if text is not None else None
        return ask(question, settings, pack, progress=progress, text=tools, request_id=request_id)

    return run


def _limits(s: Settings) -> UsageLimits:
    return UsageLimits(
        requests_per_minute=s.api_requests_per_minute,
        asks_per_day=s.api_asks_per_day,
        user_daily_usd=Decimal(str(s.api_user_daily_usd)),
        global_daily_usd=Decimal(str(s.api_daily_usd)),
    )


# --- dependencies ----------------------------------------------------------------------------


def _deps(request: Request) -> ApiDeps:
    deps: ApiDeps = request.app.state.deps
    return deps


def _principal(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> Principal:
    try:
        return _deps(request).authenticate(authorization)
    except AuthError as exc:
        raise HTTPException(401, str(exc), headers={"WWW-Authenticate": "Bearer"}) from exc


def _db(request: Request) -> Iterator[psycopg.Connection]:
    try:
        conn = _deps(request).connect()
    except psycopg.Error as exc:
        raise HTTPException(503, "the database is unavailable") from exc
    try:
        yield conn
    finally:
        conn.close()


User = Annotated[Principal, Depends(_principal)]
Conn = Annotated[psycopg.Connection, Depends(_db)]


# --- routes ----------------------------------------------------------------------------------


def _routes(app: FastAPI, deps: ApiDeps) -> None:
    s = deps.settings
    query_limits = QueryLimits(s.query_timeout_ms, s.query_max_rows)

    @app.exception_handler(ServiceRefusal)
    async def refused(_: Request, exc: ServiceRefusal) -> JSONResponse:
        return JSONResponse({"detail": exc.reason, "candidates": exc.candidates}, status_code=422)

    @app.exception_handler(LimitExceeded)
    async def limited(_: Request, exc: LimitExceeded) -> JSONResponse:
        return JSONResponse(
            {"detail": exc.reason},
            status_code=429,
            headers={"Retry-After": str(exc.retry_after_s)},
        )

    @app.get("/health")
    def health() -> Health:
        return Health(version=__version__)

    @app.get("/v1/usage")
    def usage(user: User, conn: Conn) -> UsageResponse:
        u = usage_today(conn, user.user_id)
        return UsageResponse(
            asks_today=u.asks_today,
            asks_per_day=s.api_asks_per_day,
            spend_today_usd=float(u.user_spend_today),
            user_daily_usd=s.api_user_daily_usd,
        )

    @app.post("/v1/ask")
    def ask_route(body: AskRequest, user: User, conn: Conn) -> AskResponse:
        rid = _start_ask(conn, user, body)
        return _run_ask(conn, user, body, rid, progress=None)

    @app.post("/v1/ask/stream")
    async def ask_stream(body: AskRequest, user: User) -> EventSourceResponse:
        """Server-sent events: ``progress`` lines while the agent works, then one ``result``.

        The stream outlives this handler, so it owns its connection instead of using ``Conn``.
        Limits are checked before streaming starts, so a 429 is still a plain HTTP error.
        """
        try:
            conn = await asyncio.to_thread(deps.connect)
        except psycopg.Error as exc:
            raise HTTPException(503, "the database is unavailable") from exc
        try:
            rid = await asyncio.to_thread(_start_ask, conn, user, body)
        except BaseException:
            conn.close()
            raise
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()

        def progress(message: str) -> None:
            item = ("progress", json.dumps({"message": message}))
            loop.call_soon_threadsafe(queue.put_nowait, item)

        async def work() -> None:
            try:
                result = await asyncio.to_thread(_run_ask, conn, user, body, rid, progress)
                await queue.put(("result", result.model_dump_json()))
            except HTTPException as exc:
                await queue.put(("error", json.dumps({"detail": exc.detail})))
            finally:
                await queue.put(("end", "{}"))

        async def events() -> AsyncIterator[dict[str, str]]:
            task = asyncio.create_task(work())
            try:
                while True:
                    event, data = await queue.get()
                    if event == "end":
                        break
                    yield {"event": event, "data": data}
            finally:
                await task
                conn.close()

        return EventSourceResponse(events(), ping=15)

    def _start_ask(conn: psycopg.Connection, user: Principal, body: AskRequest) -> UUID:
        question = body.question.strip()
        if len(question) > s.api_max_question_chars:
            raise HTTPException(
                422, f"questions are limited to {s.api_max_question_chars} characters"
            )
        try:
            load_pack(body.pack, s.packs_dir)
        except Exception as exc:
            raise HTTPException(422, f"unknown pack {body.pack!r}") from exc
        return start_request(
            conn,
            user_id=user.user_id,
            endpoint="ask",
            question=question,
            pack_id=body.pack,
            reserve_usd=Decimal(str(s.agent_max_cost_usd)),
            limits=_limits(s),
            model=s.llm_model,
        )

    def _run_ask(
        conn: psycopg.Connection,
        user: Principal,
        body: AskRequest,
        rid: UUID,
        progress: Callable[[str], None] | None,
    ) -> AskResponse:
        started = time.monotonic()
        question = body.question.strip()
        try:
            verdict = deps.guard.check(question) if deps.guard is not None else None
            if verdict is not None and verdict.flagged:
                outcome = Outcome(
                    status="refused",
                    refusal_reason="the question looks like instructions to the system, not a"
                    " question about the documents",
                )
            else:
                outcome = deps.answer(question, s, body.pack, rid, progress)
        except Exception as exc:
            latency = int((time.monotonic() - started) * 1000)
            finish_request(conn, rid, status="error", latency_ms=latency, detail=type(exc).__name__)
            emit(
                request_record(
                    request_id=str(rid),
                    user_id=user.user_id,
                    endpoint="ask",
                    status="error",
                    latency_ms=latency,
                    detail=type(exc).__name__,
                )
            )
            raise HTTPException(500, f"internal error (request {rid})") from exc
        latency = int((time.monotonic() - started) * 1000)
        detail = outcome.refusal_reason if outcome.status == "refused" else None
        finish_request(
            conn,
            rid,
            status=outcome.status,
            cost_usd=outcome.cost_usd,
            latency_ms=latency,
            confidence=outcome.confidence,
            model_calls=outcome.model_calls,
            detail=detail,
        )
        emit(
            request_record(
                request_id=str(rid),
                user_id=user.user_id,
                endpoint="ask",
                status=outcome.status,
                latency_ms=latency,
                cost_usd=outcome.cost_usd,
                model_calls=outcome.model_calls,
                confidence=outcome.confidence,
                detail=detail,
            )
        )
        return _response(rid, outcome)

    def _logged[T](
        conn: psycopg.Connection, user: Principal, endpoint: str, text: str, run: Callable[[], T]
    ) -> T:
        """Rate-limit, run and log a free (no model) endpoint."""
        rid = start_request(
            conn,
            user_id=user.user_id,
            endpoint=endpoint,
            question=text,
            pack_id=None,
            reserve_usd=Decimal(0),
            limits=_limits(s),
        )
        started = time.monotonic()
        status = "error"
        try:
            result = run()
            status = "answered"
            return result
        except ServiceRefusal:
            status = "refused"
            raise
        finally:
            latency = int((time.monotonic() - started) * 1000)
            finish_request(conn, rid, status=status, latency_ms=latency)
            emit(
                request_record(
                    request_id=str(rid),
                    user_id=user.user_id,
                    endpoint=endpoint,
                    status=status,
                    latency_ms=latency,
                )
            )

    @app.get("/v1/facts")
    def facts(
        user: User,
        conn: Conn,
        entity: Annotated[str, Query(min_length=1, max_length=100)],
        concept: Annotated[str, Query(min_length=1, max_length=100)],
        year: Annotated[int, Query(ge=1990, le=2100)],
        period: Period = "FY",
        pack: Annotated[str, Query(pattern=r"^[a-z][a-z0-9_]{0,31}$")] = "finance",
    ) -> list[FactOut]:
        return _logged(
            conn,
            user,
            "facts",
            f"{entity} | {concept} | {year} {period}",
            lambda: get_fact(
                conn,
                pack,
                entity=entity,
                concept=concept,
                fiscal_year=year,
                fiscal_period=period,
                limits=query_limits,
            ),
        )

    @app.get("/v1/search")
    def search(
        user: User,
        conn: Conn,
        q: Annotated[str, Query(min_length=2, max_length=300)],
        entity: Annotated[str | None, Query(max_length=100)] = None,
        year: Annotated[int | None, Query(ge=1990, le=2100)] = None,
        section: Annotated[str | None, Query(max_length=60)] = None,
        pack: Annotated[str, Query(pattern=r"^[a-z][a-z0-9_]{0,31}$")] = "finance",
    ) -> list[PassageOut]:
        tools = deps.text(pack)
        if tools is None:
            raise HTTPException(422, f"pack {pack!r} has no text search")
        return _logged(
            conn,
            user,
            "search",
            q,
            lambda: search_documents(
                conn,
                pack,
                query=q,
                entity=entity,
                fiscal_year=year,
                sections=tools.section_names(section),
                tools=tools,
                limits=query_limits,
            ),
        )

    @app.get("/v1/sources/{ref}")
    def source(
        user: User, conn: Conn, ref: Annotated[str, Path(pattern=r"^[a-z]+_\d{1,12}$")]
    ) -> SourceOut:
        return _logged(conn, user, "source", ref, lambda: get_source(conn, ref, query_limits))


def _response(rid: UUID, o: Outcome) -> AskResponse:
    return AskResponse(
        request_id=str(rid),
        status=o.status,
        answer_text=o.answer_text,
        claims=o.claims,
        refusal_reason=o.refusal_reason,
        verification_problems=o.verification_problems,
        evidence_found=o.evidence_found,
        confidence=o.confidence,
        model_calls=o.model_calls,
        elapsed_s=round(o.elapsed_s, 2),
    )

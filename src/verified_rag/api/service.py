"""Read-only lookups behind the API: one fact, passage search, and the source of a reference.

No web framework and no LangChain here; the FastAPI app and the CLI call these. Every query goes
through the fixed templates (read-only role, timeout, row cap). Ambiguous names are refused with
their candidates, never guessed.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

import psycopg
from pydantic import BaseModel

from verified_rag.agent.tools import TextTools
from verified_rag.refs import RefError, parse_ref
from verified_rag.store.db import QueryLimits
from verified_rag.store.templates import (
    ChunkRow,
    FactRow,
    FactSourceParams,
    LookupParams,
    calculations_by_id,
    chunks_by_id,
    run_template,
)
from verified_rag.text.search import SearchMode, search_passages
from verified_rag.tools.resolve import (
    ConceptCandidate,
    EntityCandidate,
    resolve_concept,
    resolve_entity,
    unambiguous,
)

Period = Literal["FY", "Q1", "Q2", "Q3", "Q4", "H1", "9M"]


class ServiceRefusal(Exception):
    """The request is well formed but can't be answered cleanly (exit code 2 in the CLI)."""

    def __init__(self, reason: str, candidates: list[str] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.candidates = candidates or []


class FactOut(BaseModel):
    ref: str
    entity: str
    concept: str
    value: str  # exact decimal as text: never a float
    unit: str
    fiscal_year: int | None
    fiscal_period: str | None
    period_start: date | None
    period_end: date
    latest_reported: bool
    doc_type: str
    document: str
    filed_at: datetime | None
    source_url: str
    source_tag: str | None


class PassageOut(BaseModel):
    ref: str
    entity: str
    doc_type: str
    fiscal_year: int | None
    section: str | None
    document: str
    filed_at: datetime | None
    source_url: str
    text: str
    score: float


class CalculationOut(BaseModel):
    ref: str
    expression: str
    inputs: dict[str, str]
    value: str
    unit: str | None


class SourceOut(BaseModel):
    kind: Literal["fact", "passage", "calculation"]
    fact: FactOut | None = None
    passage: PassageOut | None = None
    calculation: CalculationOut | None = None
    inputs: list[FactOut] = []  # a calculation's input facts


def fact_out(row: FactRow) -> FactOut:
    return FactOut(
        ref=row.ref,
        entity=row.entity_name,
        concept=row.concept_name,
        value=_text(row.scaled_value),
        unit=row.unit,
        fiscal_year=row.fiscal_year,
        fiscal_period=row.fiscal_period,
        period_start=row.period_start,
        period_end=row.period_end,
        latest_reported=row.is_latest_reported,
        doc_type=row.doc_type,
        document=row.document_external_id,
        filed_at=row.filed_at,
        source_url=row.source_uri,
        source_tag=row.source_tag,
    )


def passage_out(row: ChunkRow) -> PassageOut:
    return PassageOut(
        ref=row.ref,
        entity=row.entity_name,
        doc_type=row.doc_type,
        fiscal_year=row.fiscal_year,
        section=row.section_title or row.section,
        document=row.document_external_id,
        filed_at=row.filed_at,
        source_url=row.source_uri,
        text=row.text,
        score=row.score,
    )


def pick_entity(
    conn: psycopg.Connection, pack_id: str, name: str, limits: QueryLimits
) -> EntityCandidate:
    candidates = resolve_entity(conn, pack_id, name, limits)
    choice = unambiguous(candidates)
    if choice is None:
        raise _ambiguous("company", name, candidates)
    return choice


def pick_concept(
    conn: psycopg.Connection, pack_id: str, phrase: str, limits: QueryLimits
) -> ConceptCandidate:
    candidates = resolve_concept(conn, pack_id, phrase, limits)
    choice = unambiguous(candidates)
    if choice is None:
        raise _ambiguous("figure", phrase, candidates)
    return choice


def get_fact(
    conn: psycopg.Connection,
    pack_id: str,
    *,
    entity: str,
    concept: str,
    fiscal_year: int,
    fiscal_period: Period,
    limits: QueryLimits,
) -> list[FactOut]:
    e = pick_entity(conn, pack_id, entity, limits)
    c = pick_concept(conn, pack_id, concept, limits)
    params = LookupParams(
        entity_id=e.entity_id,
        concept_id=c.concept_id,
        fiscal_year=fiscal_year,
        fiscal_period=fiscal_period,
    )
    rows = run_template(conn, params, limits).rows
    if not rows:
        raise ServiceRefusal(f"no {c.name} for {e.name} in FY{fiscal_year} {fiscal_period}")
    return [fact_out(r) for r in rows]


def search_documents(
    conn: psycopg.Connection,
    pack_id: str,
    *,
    query: str,
    entity: str | None,
    fiscal_year: int | None,
    sections: list[str] | None,
    tools: TextTools,
    limits: QueryLimits,
    mode: SearchMode = "hybrid",
) -> list[PassageOut]:
    entity_id = None if not entity else pick_entity(conn, pack_id, entity, limits).entity_id
    embedder, reranker = tools.models()
    rows = search_passages(
        conn,
        embedder,
        reranker,
        pack_id=pack_id,
        entity_id=entity_id,
        query=query,
        fiscal_year=fiscal_year,
        sections=sections,
        limits=limits,
        config=tools.config,
        mode=mode,
    )
    return [passage_out(r) for r in rows]


def get_source(conn: psycopg.Connection, ref_text: str, limits: QueryLimits) -> SourceOut:
    try:
        ref = parse_ref(ref_text)
    except RefError as exc:
        raise ServiceRefusal(str(exc)) from exc
    if ref.kind == "chunk":
        chunk = chunks_by_id(conn, [ref.id], limits).get(ref.id)
        if chunk is None:
            raise ServiceRefusal(f"no passage {ref_text}")
        return SourceOut(kind="passage", passage=passage_out(chunk))
    if ref.kind == "fact":
        rows = run_template(conn, FactSourceParams(fact_id=ref.id), limits).rows
        if not rows:
            raise ServiceRefusal(f"no fact {ref_text}")
        return SourceOut(kind="fact", fact=fact_out(rows[0]))
    calc = calculations_by_id(conn, [ref.id], limits).get(ref.id)
    if calc is None:
        raise ServiceRefusal(f"no calculation {ref_text}")
    inputs: list[FactOut] = []
    for input_ref in calc.input_refs.values():
        try:
            parsed = parse_ref(input_ref)
        except RefError:
            continue
        if parsed.kind == "fact":
            inputs += [
                fact_out(r)
                for r in run_template(conn, FactSourceParams(fact_id=parsed.id), limits).rows
            ]
    return SourceOut(
        kind="calculation",
        calculation=CalculationOut(
            ref=calc.ref,
            expression=calc.expression,
            inputs=calc.input_refs,
            value=_text(calc.result),
            unit=calc.unit,
        ),
        inputs=inputs,
    )


def _ambiguous(
    kind: str, text: str, candidates: list[EntityCandidate] | list[ConceptCandidate]
) -> ServiceRefusal:
    if not candidates:
        return ServiceRefusal(f"no {kind} matches {text!r}")
    return ServiceRefusal(
        f"{kind} {text!r} is ambiguous", [f"{c.name} (score {c.score:.2f})" for c in candidates]
    )


def _text(value: Decimal) -> str:
    return f"{value.normalize():f}"

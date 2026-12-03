"""Agent tools: schemas the model sees, and a dispatcher that runs them (design.md 8.3).

The schemas are Pydantic models bound to the chat model. The dispatcher calls the plain,
framework-free modules (resolve, templates, calculate, text search) and returns compact JSON.
Every fact, calculation or passage reference a tool returns is recorded, so the verifier can
reject references the model never actually received.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

import psycopg
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from verified_rag.packs.interface import SectionSpec
from verified_rag.store.db import QueryLimits
from verified_rag.store.templates import (
    ChunkRow,
    CompareEntitiesParams,
    FactRow,
    LookupParams,
    TimeSeriesParams,
    run_template,
)
from verified_rag.text.models import Embedder, Reranker
from verified_rag.text.search import SearchConfig, search_passages
from verified_rag.tools.calculate import calculate
from verified_rag.tools.calculator import CalculationError
from verified_rag.tools.resolve import resolve_concept, resolve_entity, unambiguous
from verified_rag.verify.verifier import DraftAnswer

FiscalPeriod = str  # validated by the template params


_COMPANY = Field(description="Company name or ticker, e.g. 'Apple' or 'AAPL'")
_CONCEPT = Field(description="Figure name, e.g. 'revenue', 'net income', 'total assets'")
_PERIOD = Field(default="FY", description="FY (full year), Q1, Q2, Q3, Q4, H1 or 9M")


class LookupFact(BaseModel):
    """Get one reported figure: one company, one figure, one fiscal year."""

    model_config = ConfigDict(title="lookup_fact")
    company: str = _COMPANY
    concept: str = _CONCEPT
    fiscal_year: int
    fiscal_period: FiscalPeriod = _PERIOD


class FactTimeSeries(BaseModel):
    """Get one company's figure for every fiscal year from from_year to to_year."""

    model_config = ConfigDict(title="fact_time_series")
    company: str = _COMPANY
    concept: str = _CONCEPT
    from_year: int
    to_year: int
    fiscal_period: FiscalPeriod = _PERIOD


class CompareEntities(BaseModel):
    """Get the same figure for several companies across a range of fiscal years."""

    model_config = ConfigDict(title="compare_entities")
    companies: list[str] = Field(description="Two or more company names or tickers")
    concept: str = _CONCEPT
    from_year: int
    to_year: int
    fiscal_period: FiscalPeriod = _PERIOD


class Calculate(BaseModel):
    """Do arithmetic on figures by reference. Never type numbers from tool results here.

    Example: expression "(a - b) / b * 100", inputs {"a": "f_12", "b": "f_9"} gives percent
    change. Allowed: + - * / ** and parentheses. Returns a calc_ reference.
    """

    model_config = ConfigDict(title="calculate")
    expression: str
    inputs: dict[str, str] = Field(description='Name to reference, e.g. {"a": "f_12"}')


class SearchText(BaseModel):
    """Find passages in a company's filings that explain something: reasons, risks, strategy.

    Returns chunk_ refs with the passage text. Cite them in reason claims.
    """

    model_config = ConfigDict(title="search_text")
    company: str = _COMPANY
    query: str = Field(description="What to look for, e.g. 'reasons revenue changed'")
    fiscal_year: int | None = Field(default=None, description="Fiscal year of the filing")
    section: str | None = Field(
        default=None, description="Optional, e.g. 'risk factors', 'md&a', 'cybersecurity'"
    )


class SubmitAnswer(DraftAnswer):
    """Submit the final answer. Every claim needs evidence refs from tool results.

    Numeric claims cite f_ or calc_ refs; every number in answer_text must appear in one.
    Write numbers as the tools gave them, or rounded (e.g. "$391.0 billion", "31.5%").
    Reason claims cite the chunk_ ref they come from and state no numbers.
    """

    model_config = ConfigDict(title="submit_answer", extra="forbid")


# Lookups take names and resolve them internally (ADR-10): fewer steps, no IDs to guess.
TOOL_SCHEMAS: list[type[BaseModel]] = [
    LookupFact,
    FactTimeSeries,
    CompareEntities,
    Calculate,
    SearchText,
    SubmitAnswer,
]
SUBMIT = "submit_answer"

# Which tools each question kind is offered (agent.guard.question_kind). A small model given
# every tool often answers "why" with a lookup; routing in code removes that choice.
FIGURE_TOOLS: list[type[BaseModel]] = [
    LookupFact,
    FactTimeSeries,
    CompareEntities,
    Calculate,
    SubmitAnswer,
]
REASON_TOOLS: list[type[BaseModel]] = [SearchText, SubmitAnswer]
TOOLS_BY_KIND: dict[str, list[type[BaseModel]]] = {
    "figure": FIGURE_TOOLS,
    "reason": REASON_TOOLS,
    "mixed": TOOL_SCHEMAS,
}


class UnresolvedName(Exception):
    """A company or figure name that doesn't resolve to exactly one match."""


@dataclass
class ToolOutcome:
    content: str
    refs: list[str] = field(default_factory=list[str])
    error: bool = False
    # Confidence signals (verify/confidence.py), e.g. {"min_resolution": 0.9}.
    signals: dict[str, float] = field(default_factory=dict[str, float])


class ToolRunner(Protocol):
    """Anything that runs a tool call: AgentTools, or an eval recorder/replayer around it."""

    def run(self, name: str, args: dict[str, Any]) -> "ToolOutcome": ...


def _display(value: Decimal, unit: str) -> str:
    """A readable rendering that the verifier will accept, e.g. '391.04 billion USD'."""
    magnitude = abs(value)
    for size, word in (
        (Decimal("1e12"), "trillion"),
        (Decimal("1e9"), "billion"),
        (Decimal("1e6"), "million"),
    ):
        if magnitude >= size and unit != "pure":
            return f"{(value / size).quantize(Decimal('0.01'))} {word} {unit}"
    return f"{value.quantize(Decimal('0.0001')).normalize():f} {unit}"


def _fact(row: FactRow) -> dict[str, Any]:
    period = f"{row.period_start}..{row.period_end}" if row.period_start else f"at {row.period_end}"
    filed = row.filed_at.date().isoformat() if row.filed_at else None
    return {
        "ref": row.ref,
        "entity": row.entity_name,
        "concept": row.concept_name,
        "fiscal_year": row.fiscal_year,
        "fiscal_period": row.fiscal_period,
        "value": str(row.scaled_value),
        "display": _display(row.scaled_value, row.unit),
        "unit": row.unit,
        "period": period,
        "source": f"{row.doc_type} {row.document_external_id} filed {filed}",
    }


def _json(data: Any) -> str:
    return json.dumps(data, separators=(",", ":"), default=str)


def _passage(row: ChunkRow) -> dict[str, Any]:
    filed = row.filed_at.date().isoformat() if row.filed_at else None
    return {
        "ref": row.ref,
        "company": row.entity_name,
        "fiscal_year": row.fiscal_year,
        "section": row.section_title or row.section,
        "source": f"{row.doc_type} {row.document_external_id} filed {filed}",
        "text": row.text,
    }


@dataclass
class TextTools:
    """What search_text needs. Models load on first use, so numeric questions stay fast."""

    sections: tuple[SectionSpec, ...]
    load_models: Callable[[], tuple[Embedder, Reranker | None]]
    config: SearchConfig = field(default_factory=SearchConfig)
    _models: tuple[Embedder, Reranker | None] | None = None

    def models(self) -> tuple[Embedder, Reranker | None]:
        if self._models is None:
            self._models = self.load_models()
        return self._models

    def section_names(self, phrase: str | None) -> list[str] | None:
        """The pack section a phrase names, e.g. 'md&a' -> ['item_7']. None means all."""
        if phrase is None or not phrase.strip():
            return None
        wanted = phrase.strip().lower()
        for s in self.sections:
            words = {s.name, s.title.lower(), *(a.lower() for a in s.aliases)}
            if s.index and (wanted in words or wanted in s.title.lower()):
                return [s.name]
        known = sorted({a for s in self.sections if s.index for a in s.aliases})
        raise UnresolvedName(f"unknown section {phrase!r}; use one of: {', '.join(known)}")


class AgentTools:
    """Runs tool calls for one request against the read-only data path."""

    def __init__(
        self,
        conn: psycopg.Connection,
        pack_id: str,
        limits: QueryLimits,
        request_id: UUID | None = None,
        text: TextTools | None = None,
        question: str | None = None,
    ) -> None:
        self.conn = conn
        self.pack_id = pack_id
        self.limits = limits
        self.request_id = request_id
        self.text = text
        self.question = question  # the user's own words, also used to search and rerank
        self._resolutions: list[float] = []  # name-match scores of the current call

    @staticmethod
    def _error(message: str) -> ToolOutcome:
        return ToolOutcome(_json({"error": message}), error=True)

    def _entity(self, name: str) -> int:
        candidates = resolve_entity(self.conn, self.pack_id, name, self.limits)
        choice = unambiguous(candidates)
        if choice is None:
            if not candidates:
                raise UnresolvedName(f"no company matches {name!r}")
            names = ", ".join(c.name for c in candidates)
            raise UnresolvedName(
                f"company {name!r} is ambiguous ({names}); use a more specific name"
            )
        self._resolutions.append(choice.score)
        return choice.entity_id

    def _concept(self, phrase: str) -> int:
        candidates = resolve_concept(self.conn, self.pack_id, phrase, self.limits)
        choice = unambiguous(candidates)
        if choice is None:
            if not candidates:
                raise UnresolvedName(f"no figure matches {phrase!r}")
            names = ", ".join(c.name.replace("_", " ") for c in candidates)
            raise UnresolvedName(
                f"figure {phrase!r} is ambiguous ({names}); use one of these names"
            )
        self._resolutions.append(choice.score)
        return choice.concept_id

    def run(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        self._resolutions = []
        outcome = self._run_safely(name, args)
        if self._resolutions:
            outcome.signals["min_resolution"] = min(self._resolutions)
        return outcome

    def _run_safely(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        try:
            return self._run(name, args)
        except (ValidationError, ValueError, CalculationError, UnresolvedName) as exc:
            return ToolOutcome(_json({"error": str(exc)[:500]}), error=True)
        except psycopg.Error as exc:
            return ToolOutcome(
                _json({"error": f"query failed: {exc.__class__.__name__}"}), error=True
            )

    def _run(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        if name == "lookup_fact":
            a = LookupFact.model_validate(args)
            entity, concept = self._entity(a.company), self._concept(a.concept)
            params = LookupParams(
                entity_id=entity,
                concept_id=concept,
                fiscal_year=a.fiscal_year,
                fiscal_period=a.fiscal_period,  # pyright: ignore[reportArgumentType]
            )
        elif name == "fact_time_series":
            a = FactTimeSeries.model_validate(args)
            entity, concept = self._entity(a.company), self._concept(a.concept)
            params = TimeSeriesParams(
                entity_id=entity,
                concept_id=concept,
                from_year=a.from_year,
                to_year=a.to_year,
                fiscal_period=a.fiscal_period,  # pyright: ignore[reportArgumentType]
            )
        elif name == "compare_entities":
            a = CompareEntities.model_validate(args)
            params = CompareEntitiesParams(
                entity_ids=[self._entity(c) for c in a.companies],
                concept_id=self._concept(a.concept),
                from_year=a.from_year,
                to_year=a.to_year,
                fiscal_period=a.fiscal_period,  # pyright: ignore[reportArgumentType]
            )
        elif name == "calculate":
            a = Calculate.model_validate(args)
            result = calculate(self.conn, a.expression, a.inputs, self.limits, self.request_id)
            body = {
                "ref": result.ref,
                "value": str(result.value),
                "display": _display(result.value, result.unit),
                "unit": result.unit,
                "expression": result.expression,
                "inputs": result.inputs,
            }
            return ToolOutcome(_json(body), refs=[result.ref])
        elif name == "search_text":
            return self._search_text(SearchText.model_validate(args))
        else:
            return ToolOutcome(_json({"error": f"unknown tool {name!r}"}), error=True)

        result = run_template(self.conn, params, self.limits)
        facts = [_fact(r) for r in result.rows]
        body: dict[str, Any] = {"facts": facts}
        if not facts:
            body["note"] = "no matching facts; do not guess a value"
        if result.truncated:
            body["note"] = "more rows exist than shown"
        return ToolOutcome(_json(body), refs=[r.ref for r in result.rows])

    def _search_text(self, a: SearchText) -> ToolOutcome:
        if self.text is None:
            return self._error("document text search is not available")
        entity = self._entity(a.company)
        sections = self.text.section_names(a.section)
        # Keep a year filter only if the user's question names that year: small models invent
        # one ("fiscal 2022") for questions that name none, and then find nothing.
        fiscal_year = a.fiscal_year
        if self.question is not None and fiscal_year is not None:
            asked = {int(y) for y in re.findall(r"\b(?:19|20)\d\d\b", self.question)}
            if fiscal_year not in asked:
                fiscal_year = None
        embedder, reranker = self.text.models()
        rows = search_passages(
            self.conn,
            embedder,
            reranker,
            pack_id=self.pack_id,
            entity_id=entity,
            query=a.query,
            fiscal_year=fiscal_year,
            sections=sections,
            limits=self.limits,
            config=self.text.config,
            extra_queries=[self.question] if self.question else (),
            rerank_query=self.question,
        )
        body: dict[str, Any] = {"passages": [_passage(r) for r in rows]}
        if not rows:
            body["note"] = "no matching passages; try other words or another fiscal_year"
        return ToolOutcome(_json(body), refs=[r.ref for r in rows])

"""Load cited evidence for the verifier: facts, calculations (recomputed from their inputs)
and document passages.

Reads only through the read-only templates. No LangChain or LangGraph imports.
"""

import re
from collections.abc import Iterable
from decimal import Decimal

import psycopg

from verified_rag.refs import RefError, parse_ref
from verified_rag.store.db import QueryLimits
from verified_rag.store.templates import (
    CalculationRow,
    ChunkRow,
    FactRow,
    calculations_by_id,
    chunks_by_id,
    entities_by_id,
    facts_by_id,
)
from verified_rag.tools.calculator import CalculationError, Operand, evaluate
from verified_rag.verify.verifier import AnyEvidence, Evidence, Passage

MAX_DEPTH = 5  # calculations built on calculations
_YEAR = re.compile(r"\b(199\d|20\d\d)\b")


class EvidenceError(RuntimeError):
    pass


def load_evidence(
    conn: psycopg.Connection, refs: Iterable[str], limits: QueryLimits
) -> dict[str, AnyEvidence]:
    """Evidence for every valid reference in ``refs``. Unknown references are left out.

    A calculation whose stored result doesn't match a fresh recomputation raises
    ``EvidenceError``: the verifier must not run on tampered or stale results.
    """
    facts: dict[int, FactRow] = {}
    calcs: dict[int, CalculationRow] = {}
    chunks: dict[int, ChunkRow] = {}
    pending = {r.strip() for r in refs}
    chunk_ids = set[int]()
    for text in pending:
        try:
            ref = parse_ref(text)
        except RefError:
            continue
        if ref.kind == "chunk":
            chunk_ids.add(ref.id)
    if chunk_ids:
        chunks = chunks_by_id(conn, sorted(chunk_ids), limits)
    for _ in range(MAX_DEPTH + 1):
        fact_ids, calc_ids = set[int](), set[int]()
        for text in pending:
            try:
                ref = parse_ref(text)
            except RefError:
                continue
            if ref.kind == "fact":
                fact_ids.add(ref.id)
            elif ref.kind == "calc":
                calc_ids.add(ref.id)
        fact_ids -= facts.keys()
        calc_ids -= calcs.keys()
        if not fact_ids and not calc_ids:
            break
        if fact_ids:
            facts.update(facts_by_id(conn, sorted(fact_ids), limits))
        new_calcs = calculations_by_id(conn, sorted(calc_ids), limits) if calc_ids else {}
        calcs.update(new_calcs)
        pending = {ref for c in new_calcs.values() for ref in c.input_refs.values()}
    else:
        raise EvidenceError("calculations nested too deeply")

    entity_ids = sorted(
        {f.entity_id for f in facts.values()} | {c.entity_id for c in chunks.values()}
    )
    entities = entities_by_id(conn, entity_ids, limits) if entity_ids else {}

    def names(fact: FactRow | ChunkRow) -> frozenset[str]:
        row = entities.get(fact.entity_id)
        raw = [fact.entity_name, *(row.aliases if row else [])]
        return frozenset(n.lower() for n in raw if n)

    def years(fact: FactRow) -> frozenset[int]:
        found = {fact.period_end.year}
        if fact.fiscal_year is not None:
            found.add(fact.fiscal_year)
        return frozenset(found)

    out: dict[str, AnyEvidence] = {}
    for chunk in chunks.values():
        chunk_years = {int(y) for y in _YEAR.findall(chunk.text)}
        if chunk.fiscal_year is not None:
            chunk_years.add(chunk.fiscal_year)
        out[chunk.ref] = Passage(
            ref=chunk.ref,
            text=chunk.text,
            years=frozenset(chunk_years),
            entity_names=names(chunk),
            description=f"{chunk.entity_name} {chunk.doc_type} FY{chunk.fiscal_year},"
            f" {chunk.section_title or chunk.section}",
            section=chunk.section,
        )
    for fact in facts.values():
        out[fact.ref] = Evidence(
            ref=fact.ref,
            value=fact.scaled_value,
            unit=fact.unit,
            years=years(fact),
            entity_names=names(fact),
            description=f"{fact.entity_name} {fact.concept_name} FY{fact.fiscal_year}"
            f" {fact.fiscal_period or ''}".strip(),
            concepts=frozenset({fact.concept_name}),
        )

    def build_calc(calc: CalculationRow, depth: int) -> Evidence:
        done = out.get(calc.ref)
        if isinstance(done, Evidence):
            return done
        if depth > MAX_DEPTH:
            raise EvidenceError("calculations nested too deeply")
        operands: dict[str, Operand] = {}
        inputs: list[Evidence] = []
        for name, ref_text in calc.input_refs.items():
            ref = parse_ref(ref_text)
            if ref.kind == "fact":
                found = out.get(ref_text)
                if not isinstance(found, Evidence):
                    raise EvidenceError(f"{calc.ref} uses missing {ref_text}")
                ev = found
                fact = facts[ref.id]
                period = fact.period_type
            else:
                inner = calcs.get(ref.id)
                if inner is None:
                    raise EvidenceError(f"{calc.ref} uses missing {ref_text}")
                ev = build_calc(inner, depth + 1)
                period = inner.period_type
            inputs.append(ev)
            operands[name] = Operand(ref_text, ev.value, ev.unit, period)
        try:
            fresh = evaluate(calc.expression, operands)
        except CalculationError as exc:
            raise EvidenceError(f"{calc.ref} no longer evaluates: {exc}") from exc
        if fresh.value != Decimal(calc.result) or fresh.unit != (calc.unit or "pure"):
            raise EvidenceError(f"{calc.ref} stored result differs from recomputation")
        ev = Evidence(
            ref=calc.ref,
            value=fresh.value,
            unit=fresh.unit,
            years=frozenset[int]().union(*(i.years for i in inputs)),
            entity_names=frozenset[str]().union(*(i.entity_names for i in inputs)),
            description=f"{calc.expression} with "
            + ", ".join(f"{k}={v}" for k, v in calc.input_refs.items()),
            concepts=frozenset[str]().union(*(i.concepts for i in inputs)),
        )
        out[calc.ref] = ev
        return ev

    for calc in calcs.values():
        build_calc(calc, 0)
    return out

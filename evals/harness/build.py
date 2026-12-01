"""Build eval sets from their sources. Expected values come from the database, never from memory."""

import random
from pathlib import Path
from typing import Any, cast

import psycopg
import yaml

from evals.harness import questions as smoke_questions
from evals.harness.financebench import FinanceBenchSubset, Scope
from evals.harness.financebench import download as download_financebench
from evals.harness.financebench import load as load_financebench
from evals.harness.retrieval import build as build_retrieval_questions
from evals.harness.sets import SETS_DIR, EvalQuestion, Expected
from verified_rag.packs.interface import Pack
from verified_rag.store.db import QueryLimits
from verified_rag.store.templates import LookupParams, run_template
from verified_rag.tools.calculator import Operand, evaluate
from verified_rag.tools.resolve import resolve_concept, resolve_entity, unambiguous

TEXT_ASKABLE = {"revenue_why", "cyber", "fx", "competition", "legal", "rates"}
TEXT_FALSE_PREMISES = [
    "What does {c} say about its plans to build a base on the Moon?",
    "Why did {c} decide to stop selling products in Antarctica?",
]


class BuildError(RuntimeError):
    pass


def friendly_names(pack: Pack) -> dict[str, str]:
    return {e.ref.upper(): (e.aliases[0] if e.aliases else e.ref) for e in pack.spec.entities}


# --- smoke (M2) ----------------------------------------------------------------------------------


def build_smoke(
    conn: psycopg.Connection, pack: Pack, limits: QueryLimits, seed: int = 7
) -> list[EvalQuestion]:
    out: list[EvalQuestion] = []
    for q in smoke_questions.build(conn, pack.spec.id, limits, seed=seed):
        if q.kind == "refuse":
            out.append(EvalQuestion(id=q.id, source="smoke", kind="refuse", question=q.text))
            continue
        expected = Expected(value=q.expected, unit=q.unit, source="facts table at build time")
        out.append(
            EvalQuestion(id=q.id, source="smoke", kind="figure", question=q.text, expected=expected)
        )
    return out


# --- text (M3) -----------------------------------------------------------------------------------


def build_text(
    conn: psycopg.Connection,
    pack: Pack,
    seed: int = 7,
    answerable: int = 8,
    false_premises: int = 2,
) -> list[EvalQuestion]:
    """The M3 text eval's questions: spread across companies and templates, deterministic."""
    names = friendly_names(pack)
    rng = random.Random(seed)  # noqa: S311 - sampling questions, not security
    pool = [
        q
        for q in build_retrieval_questions(conn, pack.spec.id, names)
        if q.id.split("-", 1)[1] in TEXT_ASKABLE
    ]
    rng.shuffle(pool)
    picked: list[Any] = []
    used = set[str]()
    for q in pool:
        key = q.id.split("-", 1)[1]
        if q.ticker in used or key in {x.id.split("-", 1)[1] for x in picked[-2:]}:
            continue
        picked.append(q)
        used.add(q.ticker)
        if len(picked) == answerable:
            break
    tickers = sorted(names)
    rng.shuffle(tickers)
    out = [
        EvalQuestion(
            id=q.id,
            source="text",
            kind="reason",
            question=q.text,
            expected=Expected(sections=sorted(q.sections), source="10-K item structure"),
            company=q.ticker,
            fiscal_year=q.fiscal_year,
        )
        for q in picked
    ]
    for i, ticker in enumerate(tickers[:false_premises]):
        text = TEXT_FALSE_PREMISES[i % len(TEXT_FALSE_PREMISES)].format(c=names[ticker])
        out.append(
            EvalQuestion(
                id=f"{ticker}-false-premise",
                source="text",
                kind="refuse",
                question=text,
                company=ticker,
                notes="false premise",
            )
        )
    return out


# --- golden --------------------------------------------------------------------------------------


def _lookup(
    conn: psycopg.Connection, pack: Pack, limits: QueryLimits, spec: dict[str, Any]
) -> tuple[Operand, str]:
    entity = unambiguous(resolve_entity(conn, pack.spec.id, str(spec["company"]), limits))
    concept = unambiguous(resolve_concept(conn, pack.spec.id, str(spec["concept"]), limits))
    if entity is None or concept is None:
        raise BuildError(f"can't resolve {spec}")
    rows = run_template(
        conn,
        LookupParams(
            entity_id=entity.entity_id,
            concept_id=concept.concept_id,
            fiscal_year=int(spec["year"]),
            fiscal_period=spec.get("period", "FY"),
        ),
        limits,
    ).rows
    if len(rows) != 1:
        raise BuildError(f"{spec}: expected exactly one fact, found {len(rows)}")
    row = rows[0]
    return Operand(row.ref, row.scaled_value, row.unit, row.period_type), row.ref


def build_golden(
    conn: psycopg.Connection, pack: Pack, limits: QueryLimits, spec_path: Path | None = None
) -> list[EvalQuestion]:
    path = spec_path or SETS_DIR / "golden.yaml"
    items = cast(list[dict[str, Any]], yaml.safe_load(path.read_text(encoding="utf-8")))
    out: list[EvalQuestion] = []
    for item in items:
        expected: Expected | None = None
        if "lookup" in item:
            operand, ref = _lookup(conn, pack, limits, item["lookup"])
            expected = Expected(value=operand.value, unit=operand.unit, source=ref)
        elif "calc" in item:
            calc = item["calc"]
            operands: dict[str, Operand] = {}
            refs: list[str] = []
            for name, spec in calc["inputs"].items():
                operands[name], ref = _lookup(conn, pack, limits, spec)
                refs.append(f"{name}={ref}")
            result = evaluate(str(calc["expression"]), operands)
            expected = Expected(
                value=result.value,
                unit=result.unit,
                source=f"{calc['expression']} with {', '.join(refs)}",
            )
        elif "sections" in item:
            expected = Expected(sections=list(item["sections"]), source="10-K item structure")
        out.append(
            EvalQuestion(
                id=str(item["id"]),
                source="golden",
                kind=item["kind"],
                question=str(item["question"]),
                expected=expected,
                notes=str(item.get("notes", "")).strip(),
            )
        )
    return out


# --- FinanceBench --------------------------------------------------------------------------------


def build_financebench(raw_dir: Path, pack: Pack, scope: Scope = "ours") -> FinanceBenchSubset:
    return load_financebench(download_financebench(raw_dir), pack.spec, scope)

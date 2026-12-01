"""FinanceBench (Patronus AI) as an eval set: the acceptance test in design.md section 11.

The open-source sample has 150 questions with human-verified answers. It is CC BY-NC 4.0, so
it is downloaded at run time into the gitignored raw store, never committed.

Scope (configurable, ``--scope``):
- ``ours``: questions about the pack's companies whose source is a 10-K (development default);
- ``all-10k``: every 10-K question. Companies missing from the pack are reported as excluded,
  so the exclusion list shows what to ingest for a full run.

Each kept question becomes an ``EvalQuestion``:
- ``metrics-generated`` questions with a single numeric answer are *figure* questions, graded by
  a 1% tolerance match (FinanceBench answers are rounded; "$1577.00" with "in USD millions" in
  the question means 1,577,000,000);
- everything else is a *reason* question, graded against the reference answer by the grader.

Every excluded question is listed with its reason, so the subset is explicit (design.md 11).
"""

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import httpx

from evals.harness.sets import EvalQuestion, Expected
from verified_rag.packs.interface import PackSpec
from verified_rag.verify.numbers import find_numbers

URL = (
    "https://huggingface.co/datasets/PatronusAI/financebench/resolve/main/financebench_merged.jsonl"
)
TOLERANCE = Decimal("0.01")
Scope = Literal["ours", "all-10k"]

# FinanceBench company names that differ from the pack's aliases.
_NAME_FIXES = {"amd": "advanced micro devices"}
_SCALE = re.compile(r"\bin (?:usd |us\$ |\$ ?)?(thousands|millions|billions)\b", re.IGNORECASE)
_SCALES = {"thousands": Decimal("1e3"), "millions": Decimal("1e6"), "billions": Decimal("1e9")}


@dataclass
class FinanceBenchSubset:
    questions: list[EvalQuestion]
    excluded: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])  # (id, why)


def download(raw_dir: Path) -> Path:
    """The dataset file, downloaded once into ``raw_dir``."""
    path = raw_dir / "benchmarks" / "financebench" / "financebench_merged.jsonl"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        response = httpx.get(URL, follow_redirects=True, timeout=60)
        response.raise_for_status()
        path.write_bytes(response.content)
    return path


def _ticker_for(company: str, spec: PackSpec) -> str | None:
    wanted = _NAME_FIXES.get(company.lower(), company.lower())
    for entity in spec.entities:
        names = {entity.ref.lower(), *(a.lower() for a in entity.aliases)}
        if wanted in names:
            return entity.ref.upper()
    return None


def _numeric_answer(question: str, answer: str) -> Expected | None:
    """A single number in the reference answer, scaled by the question's unit hint."""
    numbers = [n for n in find_numbers(answer) if not n.is_year]
    if len(numbers) != 1 or len(answer.split()) > 4:
        return None
    n = numbers[0]
    if n.percent:
        return Expected(value=n.value, unit="percent", tolerance=TOLERANCE, answer=answer)
    scale = Decimal(1)
    hint = _SCALE.search(question)
    if hint and n.scale == 1:
        scale = _SCALES[hint.group(1).lower()]
    value = -n.amount if n.negative and n.amount > 0 else n.amount
    unit = "USD" if n.currency or "usd" in question.lower() else "number"
    return Expected(value=value * scale, unit=unit, tolerance=TOLERANCE, answer=answer)


def load(path: Path, spec: PackSpec, scope: Scope = "ours") -> FinanceBenchSubset:
    rows: list[dict[str, Any]] = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line
    ]
    subset = FinanceBenchSubset(questions=[])
    for row in rows:
        qid = str(row["financebench_id"])
        company = str(row["company"])
        ticker = _ticker_for(company, spec)
        if row.get("doc_type") != "10k":
            subset.excluded.append((qid, f"source is a {row.get('doc_type')}, not a 10-K"))
            continue
        if ticker is None:
            why = "company not in the pack" if scope == "all-10k" else "outside 'ours' scope"
            subset.excluded.append((qid, f"{company}: {why}"))
            continue
        question, answer = str(row["question"]), str(row["answer"])
        expected = None
        if row.get("question_type") == "metrics-generated":
            expected = _numeric_answer(question, answer)
        kind: Literal["figure", "reason"] = "figure" if expected is not None else "reason"
        if expected is None:
            expected = Expected(answer=answer)
        subset.questions.append(
            EvalQuestion(
                id=f"fb-{qid}",
                source="financebench",
                kind=kind,
                question=question,
                expected=expected,
                company=ticker,
                fiscal_year=int(row["doc_period"]) if row.get("doc_period") else None,
                notes=f"{row.get('question_type')}; doc {row.get('doc_name')}",
            )
        )
    return subset


def needed_filings(subset: FinanceBenchSubset) -> dict[str, list[int]]:
    """Ticker -> the fiscal years whose 10-K text the kept questions need."""
    out: dict[str, set[int]] = {}
    for q in subset.questions:
        if q.company and q.fiscal_year:
            out.setdefault(q.company, set()).add(q.fiscal_year)
    return {t: sorted(years) for t, years in sorted(out.items())}


def prepare(scope: Scope = "ours") -> int:
    """Ingest the text of every 10-K the FinanceBench subset needs (facts are already there)."""
    from verified_rag.config import get_settings
    from verified_rag.ingest.text_pipeline import ingest_text
    from verified_rag.packs.interface import PackContext
    from verified_rag.packs.loader import load_pack
    from verified_rag.store.db import connect
    from verified_rag.text.models import FastEmbedder

    settings = get_settings()
    pack = load_pack("finance", settings.packs_dir)
    assert pack.spec.text is not None  # noqa: S101 - the finance pack has a text path
    subset = load(download(settings.raw_dir), pack.spec, scope)
    needed = needed_filings(subset)
    print(f"{len(subset.questions)} questions need: {needed}", flush=True)
    embedder = FastEmbedder(settings.embedding_model, settings.model_cache_dir)
    ctx = PackContext(
        raw_dir=settings.raw_dir / pack.spec.id,
        document_types=frozenset(pack.spec.text.document_types),
    )
    failed = 0
    with connect(settings.database_url) as conn:
        for ticker, years in needed.items():
            entity = next(e for e in pack.spec.entities if e.ref.upper() == ticker)
            report = ingest_text(conn, pack, ctx, embedder, [entity], fiscal_years=years,
                                 progress=lambda line: print(line, flush=True))  # fmt: skip
            found = {r.fiscal_year for r in report.results}
            missing = sorted(set(years) - found)
            if missing:
                print(f"  {ticker}: no 10-K in the database for fiscal {missing}", flush=True)
            failed += sum(not r.ok for r in report.results) + len(missing)
    return 1 if failed else 0


if __name__ == "__main__":
    import sys

    sys.exit(prepare(sys.argv[1] if len(sys.argv) > 1 else "ours"))  # type: ignore[arg-type]

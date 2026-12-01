"""Eval sets: one question format for every source (design.md section 11, question sources).

Sets:
- ``smoke``: figure questions generated from the facts table, plus refusals (M2);
- ``text``: "why/how" questions from the retrieval templates, plus false premises (M3);
- ``golden``: hand-written hard cases; expected values come from the database at build time,
  never from memory (``evals/sets/golden.yaml``);
- ``financebench``: the public benchmark (``evals/harness/financebench.py``).

A built set is frozen to ``evals/sets/<name>.jsonl`` when it is recorded, so a replay (and CI)
asks exactly the same questions without needing the database that generated them.
FinanceBench sets are frozen under the gitignored raw store instead, because of its license.
"""

import json
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

SETS_DIR = Path(__file__).resolve().parent.parent / "sets"

Kind = Literal["figure", "reason", "refuse"]


class Expected(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    value: Decimal | None = None  # figure questions: the full value (scaled)
    unit: str | None = None  # "USD", "pure" (ratios), "percent", "USD/shares", "number"
    tolerance: Decimal | None = None  # relative; None means the verifier's written-precision rule
    sections: list[str] | None = None  # reason questions: where the answer should come from
    answer: str | None = None  # a reference answer, for the grader
    source: str = ""  # where the expected value came from, e.g. "f_69552" or "FinanceBench"


class EvalQuestion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    source: str
    kind: Kind
    question: str
    expected: Expected | None = None
    company: str | None = None
    fiscal_year: int | None = None
    notes: str = ""


def save_set(path: Path, questions: list[EvalQuestion]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [q.model_dump_json(exclude_defaults=True) for q in questions]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_set(path: Path) -> list[EvalQuestion]:
    return [
        EvalQuestion.model_validate(json.loads(line))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

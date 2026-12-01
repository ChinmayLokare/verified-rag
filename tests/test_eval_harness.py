"""The M4 eval harness: replay store, grading, FinanceBench parsing. No database, no model."""

# pyright: reportPrivateUsage=false
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from evals.harness.eval import grade
from evals.harness.financebench import _numeric_answer, _ticker_for
from evals.harness.grade import grade_figure
from evals.harness.replay import (
    ReplayChatModel,
    ReplayJudge,
    ReplayMiss,
    ReplayStore,
    ReplayTools,
    replay_evidence,
)
from evals.harness.sets import EvalQuestion, Expected, load_set, save_set
from langchain_core.messages import AIMessage, HumanMessage

from tests.text_fakes import FixedJudge
from verified_rag.agent.graph import CitedClaim, Outcome
from verified_rag.agent.tools import ToolOutcome
from verified_rag.packs.interface import PackSpec
from verified_rag.verify.verifier import Evidence, Passage

# --- replay store --------------------------------------------------------------------------------


class _Echo:
    """A stand-in chat model: replies with a fixed tool call and counts its calls."""

    def __init__(self) -> None:
        self.calls = 0

    def bind_tools(self, tools: Any, **kwargs: Any) -> "_Echo":
        return self

    def invoke(self, messages: Any) -> AIMessage:
        self.calls += 1
        call = {"name": "lookup_fact", "args": {"company": "Example Corp"}, "id": "x1"}
        return AIMessage("", tool_calls=[call])


def test_model_reply_is_recorded_then_replayed(tmp_path: Path) -> None:
    store = ReplayStore(tmp_path / "s.json")
    inner = _Echo()
    recorder = ReplayChatModel(model_id="m", mode="record", store=store, inner=inner)
    messages = [HumanMessage("Question: revenue?")]
    first = recorder.bind_tools([]).invoke(messages)
    again = recorder.bind_tools([]).invoke(messages)
    assert inner.calls == 1  # the second call was served from the store
    assert first.tool_calls[0]["name"] == again.tool_calls[0]["name"] == "lookup_fact"
    store.save()

    replayer = ReplayChatModel(model_id="m", mode="replay", store=ReplayStore(store.path))
    replayed = replayer.bind_tools([]).invoke(messages)
    assert replayed.tool_calls[0]["args"] == {"company": "Example Corp"}
    with pytest.raises(ReplayMiss):
        replayer.bind_tools([]).invoke([HumanMessage("a different question")])


def test_tools_evidence_and_judge_round_trip(tmp_path: Path) -> None:
    store = ReplayStore(tmp_path / "s.json")

    class Tools:
        def run(self, name: str, args: dict[str, Any]) -> ToolOutcome:
            return ToolOutcome('{"facts":[]}', ["f_1"], False)

    fact = Evidence("f_1", Decimal("1200"), "USD", frozenset({2024}), frozenset({"x"}), "d")
    passage = Passage("chunk_2", "text", frozenset({2024}), frozenset({"x"}), "p", "item_7")

    def loader(refs: list[str]) -> dict[str, Any]:
        return {"f_1": fact, "chunk_2": passage}

    ReplayTools(Tools(), store, "record", "q").run("lookup_fact", {"a": 1})
    replay_evidence(loader, store, "record")(["f_1", "chunk_2"])
    ReplayJudge(FixedJudge("supported", "a quote"), store, "record")("claim", "passage")
    store.save()

    again = ReplayStore(store.path)
    out = ReplayTools(None, again, "replay", "q").run("lookup_fact", {"a": 1})
    assert out.refs == ["f_1"]
    loaded = replay_evidence(None, again, "replay")(["chunk_2", "f_1"])  # order-insensitive
    assert loaded == {"f_1": fact, "chunk_2": passage}
    verdict = ReplayJudge(None, again, "replay")("claim", "passage")
    assert (verdict.label, verdict.quote) == ("supported", "a quote")
    with pytest.raises(ReplayMiss):
        ReplayTools(None, again, "replay", "another question").run("lookup_fact", {"a": 1})


def test_prune_keeps_only_used_entries(tmp_path: Path) -> None:
    store = ReplayStore(tmp_path / "s.json")
    store.put("tool", "old", {"x": 1})
    store.save()
    again = ReplayStore(store.path)
    again.put("tool", "new", {"x": 2})
    again.save(prune=True)
    assert set(ReplayStore(store.path).data["tool"]) == {"new"}


# --- sets and grading ----------------------------------------------------------------------------


def test_set_round_trip(tmp_path: Path) -> None:
    q = EvalQuestion(
        id="g1",
        source="golden",
        kind="figure",
        question="What was Example Corp's revenue in fiscal 2024?",
        expected=Expected(value=Decimal("1200000000"), unit="USD", source="f_7"),
    )
    save_set(tmp_path / "s.jsonl", [q])
    assert load_set(tmp_path / "s.jsonl") == [q]


@pytest.mark.parametrize(
    ("answer", "value", "unit", "tolerance", "ok"),
    [
        ("Revenue was $1.58 billion.", "1577000000", "USD", "0.01", True),
        ("Revenue was $1.68 billion.", "1577000000", "USD", "0.01", False),
        ("Operating income grew 65.4%.", "65.4", "percent", "0.01", True),
        ("The ratio was 0.66.", "0.66", "number", "0.01", True),
        ("The ratio was 0.71.", "0.66", "number", "0.01", False),
        ("A loss of -$2.3 million.", "-2300000", "USD", "0.01", True),
        ("Revenue was $51.36 billion.", "51362000000", "USD", None, True),  # written precision
        ("Revenue was $51.2 billion.", "51362000000", "USD", None, False),
    ],
)
def test_grade_figure(answer: str, value: str, unit: str, tolerance: str | None, ok: bool) -> None:
    tol = Decimal(tolerance) if tolerance else None
    assert grade_figure(answer, Decimal(value), unit, tol) is ok


def _outcome(status: str, text: str | None = None, sections: list[str] | None = None) -> Outcome:
    claims = [CitedClaim(text="c", evidence=["chunk_1"], sources=[], sections=sections or [])]
    return Outcome(status=status, answer_text=text, claims=claims if sections else [])  # type: ignore[arg-type]


def test_grade_kinds() -> None:
    refuse = EvalQuestion(id="r", source="t", kind="refuse", question="q")
    assert grade(refuse, _outcome("refused"), None)[0] == "correct_refusal"
    assert grade(refuse, _outcome("answered", "x"), None)[0] == "wrong_answered"

    reason = EvalQuestion(
        id="w", source="t", kind="reason", question="why?", expected=Expected(sections=["item_7"])
    )
    assert grade(reason, _outcome("answered", "x", ["item_7"]), None)[0] == "correct"
    assert grade(reason, _outcome("answered", "x", ["item_1a"]), None)[0] == "wrong_section"
    assert grade(reason, _outcome("refused"), None)[0] == "refused"

    graded = EvalQuestion(
        id="g", source="t", kind="reason", question="why?", expected=Expected(answer="ref")
    )

    def grader(question: str, reference: str, answer: str) -> tuple[Any, str]:
        return ("incorrect", "contradicts") if "wrong" in answer else ("correct", "")

    assert grade(graded, _outcome("answered", "a wrong claim"), grader)[0] == "wrong"
    assert grade(graded, _outcome("answered", "a fine claim"), grader)[0] == "correct"


# --- FinanceBench parsing ------------------------------------------------------------------------


def test_financebench_numbers_take_the_questions_scale() -> None:
    capex = _numeric_answer("What is the FY2018 capex (in USD millions) for 3M?", "$1577.00")
    assert capex is not None
    assert (capex.value, capex.unit) == (Decimal("1577000000"), "USD")
    ppe = _numeric_answer("net PPNE for 3M? Answer in USD billions.", "$8.70")
    assert ppe is not None
    assert ppe.value == Decimal("8.7e9")
    pct = _numeric_answer("year-over-year change in percent?", "65.4%")
    assert pct is not None
    assert (pct.value, pct.unit) == (Decimal("65.4"), "percent")
    assert _numeric_answer("Is 3M capital-intensive?", "No, the company manages capex well") is None


def test_financebench_company_names(finance_spec: PackSpec) -> None:
    assert _ticker_for("AMD", finance_spec) == "AMD"
    assert _ticker_for("Johnson & Johnson", finance_spec) == "JNJ"
    assert _ticker_for("Boeing", finance_spec) is None


def test_repeated_identical_tool_calls_keep_their_own_results(tmp_path: Path) -> None:
    """Two identical `calculate` calls return different calc_N refs; replay must keep both."""
    store = ReplayStore(tmp_path / "s.json")
    counter = iter(range(100, 200))

    class Calc:
        def run(self, name: str, args: dict[str, Any]) -> ToolOutcome:
            ref = f"calc_{next(counter)}"
            return ToolOutcome(f'{{"ref":"{ref}"}}', [ref], False)

    recorder = ReplayTools(Calc(), store, "record", "q")
    first = recorder.run("calculate", {"expression": "a", "inputs": {"a": "f_1"}})
    second = recorder.run("calculate", {"expression": "a", "inputs": {"a": "f_1"}})
    assert first.refs != second.refs
    replayer = ReplayTools(None, store, "replay", "q")
    assert replayer.run("calculate", {"expression": "a", "inputs": {"a": "f_1"}}).refs == first.refs
    assert (
        replayer.run("calculate", {"expression": "a", "inputs": {"a": "f_1"}}).refs == second.refs
    )

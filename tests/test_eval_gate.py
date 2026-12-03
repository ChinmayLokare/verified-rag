"""The CI eval gate (design.md 11): replay recorded eval sets; fail if quality drops.

Replay needs no model and no SEC data, so it runs in CI on every push. If a code change makes
the system answer differently (say, a laxer verifier lets a wrong number through), the replayed
grades change and this fails. If a change alters what the model would be sent, the replay
misses and this fails with "re-record": run `python -m evals.harness.eval --set <name>
--mode record` locally and commit the updated files in evals/replay/ and evals/sets/.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from evals.harness.eval import REPLAY_DIR, replay_hooks, run_eval
from evals.harness.replay import ReplayChatModel, ReplayStore

from tests.test_agent_graph import (
    ScriptedModel,
    db,  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture
    submit,
)
from tests.test_agent_graph import call as tool_call
from verified_rag.agent.ask import ask
from verified_rag.config import Settings
from verified_rag.verify.verifier import VerificationResult

pytestmark = pytest.mark.integration

GATED_SETS = ["golden", "smoke", "text", "calib"]


@pytest.mark.parametrize("set_name", GATED_SETS)
def test_replayed_eval_does_not_regress(set_name: str, admin_url: str) -> None:
    baseline_path = REPLAY_DIR / f"{set_name}.baseline.json"
    if not baseline_path.is_file():
        pytest.skip(f"{set_name} has not been recorded")
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    summary = run_eval(set_name, "replay", settings=Settings(database_url=admin_url)).summary()
    assert summary["stale"] == 0, "replay misses: re-record this set (see module docstring)"
    assert summary["questions"] == baseline["questions"]
    assert summary["wrong"] <= baseline["wrong"], summary["grades"]
    assert summary["correct"] >= baseline["correct"], summary["grades"]


def test_the_gate_catches_a_laxer_verifier(
    db: tuple[Settings, Any],  # noqa: F811 - pytest fixture
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Record a run where the verifier blocks a wrong number; replay it with a broken verifier."""
    settings, (conn, _, _) = db
    question = "What was Example Corp's revenue in fiscal 2024?"
    wrong = submit(
        "Example Corp's revenue in fiscal 2024 was 1,300 USD.",
        "Revenue was 1,300 USD in fiscal 2024",
    )
    lookup = tool_call("lookup_fact", company="Example Corp", concept="revenue", fiscal_year=2024)
    store = ReplayStore(tmp_path / "store.json")

    recorder = ReplayChatModel(
        model_id="scripted",
        mode="record",
        store=store,
        inner=ScriptedModel(steps=[lookup, wrong, wrong]),
    )
    recorded = ask(
        question, settings, model=recorder, conn=conn, hooks=replay_hooks(store, "record", question)
    )
    assert recorded.status == "refused"  # the real verifier blocks 1,300

    def lax(*args: Any, **kwargs: Any) -> VerificationResult:
        return VerificationResult(ok=True, checks=[], answer_problems=[])

    monkeypatch.setattr("verified_rag.agent.graph.verify", lax)
    replayer = ReplayChatModel(model_id="scripted", mode="replay", store=store)
    replayed = ask(
        question, settings, model=replayer, conn=conn, hooks=replay_hooks(store, "replay", question)
    )
    assert replayed.status == "answered"  # same model replies, broken verifier: a wrong answer
    assert "1,300" in (replayed.answer_text or "")

# pyright: reportIncompatibleMethodOverride=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# LangChain's chat-model base class is loosely typed; the stored data is plain JSON.
"""Record and replay everything a request does outside our own code (design.md 11: replay cache).

A recorded run stores, keyed by a hash of their inputs:
- every answer-model reply (key: model id, offered tools, the conversation so far),
- every tool result (key: question, tool name, arguments),
- every evidence load (key: the refs),
- every support-judge verdict (key: claim, passage),
- every eval-grader grade (key: question, reference, answer).

Replaying runs the real guard, graph, verifier and grading code against those stored results:
no model, no SEC data, no cost. So CI can tell when a code change makes the system answer
differently. If a change alters what the model would be sent (a prompt, a tool schema), the key
changes and replay stops with ``ReplayMiss``: re-record locally and commit the new store.

Modes: ``record`` reuses stored model, judge and grader replies (the slow, possibly paid parts)
and fills misses from the real ones; tools and evidence are cheap and deterministic, so record
mode always re-runs them, and a changed tool shows up in the next recording. ``replay`` never
calls anything real.
"""

import hashlib
import json
from collections.abc import Callable, Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, cast

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import ConfigDict, Field

from verified_rag.agent.tools import ToolOutcome, ToolRunner
from verified_rag.verify.verifier import (
    AnyEvidence,
    Evidence,
    Passage,
    SupportJudge,
    SupportLabel,
    SupportVerdict,
)

Mode = Literal["record", "replay"]
STORE_VERSION = 1
_SECTIONS = ("model", "tool", "evidence", "judge", "grader")


class ReplayMiss(RuntimeError):
    """A replay needed a result that was never recorded: re-record this set."""


class ReplayStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, dict[str, Any]] = {s: {} for s in _SECTIONS}
        self.used: dict[str, set[str]] = {s: set() for s in _SECTIONS}
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if raw.get("version") != STORE_VERSION:
                raise ValueError(f"{path}: replay store version {raw.get('version')}")
            for section in _SECTIONS:
                self.data[section] = dict(raw.get(section, {}))

    @staticmethod
    def key(*parts: Any) -> str:
        text = json.dumps(parts, sort_keys=True, default=str, ensure_ascii=False)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]

    def get(self, section: str, key: str) -> Any:
        found = self.data[section].get(key)
        if found is not None:
            self.used[section].add(key)
        return found

    def put(self, section: str, key: str, value: Any) -> None:
        self.data[section][key] = value
        self.used[section].add(key)

    def save(self, prune: bool = False) -> None:
        """Write sorted JSON so diffs stay small. ``prune`` drops entries this run didn't use."""
        out: dict[str, Any] = {"version": STORE_VERSION}
        for section in _SECTIONS:
            entries = self.data[section]
            if prune:
                entries = {k: v for k, v in entries.items() if k in self.used[section]}
            out[section] = dict(sorted(entries.items()))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def _fetch(store: ReplayStore, mode: str, section: str, key: str, what: str) -> Any:
    found = store.get(section, key)
    if found is None and mode == "replay":
        raise ReplayMiss(f"no recorded {what} (key {key}); re-record this eval set")
    return found


# --- answer model --------------------------------------------------------------------------------


def _message_key(message: BaseMessage) -> dict[str, Any]:
    """What identifies a message for replay. Tool-call IDs are left out: models make them up."""
    out: dict[str, Any] = {"type": message.type, "content": message.content}
    if isinstance(message, AIMessage) and message.tool_calls:
        out["tool_calls"] = [{"name": c["name"], "args": c["args"]} for c in message.tool_calls]
    return out


class ReplayChatModel(BaseChatModel):
    """Stands in for the answer model. Records replies from ``inner``, or replays them."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    model_id: str
    mode: str
    store: Any  # ReplayStore
    inner: Any = None  # the real BaseChatModel; None when replaying
    tool_names: list[str] = Field(default_factory=list[str])
    bound: Any = None  # inner with tools bound

    @property
    def _llm_type(self) -> str:
        return "replay"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "ReplayChatModel":
        names = [str(t.model_config.get("title", t.__name__)) for t in tools]
        bound = self.inner.bind_tools(tools, **kwargs) if self.inner is not None else None
        return self.model_copy(update={"tool_names": names, "bound": bound})

    def _generate(self, messages: list[BaseMessage], stop: Any = None, **kwargs: Any) -> ChatResult:
        store: ReplayStore = self.store
        key = store.key(self.model_id, self.tool_names, [_message_key(m) for m in messages])
        hit: Any = _fetch(store, self.mode, "model", key, "model reply")
        if hit is None:
            reply = (self.bound or self.inner).invoke(messages)
            hit = {
                "content": reply.content if isinstance(reply.content, str) else str(reply.content),
                "tool_calls": [
                    {"name": c["name"], "args": c["args"], "id": c.get("id") or f"call_{i}"}
                    for i, c in enumerate(reply.tool_calls)
                ],
                "usage": dict(reply.usage_metadata) if reply.usage_metadata else None,
            }
            store.put("model", key, hit)
        message = AIMessage(
            content=str(hit["content"]),
            tool_calls=hit["tool_calls"],
            usage_metadata=hit.get("usage"),
        )
        return ChatResult(generations=[ChatGeneration(message=message)])


# --- tools, evidence, judge ----------------------------------------------------------------------


class ReplayTools:
    def __init__(
        self, inner: ToolRunner | None, store: ReplayStore, mode: Mode, question: str
    ) -> None:
        self.inner, self.store, self.mode, self.question = inner, store, mode, question
        self._seen: dict[str, int] = {}

    def run(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        # The same call can happen twice in one question, with different results: each real
        # `calculate` stores a new calc_N. Counting repeats keeps each result under its own key.
        base = self.store.key(self.question, name, args)
        nth = self._seen.get(base, 0)
        self._seen[base] = nth + 1
        key = self.store.key(self.question, name, args, nth)
        hit: Any = _fetch(self.store, self.mode, "tool", key, f"{name} result")
        if self.mode == "record":  # always the real, current tool code
            hit = None
        if hit is None:
            assert self.inner is not None  # noqa: S101 - record mode always has the real tools
            outcome = self.inner.run(name, args)
            hit = {
                "content": outcome.content,
                "refs": outcome.refs,
                "error": outcome.error,
                "signals": outcome.signals,
            }
            self.store.put("tool", key, hit)
        return ToolOutcome(
            hit["content"], list(hit["refs"]), bool(hit["error"]), dict(hit.get("signals", {}))
        )


def _dump_evidence(item: AnyEvidence) -> dict[str, Any]:
    common = {
        "ref": item.ref,
        "years": sorted(item.years),
        "entity_names": sorted(item.entity_names),
        "description": item.description,
    }
    if isinstance(item, Passage):
        return {**common, "kind": "passage", "text": item.text, "section": item.section}
    return {
        **common,
        "kind": "value",
        "value": str(item.value),
        "unit": item.unit,
        "concepts": sorted(item.concepts),
    }


def _load_evidence_item(data: Mapping[str, Any]) -> AnyEvidence:
    years = frozenset(int(y) for y in data["years"])
    names = frozenset(str(n) for n in data["entity_names"])
    if data["kind"] == "passage":
        return Passage(data["ref"], data["text"], years, names, data["description"],
                       data.get("section"))  # fmt: skip
    return Evidence(data["ref"], Decimal(data["value"]), data["unit"], years, names,
                    data["description"], frozenset(data.get("concepts", [])))  # fmt: skip


def replay_evidence(
    inner: Callable[[list[str]], Mapping[str, AnyEvidence]] | None, store: ReplayStore, mode: Mode
) -> Callable[[list[str]], Mapping[str, AnyEvidence]]:
    def load(refs: list[str]) -> Mapping[str, AnyEvidence]:
        key = store.key(sorted(refs))
        hit: Any = _fetch(store, mode, "evidence", key, "evidence load")
        if mode == "record":  # always the real, current loader
            hit = None
        if hit is None:
            assert inner is not None  # noqa: S101 - record mode always has the real loader
            hit = [_dump_evidence(e) for e in inner(refs).values()]
            store.put("evidence", key, hit)
        return {item["ref"]: _load_evidence_item(item) for item in hit}

    return load


class ReplayJudge:
    def __init__(self, inner: SupportJudge | None, store: ReplayStore, mode: Mode) -> None:
        self.inner, self.store, self.mode = inner, store, mode

    def __call__(self, claim: str, passage: str) -> SupportVerdict:
        key = self.store.key(claim, passage)
        hit: Any = _fetch(self.store, self.mode, "judge", key, "support verdict")
        if hit is None:
            assert self.inner is not None  # noqa: S101 - record mode always has the real judge
            verdict = self.inner(claim, passage)
            hit = {"label": verdict.label, "quote": verdict.quote, "reason": verdict.reason}
            self.store.put("judge", key, hit)
        return SupportVerdict(cast(SupportLabel, hit["label"]), hit["quote"], hit["reason"])


class ReplayGrader:
    """Records or replays the eval grader (evals.harness.grader.AnswerGrader)."""

    def __init__(self, inner: Any, store: ReplayStore, mode: Mode, grader_id: str) -> None:
        self.inner, self.store, self.mode, self.grader_id = inner, store, mode, grader_id

    def __call__(self, question: str, reference: str, answer: str) -> tuple[Any, str]:
        key = self.store.key(self.grader_id, question, reference, answer)
        hit: Any = _fetch(self.store, self.mode, "grader", key, "grade")
        if hit is None:
            assert self.inner is not None  # noqa: S101 - record mode always has the real grader
            label, reason = self.inner(question, reference, answer)
            hit = {"label": label, "reason": reason}
            self.store.put("grader", key, hit)
        return hit["label"], hit["reason"]

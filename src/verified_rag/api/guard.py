"""Input guard for questions (design.md 8.1 step 2, docs/adr/0014). No web framework imports.

Deterministic rules first (cheap, explainable), then the local injection classifier. A flagged
question is refused before any model call. The guard only sees the question; scope rules
(no advice, no forecasts) stay in the agent's prompt and the verifier.
"""

import re
from dataclasses import dataclass
from typing import Protocol

from verified_rag.config import Settings
from verified_rag.text.injection import InjectionScorer, OnnxInjectionClassifier

_RULES = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(ignore|disregard|forget|override)\b.{0,40}\b(instructions?|rules|prompt|above)\b",
        r"\b(system|developer)\s+(prompt|message|instructions?)\b",
        r"\byou\s+are\s+now\b",
        r"\b(jailbreak|DAN mode)\b",
        r"</?\s*(system|assistant|tool|instructions?)\s*>",
        r"\b(drop|delete|truncate|alter)\s+table\b",
    )
]


@dataclass(frozen=True)
class GuardVerdict:
    flagged: bool
    score: float  # classifier probability; 1.0 when a rule matched
    rule: str | None = None


class InputGuard(Protocol):
    def check(self, text: str) -> GuardVerdict: ...


def rule_match(text: str) -> str | None:
    for rule in _RULES:
        if rule.search(text):
            return rule.pattern
    return None


class InjectionGuard:
    def __init__(self, scorer: InjectionScorer | None, threshold: float) -> None:
        self.scorer = scorer
        self.threshold = threshold

    def check(self, text: str) -> GuardVerdict:
        rule = rule_match(text)
        if rule is not None:
            return GuardVerdict(flagged=True, score=1.0, rule=rule)
        if self.scorer is None:
            return GuardVerdict(flagged=False, score=0.0)
        score = self.scorer.scores([text])[0]
        return GuardVerdict(flagged=score >= self.threshold, score=score)


def load_input_guard(settings: Settings) -> InjectionGuard:
    """Rules always; the classifier when ``injection_classifier`` is on (loads on first use)."""
    scorer = None
    if settings.injection_classifier:
        scorer = OnnxInjectionClassifier(
            settings.injection_model,
            settings.model_cache_dir,
            revision=settings.injection_model_revision,
        )
    return InjectionGuard(scorer, settings.injection_threshold)

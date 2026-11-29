"""Input guard, deterministic rules first (design.md 8.1). A model-based classifier comes later.

Returns a refusal reason, or None when the question may go to the agent.
"""

import re
from typing import Literal

MAX_QUESTION_CHARS = 1000

_OUT_OF_SCOPE = [
    # Advice phrasing only: "should I buy", not "spent to buy back shares".
    (
        re.compile(
            r"\b(should|would you|is it (a )?(good|bad|smart))\b.*\b(buy|sell|hold|invest)", re.I
        ),
        "investment advice",
    ),
    (
        re.compile(
            r"\b(invest(ment)? advice|recommend(ation)?s?|price target|undervalued|overvalued)\b",
            re.I,
        ),
        "investment advice",
    ),
    (
        re.compile(
            r"\b(forecast|predict(ion)?|projection|next (year|quarter)|will .* (be|grow|reach))\b",
            re.I,
        ),
        "a forecast",
    ),
    (re.compile(r"\b(stock|share) price\b", re.I), "market prices, which filings don't contain"),
]


def check_question(question: str) -> str | None:
    text = question.strip()
    if not text:
        return "the question is empty"
    if len(text) > MAX_QUESTION_CHARS:
        return f"the question is longer than {MAX_QUESTION_CHARS} characters"
    for pattern, what in _OUT_OF_SCOPE:
        if pattern.search(text):
            return f"this asks for {what}; I only report what filings say"
    return None


# --- question kind (M3): which tools the agent is offered --------------------------------------
# Plain English question words only; no domain terms (those live in packs).

QuestionKind = Literal["figure", "reason", "mixed"]

_REASON = re.compile(
    r"\b(why|how come|reasons?|explain\w*|drove|driv(e|en|ers?)|caus(e|ed|es)|describe\w*"
    r"|discuss\w*|says?|said|how (do|does|did|is|are|has|have|will|would|can)\b)",
    re.I,
)
_FIGURE = re.compile(
    r"\b(how (much|many)|what (was|were|is|are)\b(?! the reasons?)|percent(age)?|growth rate"
    r"|ratio|total|compare[ds]?|change (in|of)\b.*\bfrom\b.*\bto\b)",
    re.I,
)


def question_kind(question: str) -> QuestionKind:
    """``reason`` questions get the text tools only; ``figure`` questions the facts tools."""
    reason = bool(_REASON.search(question))
    figure = bool(_FIGURE.search(question))
    if reason and not figure:
        return "reason"
    if figure and not reason:
        return "figure"
    return "mixed"

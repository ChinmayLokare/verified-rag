"""Check a drafted answer against its evidence (design.md section 8.5). Pure; no frameworks.

Numeric claims are checked by code:
- every cited reference must exist and must have been returned by a tool in this request;
- every amount written in the claim must match a cited value at its written precision;
- every year written in the claim must be a year of the cited evidence;
- the claim (or the answer) must name an entity the evidence is about.

Textual claims (M3) are checked by code, then by a support judge:
- they cite passages (``chunk_``) returned in this request;
- a ``quote`` from the answer model is optional, but if given it must appear verbatim (ignoring
  case, whitespace and quote-mark style) in a cited passage, so it can't invent evidence;
- they state no amounts (figures go in numeric claims, from the facts table), and any year
  must be a year of the passage;
- the judge decides whether the passage supports the claim, and must quote it (at least
  4 words); code confirms the judge's quote is verbatim too, so the judge can't invent
  evidence either. The verified quote is shown with the answer.

Answer-level rule: every amount and year in ``answer_text`` must be covered by a claim that
passed, so no unchecked figure can ride along in the prose.

Limitation (design.md 8.5): this proves the answer matches the evidence, not that the
evidence was the right evidence for the question.
"""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from verified_rag.verify.numbers import WrittenNumber, find_numbers, matches

MIN_QUOTE_WORDS = 4
MAX_JUDGED_PASSAGES = 3  # per claim, when the agent gives no quote
MIN_OVERLAP = 0.6  # share of a textual claim's content words that must be in the passage


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=500)
    type: Literal["numeric", "textual"] | None = Field(
        default=None, description="Inferred when omitted: textual if it cites only passages"
    )
    evidence: list[str] = Field(default_factory=list[str], max_length=10)
    quote: str | None = Field(
        default=None,
        max_length=1000,
        description="Textual claims: words copied exactly from the cited passage",
    )


class DraftAnswer(BaseModel):
    """What the agent submits through ``submit_answer`` (ADR-5)."""

    model_config = ConfigDict(extra="forbid")

    answer_text: str = Field(min_length=1, max_length=3000)
    claims: list[Claim] = Field(min_length=1, max_length=20)


@dataclass(frozen=True)
class Evidence:
    """A fact or calculation, flattened for checking."""

    ref: str
    value: Decimal  # scaled
    unit: str
    years: frozenset[int]  # fiscal years and period-end years involved
    entity_names: frozenset[str]  # names and aliases, lowercase
    description: str  # e.g. "Apple Inc. revenue FY2024"
    concepts: frozenset[str] = frozenset()  # concepts it is built from, e.g. {"revenue"}


@dataclass(frozen=True)
class MetricRule:
    """A named metric and the concepts a claim naming it must be built from (from the pack)."""

    name: str
    aliases: tuple[str, ...]
    requires: tuple[frozenset[str], ...]  # alternatives
    percent_only: bool = True  # apply only when the text states a percentage


@dataclass(frozen=True)
class Passage:
    """A document chunk, flattened for checking."""

    ref: str
    text: str
    years: frozenset[int]  # the document's fiscal year and years written in the passage
    entity_names: frozenset[str]
    description: str  # e.g. "NIKE, Inc. 10-K FY2024, Item 7. Management's Discussion..."
    section: str | None = None  # pack section name, e.g. "item_7"


AnyEvidence = Evidence | Passage

SupportLabel = Literal["supported", "partial", "unsupported"]


@dataclass(frozen=True)
class SupportVerdict:
    label: SupportLabel
    quote: str  # the passage words the judge relied on
    reason: str = ""


class SupportJudge(Protocol):
    def __call__(self, claim: str, passage: str) -> SupportVerdict:
        """Does ``passage`` support ``claim``? May raise; the caller then refuses."""
        ...


@dataclass
class ClaimCheck:
    claim: Claim
    ok: bool
    reasons: list[str] = field(default_factory=list[str])
    support: SupportLabel | None = None  # textual claims only
    quote: str | None = None  # textual claims: the verified verbatim quote


@dataclass
class VerificationResult:
    ok: bool
    checks: list[ClaimCheck]
    answer_problems: list[str]
    answer_coverage: float | None = None  # share of the prose's content words in its claims

    @property
    def reasons(self) -> list[str]:
        out = [f"claim {c.claim.text!r}: {r}" for c in self.checks for r in c.reasons]
        return out + self.answer_problems


_QUOTE_MARKS = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
    }
)
_SPACES = re.compile(r"\s+")


def normalize_quote(text: str) -> str:
    """Lowercase, one quote-mark style, single spaces, no surrounding quotes or dots."""
    flat = _SPACES.sub(" ", text.translate(_QUOTE_MARKS)).strip().lower()
    return flat.strip("\"' .…")


def quote_in(quote: str, passage: str) -> bool:
    needle = normalize_quote(quote)
    return bool(needle) and needle in normalize_quote(passage)


def claim_kind(claim: Claim) -> Literal["numeric", "textual"]:
    if claim.type is not None:
        return claim.type
    passages = [r for r in claim.evidence if r.strip().startswith("chunk_")]
    return "textual" if claim.evidence and len(passages) == len(claim.evidence) else "numeric"


def _mentions(text: str, names: Collection[str]) -> bool:
    lowered = f" {text.lower()} "
    return any(f"{n}" in lowered for n in names if len(n) >= 2)


_YEAR_LABEL = re.compile(r"\bFY\s?'?(\d{4}|\d{2})\b", re.IGNORECASE)


def labeled_years(text: str) -> list[tuple[str, int]]:
    """Fiscal-year labels the number reader skips: "FY22", "FY2022", "FY '22" -> 2022."""
    out: list[tuple[str, int]] = []
    for m in _YEAR_LABEL.finditer(text):
        digits = m.group(1)
        out.append((m.group(0), int(digits) if len(digits) == 4 else 2000 + int(digits)))
    return out


def _check_year_labels(text: str, years: frozenset[int], reasons: list[str], where: str) -> None:
    """A claim saying "FY22" while citing a FY2025 filing is about the wrong year."""
    for label, year in labeled_years(text):
        if year not in years:
            reasons.append(f"{label} in {where} is not a year of the evidence")


def _check_numbers(
    numbers: list[WrittenNumber],
    values: list[Evidence],
    years: frozenset[int],
    reasons: list[str],
    where: str,
) -> None:
    for n in numbers:
        if n.is_year:
            if int(n.value) not in years:
                reasons.append(f"year {n.text} in {where} is not a year of the evidence")
        elif not any(matches(n, e.value, e.unit) for e in values):
            reasons.append(f"{n.text} in {where} does not match any cited value")


def _cited(
    claim: Claim, evidence: Mapping[str, AnyEvidence], seen_refs: Collection[str]
) -> tuple[list[AnyEvidence], list[str]]:
    cited: list[AnyEvidence] = []
    reasons: list[str] = []
    if not claim.evidence:
        reasons.append("no evidence cited")
    for ref in claim.evidence:
        if ref not in seen_refs:
            reasons.append(f"{ref} was not returned by any tool in this request")
        elif ref not in evidence:
            reasons.append(f"{ref} does not exist")
        else:
            cited.append(evidence[ref])
    return cited, reasons


def metric_problem(
    text: str, evidence: Collection[AnyEvidence], rules: Collection[MetricRule]
) -> str | None:
    """A text that names a metric must cite evidence built from the metric's concepts.

    "The change in operating margin was 7.4%" over a calculation that uses operating income
    alone is income growth, not a margin: without revenue among its inputs it is refused.
    """
    lowered = f" {text.lower()} "
    used = frozenset[str]().union(*(e.concepts for e in evidence if isinstance(e, Evidence)))
    states_percent = any(n.percent for n in find_numbers(text))
    for rule in rules:
        named = any(
            re.search(r"(?<![a-z])" + re.escape(alias.lower()) + r"(?![a-z])", lowered)
            for alias in rule.aliases
        )
        if not named or (rule.percent_only and not states_percent):
            continue
        if not any(option <= used for option in rule.requires):
            need = " and ".join(sorted(rule.requires[0]))
            readable = rule.name.replace("_", " ")
            return f"names {readable}, but its evidence isn't built from {need}"
    return None


def _check_numeric(
    check: ClaimCheck,
    cited: list[AnyEvidence],
    answer_text: str,
    metrics: Collection[MetricRule] = (),
) -> None:
    values = [e for e in cited if isinstance(e, Evidence)]
    if len(values) != len(cited):
        check.reasons.append("numeric claims cite figures (f_ or calc_), not passages")
        return
    problem = metric_problem(check.claim.text, values, metrics)
    if problem:
        check.reasons.append(problem)
    numbers = find_numbers(check.claim.text)
    if not any(not n.is_year for n in numbers):
        check.reasons.append("a numeric claim must state a number")
    problem = percent_problem(check.claim.text)
    if problem:
        check.reasons.append(problem)
    years = frozenset[int]().union(*(e.years for e in values))
    _check_numbers(numbers, values, years, check.reasons, "the claim")
    _check_year_labels(check.claim.text, years, check.reasons, "the claim")
    names = frozenset[str]().union(*(e.entity_names for e in values))
    if not (_mentions(check.claim.text, names) or _mentions(answer_text, names)):
        check.reasons.append("the answer doesn't name the company the evidence is about")


def _check_textual(
    check: ClaimCheck,
    cited: list[AnyEvidence],
    answer_text: str,
    judge: SupportJudge | None,
    accept_partial: bool,
) -> None:
    claim = check.claim
    passages = [e for e in cited if isinstance(e, Passage)]
    if len(passages) != len(cited):
        check.reasons.append("textual claims cite passages (chunk_), not figures")
        return
    quote = (claim.quote or "").strip()
    candidates = passages
    if quote:  # optional, but a quote the agent gives must be real
        if len(normalize_quote(quote).split()) < MIN_QUOTE_WORDS:
            check.reasons.append(
                f"a quote must be at least {MIN_QUOTE_WORDS} words copied exactly from the"
                " cited passage"
            )
            return
        candidates = [p for p in passages if quote_in(quote, p.text)]
        if not candidates:
            check.reasons.append("the quote does not appear word for word in the cited passage")
            return
    numbers = find_numbers(claim.text)
    if any(not n.is_year for n in numbers):
        check.reasons.append("a textual claim can't state amounts; use a numeric claim for figures")
    years = frozenset[int]().union(*(p.years for p in candidates))
    _check_numbers([n for n in numbers if n.is_year], [], years, check.reasons, "the claim")
    _check_year_labels(claim.text, years, check.reasons, "the claim")
    names = frozenset[str]().union(*(p.entity_names for p in passages))
    if not (_mentions(claim.text, names) or _mentions(answer_text, names)):
        check.reasons.append("the answer doesn't name the company the passage is about")
    if check.reasons:
        return
    if judge is None:
        check.reasons.append("no support judge is configured, so textual claims can't be checked")
        return
    problem = "no cited passage was checked"
    for passage in candidates[:MAX_JUDGED_PASSAGES]:
        # Code first: a claim whose key words aren't in the passage can't be supported by it,
        # however a small judge rules (it once "supported" a made-up reason for a made-up event).
        problem = grounding_problem(claim.text, passage.text, names)
        if problem is not None:
            continue
        verdict = judge(claim.text, passage.text)
        check.support = verdict.label
        problem = _verdict_problem(verdict, passage, accept_partial)
        if problem is None:
            check.quote = quote or verdict.quote
            return
    check.reasons.append(problem)


_WORD = re.compile(r"[A-Za-z][A-Za-z'&-]*")
_CAPITALIZED = re.compile(r"\b[A-Z][A-Za-z'&-]{2,}")
_POSSESSIVE = re.compile(r"('s|\u2019s|')$")
_STOPWORDS = frozenset(
    {
        "about", "above", "after", "again", "also", "among", "because", "been", "before",
        "being", "below", "between", "both", "but", "could", "does", "doing", "down", "during",
        "each", "from", "further", "have", "having", "here", "into", "itself", "just", "more",
        "most", "other", "over", "same", "should", "some", "such", "than", "that", "their",
        "them", "then", "there", "these", "they", "this", "those", "through", "under", "until",
        "very", "were", "what", "when", "where", "which", "while", "with", "would", "your",
        "says", "said", "company",
        # Time words: a claim may drop "fiscal" or "year" without the prose saying more.
        "fiscal", "year", "years", "quarter", "quarters", "annual", "period",
    }
)  # fmt: skip


def proper_terms(text: str) -> list[str]:
    """Capitalized words that aren't just starting a sentence, without a possessive "'s"."""
    out: list[str] = []
    for match in _CAPITALIZED.finditer(text):
        before = text[: match.start()].rstrip()
        if not before or before[-1] in '.!?:\n"(':
            continue  # sentence start: capitalized by grammar, not because it's a name
        term = _POSSESSIVE.sub("", match.group())
        if len(term) >= 3 and term not in out:
            out.append(term)
    return out


def _stem(word: str) -> str:
    return _POSSESSIVE.sub("", word.lower()).strip("'-&")[:5]


_PERCENT_WORD = re.compile(r"%|\bper ?cent(age)?s?\b", re.IGNORECASE)


def percent_problem(text: str) -> str | None:
    """A text that talks about a percentage must state one: "COGS % margin was $15.4 billion"
    presents a dollar figure as a percentage."""
    if _PERCENT_WORD.search(text) and not any(n.percent for n in find_numbers(text)):
        return "mentions a percentage but states none; a dollar figure isn't a percentage"
    return None


def _content_words(text: str, names: Collection[str]) -> list[str]:
    name_words = {_POSSESSIVE.sub("", w.lower()) for n in names for w in _WORD.findall(n)}
    return [
        w
        for w in _WORD.findall(text)
        if len(w) >= 4
        and w.lower() not in _STOPWORDS
        and _POSSESSIVE.sub("", w.lower()) not in name_words
    ]


def _covered_by(checks: Collection[ClaimCheck]) -> list[str]:
    """What the prose may draw on: each claim's text, and the verified quote behind it."""
    return [c.claim.text for c in checks] + [c.quote for c in checks if c.ok and c.quote]


def coverage_ratio(
    answer_text: str, claims: Collection[str], names: Collection[str]
) -> float | None:
    """Share of the prose's content words that appear in the claims (None: nothing to cover)."""
    content = _content_words(answer_text, names)
    if not content:
        return None
    claim_stems = {_stem(w) for c in claims for w in _WORD.findall(c)}
    return sum(1 for w in content if _stem(w) in claim_stems) / len(content)


def coverage_problem(
    answer_text: str, claims: Collection[str], names: Collection[str]
) -> str | None:
    """The answer prose must say what the checked claims say, not more.

    At least ``MIN_OVERLAP`` of its content words must appear in the claims. Otherwise the prose
    can assert something no claim supports ("AMD did not report customer concentration" over
    claims about supply chains and employee surveys).
    """
    content = _content_words(answer_text, names)
    if not content:
        return None
    claim_stems = {_stem(w) for c in claims for w in _WORD.findall(c)}
    found = sum(1 for w in content if _stem(w) in claim_stems)
    if found / len(content) < MIN_OVERLAP:
        missing = sorted({w for w in content if _stem(w) not in claim_stems})[:6]
        return (
            "the answer text says things no checked claim says"
            f" ({found}/{len(content)} words covered; not covered: {', '.join(missing)})"
        )
    return None


def question_problem(question: str, answer_text: str, names: Collection[str]) -> str | None:
    """Specific names in a reason question must be addressed by the answer.

    "What does Microsoft say about its plans to build a base on the Moon?" answered with
    Microsoft's mission statement passes every claim check (the quote is real) yet answers a
    different question. If "Moon" never appears in the answer, refuse.
    """
    name_words = {_POSSESSIVE.sub("", w.lower()) for n in names for w in _WORD.findall(n)}
    answer = answer_text.lower()
    for term in proper_terms(question):
        low = term.lower()
        if low in name_words or low in _STOPWORDS or low in answer:
            continue
        return f"the answer doesn't address {term!r} from the question"
    return None


def grounding_problem(claim: str, passage: str, names: Collection[str]) -> str | None:
    """A code check that a textual claim's key words come from the passage. None if they do.

    - every capitalized term (a name, place or product) must appear in the passage or be
      part of the company's name: "Antarctica" can't come from a passage that never says it;
    - at least ``MIN_OVERLAP`` of the claim's content words (4+ letters, not stopwords) must
      appear in the passage, compared by their first five letters to allow simple inflection.
    """
    text = passage.lower()
    passage_stems = {_stem(w) for w in _WORD.findall(passage)}
    name_words = {_POSSESSIVE.sub("", w) for n in names for w in _WORD.findall(n)}
    for term in proper_terms(claim):
        low = term.lower()
        if low in name_words or low in _STOPWORDS or low in text:
            continue
        return f"{term!r} isn't in the cited passage"
    content = [w for w in _WORD.findall(claim) if len(w) >= 4 and w.lower() not in _STOPWORDS]
    content = [w for w in content if w.lower() not in name_words]
    if content:
        found = sum(1 for w in content if _stem(w) in passage_stems)
        if found / len(content) < MIN_OVERLAP:
            return f"most of the claim's words aren't in the cited passage ({found}/{len(content)})"
    return None


def _verdict_problem(verdict: SupportVerdict, passage: Passage, accept_partial: bool) -> str | None:
    """Why this verdict doesn't verify the claim, or None if it does."""
    if verdict.label == "unsupported" or (verdict.label == "partial" and not accept_partial):
        detail = f": {verdict.reason}" if verdict.reason else ""
        return f"the passage does not fully support the claim ({verdict.label}){detail}"
    # The judge's quote is the evidence when the agent gave none, so it must be real.
    if len(normalize_quote(verdict.quote).split()) < MIN_QUOTE_WORDS:
        return "the support check did not quote the passage"
    if not quote_in(verdict.quote, passage.text):
        return "the support check quoted words that aren't in the passage"
    return None


def verify(
    draft: DraftAnswer,
    evidence: Mapping[str, AnyEvidence],
    seen_refs: Collection[str],
    judge: SupportJudge | None = None,
    accept_partial: bool = False,
    question: str | None = None,
    metrics: Collection[MetricRule] = (),
) -> VerificationResult:
    """``question`` (reason questions only): its specific names must be addressed."""
    checks: list[ClaimCheck] = []
    for claim in draft.claims:
        check = ClaimCheck(claim, ok=False)
        checks.append(check)
        cited, check.reasons = _cited(claim, evidence, seen_refs)
        if check.reasons:
            continue
        if claim_kind(claim) == "numeric":
            _check_numeric(check, cited, draft.answer_text, metrics)
        else:
            _check_textual(check, cited, draft.answer_text, judge, accept_partial)
        check.ok = not check.reasons

    verified = [evidence[r] for c in checks if c.ok for r in c.claim.evidence]
    values = [e for e in verified if isinstance(e, Evidence)]
    years = frozenset[int]().union(*(e.years for e in verified))
    answer_problems: list[str] = []
    _check_numbers(
        find_numbers(draft.answer_text), values, years, answer_problems, "the answer text"
    )
    _check_year_labels(draft.answer_text, years, answer_problems, "the answer text")
    passages = [e for e in verified if isinstance(e, Passage)]
    if passages:  # names and places in the prose must come from the passages too
        names = frozenset[str]().union(*(e.entity_names for e in verified))
        name_words = {w for n in names for w in _WORD.findall(n)}
        texts = " ".join(p.text for p in passages).lower()
        for term in proper_terms(draft.answer_text):
            low = term.lower()
            if low not in name_words and low not in _STOPWORDS and low not in texts:
                answer_problems.append(f"{term!r} in the answer text isn't in any cited passage")
    problem = percent_problem(draft.answer_text)
    if problem:
        answer_problems.append(f"the answer text {problem}")
    problem = metric_problem(draft.answer_text, verified, metrics)
    if problem:
        answer_problems.append(f"the answer text {problem}")
    if question is not None and checks and all(c.ok for c in checks):
        names = frozenset[str]().union(*(e.entity_names for e in verified))
        problem = question_problem(question, draft.answer_text, names)
        if problem:
            answer_problems.append(problem)
    if checks and all(c.ok for c in checks):
        names = frozenset[str]().union(*(e.entity_names for e in verified))
        problem = coverage_problem(draft.answer_text, _covered_by(checks), names)
        if problem:
            answer_problems.append(problem)
    ok = bool(checks) and all(c.ok for c in checks) and not answer_problems
    names = frozenset[str]().union(*(e.entity_names for e in verified))
    ratio = coverage_ratio(draft.answer_text, _covered_by(checks), names)
    return VerificationResult(
        ok=ok, checks=checks, answer_problems=answer_problems, answer_coverage=ratio
    )

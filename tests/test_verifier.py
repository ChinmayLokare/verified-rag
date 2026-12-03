from decimal import Decimal

import pytest

from tests.text_fakes import FixedJudge
from verified_rag.verify.numbers import find_numbers, matches
from verified_rag.verify.verifier import (
    Claim,
    DraftAnswer,
    Evidence,
    MetricRule,
    Passage,
    claim_kind,
    coverage_problem,
    grounding_problem,
    labeled_years,
    metric_problem,
    percent_problem,
    quote_in,
    verify,
)

REV_24 = Evidence(
    ref="f_2",
    value=Decimal("512341000000"),
    unit="USD",
    years=frozenset({2024}),
    entity_names=frozenset({"example corp", "exmp", "example"}),
    description="Example revenue FY2024",
)
REV_23 = Evidence(
    ref="f_1",
    value=Decimal("500000000000"),
    unit="USD",
    years=frozenset({2023}),
    entity_names=REV_24.entity_names,
    description="Example revenue FY2023",
)
GROWTH = Evidence(
    ref="calc_1",
    value=Decimal("2.4682"),
    unit="pure",
    years=frozenset({2023, 2024}),
    entity_names=REV_24.entity_names,
    description="(a - b) / b * 100",
)
EPS = Evidence(
    ref="f_3",
    value=Decimal("4.25"),
    unit="USD/shares",
    years=frozenset({2024}),
    entity_names=REV_24.entity_names,
    description="Example eps_diluted FY2024",
)
ALL = {e.ref: e for e in (REV_24, REV_23, GROWTH, EPS)}
SEEN = set(ALL)


def _draft(answer: str, *claims: tuple[str, list[str]]) -> DraftAnswer:
    return DraftAnswer(
        answer_text=answer, claims=[Claim(text=t, evidence=refs) for t, refs in claims]
    )


# --- number reading ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "amount", "percent", "is_year"),
    [
        ("$512.3 billion", Decimal("512.3e9"), False, False),
        ("512,341 million", Decimal("512341e6"), False, False),
        ("$512,341,000,000", Decimal("512341000000"), False, False),
        ("2.47%", Decimal("2.47"), True, False),
        ("$4.25", Decimal("4.25"), False, False),
        ("2024", Decimal(2024), False, True),
        ("$512B", Decimal("512e9"), False, False),
    ],
)
def test_find_numbers(text: str, amount: Decimal, percent: bool, is_year: bool) -> None:
    [n] = find_numbers(text)
    assert n.amount == amount
    assert n.percent == percent
    assert n.is_year == is_year


def test_labels_are_not_numbers() -> None:
    assert find_numbers("the FY2024 10-K and Q1 results") == []


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("$512.3 billion", True),
        ("$512 billion", True),
        ("$512.34 billion", True),
        ("$512.4 billion", False),  # wrong at its own precision
        ("$510 billion", False),
        ("$0.51 trillion", True),
        ("512,341 million", True),
        ("-$512.3 billion", False),  # wrong sign
    ],
)
def test_matching_respects_written_precision(text: str, ok: bool) -> None:
    [n] = find_numbers(text)
    assert matches(n, REV_24.value, "USD") is ok


def test_percent_matches_ratio_either_way() -> None:
    [n] = find_numbers("2.47%")
    assert matches(n, Decimal("2.4682"), "pure")
    assert matches(n, Decimal("0.024682"), "pure")
    assert not matches(n, Decimal("2.47"), "USD")


# --- verification ------------------------------------------------------------------------------


def test_good_answer_passes() -> None:
    draft = _draft(
        "Example Corp's revenue was $512.3 billion in fiscal 2024, up 2.47% from fiscal 2023.",
        ("Revenue was $512.3 billion in fiscal 2024", ["f_2"]),
        ("Revenue grew 2.47% from fiscal 2023 to 2024", ["calc_1"]),
    )
    result = verify(draft, ALL, SEEN)
    assert result.ok, result.reasons


@pytest.mark.parametrize(
    ("draft", "reason"),
    [
        (
            _draft("Example revenue was $520 billion.", ("Revenue was $520 billion", ["f_2"])),
            "does not match",
        ),
        (
            _draft("Example revenue was $512.3 billion.", ("Revenue was $512.3 billion", [])),
            "no evidence",
        ),
        (
            _draft("Example revenue was $512.3 billion.", ("Revenue was $512.3 billion", ["f_99"])),
            "not returned by any tool",
        ),
        (
            _draft(
                "Example revenue was $512.3 billion in 2022.",
                ("Revenue was $512.3 billion in 2022", ["f_2"]),
            ),
            "year 2022",
        ),
        (
            # An extra figure in the prose that no claim covers.
            _draft(
                "Example revenue was $512.3 billion and margins were 31%.",
                ("Revenue was $512.3 billion", ["f_2"]),
            ),
            "31%",
        ),
        (
            _draft("Revenue was $512.3 billion.", ("Revenue was $512.3 billion", ["f_2"])),
            "doesn't name the company",
        ),
        (
            _draft("Example revenue grew.", ("Revenue grew", ["f_2"])),
            "must state a number",
        ),
        (
            _draft("Example EPS was 4.25%.", ("EPS was 4.25%", ["f_3"])),
            "does not match",
        ),
    ],
)
def test_bad_answers_fail(draft: DraftAnswer, reason: str) -> None:
    result = verify(draft, ALL, SEEN)
    assert not result.ok
    assert any(reason in r for r in result.reasons), result.reasons


def test_ref_must_have_been_seen_in_this_request() -> None:
    draft = _draft("Example revenue was $512.3 billion.", ("Revenue was $512.3 billion", ["f_2"]))
    assert not verify(draft, ALL, seen_refs={"f_1"}).ok


# --- textual claims (M3) ----------------------------------------------------------------------

MDA = Passage(
    ref="chunk_7",
    text=(
        "Net sales increased in fiscal 2024 mainly due to higher demand for the Widget Pro"
        " line and growth in services.\nOperating expenses rose because of new hiring."
    ),
    years=frozenset({2024}),
    entity_names=REV_24.entity_names,
    description="Example Corp 10-K FY2024, Item 7. MD&A",
)
TEXT = {**ALL, MDA.ref: MDA}
TEXT_SEEN = set(TEXT)
QUOTE = "mainly due to higher demand for the Widget Pro line"


def _textual(claim: str, quote: str | None, refs: list[str] | None = None) -> DraftAnswer:
    return DraftAnswer(
        answer_text=f"Example Corp says {claim[0].lower()}{claim[1:]}.",
        claims=[Claim(text=claim, evidence=refs or ["chunk_7"], quote=quote)],
    )


def test_textual_claim_with_verbatim_quote_passes() -> None:
    judge = FixedJudge("supported", quote="higher demand for the Widget Pro line")
    draft = _textual("Net sales grew on higher Widget Pro demand in fiscal 2024", QUOTE)
    result = verify(draft, TEXT, TEXT_SEEN, judge=judge)
    assert result.ok, result.reasons
    assert result.checks[0].support == "supported"
    assert judge.calls == [(draft.claims[0].text, MDA.text)]


def test_claim_type_is_inferred_from_the_refs() -> None:
    assert claim_kind(Claim(text="x", evidence=["chunk_7"])) == "textual"
    assert claim_kind(Claim(text="x", evidence=["f_2"])) == "numeric"
    assert claim_kind(Claim(text="x", evidence=["chunk_7", "f_2"])) == "numeric"
    assert claim_kind(Claim(text="x", type="textual", evidence=["f_2"])) == "textual"


def test_quote_matching_ignores_case_spacing_and_quote_style() -> None:
    passage = "Management\u2019s view:  demand  was STRONG \u2014 everywhere."
    assert quote_in("management's view: demand was strong - everywhere", passage)
    assert quote_in('"demand was strong"', passage)
    assert not quote_in("demand was very strong", passage)
    assert not quote_in("", passage)


@pytest.mark.parametrize(
    ("quote", "problem"),
    [
        ("higher demand", "at least 4 words"),
        ("mainly due to strong pricing in all regions", "word for word"),
        ("mainly due to ... Widget Pro line", "word for word"),  # no elisions
    ],
)
def test_textual_claim_quote_must_be_verbatim(quote: str | None, problem: str) -> None:
    draft = _textual("Net sales grew on higher Widget Pro demand", quote)
    result = verify(draft, TEXT, TEXT_SEEN, judge=FixedJudge())
    assert not result.ok
    assert problem in result.reasons[0]


def test_textual_claim_must_cite_passages_seen_in_this_request() -> None:
    draft = _textual("Net sales grew on higher Widget Pro demand", QUOTE)
    result = verify(draft, TEXT, seen_refs=set(ALL), judge=FixedJudge())
    assert "was not returned" in result.reasons[0]
    mixed = _textual("Net sales grew on Widget Pro demand", QUOTE, refs=["f_2"])
    mixed.claims[0].type = "textual"
    assert "cite passages" in verify(mixed, TEXT, TEXT_SEEN, judge=FixedJudge()).reasons[0]


def test_numeric_claim_cannot_cite_a_passage() -> None:
    draft = _draft(
        "Example revenue was $512.3 billion.", ("Revenue was $512.3 billion", ["chunk_7"])
    )
    draft.claims[0].type = "numeric"
    assert "not passages" in verify(draft, TEXT, TEXT_SEEN).reasons[0]


def test_textual_claim_cannot_carry_amounts() -> None:
    draft = _textual("Net sales grew 19% on higher Widget Pro demand", QUOTE)
    result = verify(draft, TEXT, TEXT_SEEN, judge=FixedJudge())
    assert any("can't state amounts" in r for r in result.reasons)


def test_textual_claim_years_must_be_years_of_the_passage() -> None:
    draft = _textual("Net sales grew on higher Widget Pro demand in fiscal 2021", QUOTE)
    result = verify(draft, TEXT, TEXT_SEEN, judge=FixedJudge())
    assert any("year 2021" in r for r in result.reasons)


@pytest.mark.parametrize(("label", "accept_partial", "ok"), [
    ("unsupported", False, False),
    ("partial", False, False),
    ("partial", True, True),
])  # fmt: skip
def test_support_label_decides(label: str, accept_partial: bool, ok: bool) -> None:
    judge = FixedJudge(label, quote="higher demand for the Widget Pro line")  # type: ignore[arg-type]
    draft = _textual("Net sales grew on higher Widget Pro demand", QUOTE)
    result = verify(draft, TEXT, TEXT_SEEN, judge=judge, accept_partial=accept_partial)
    assert result.ok is ok


def test_judge_cannot_invent_its_quote() -> None:
    judge = FixedJudge("supported", quote="record demand in every single market")
    draft = _textual("Net sales grew on higher Widget Pro demand", QUOTE)
    result = verify(draft, TEXT, TEXT_SEEN, judge=judge)
    assert not result.ok
    assert "aren't in the passage" in result.reasons[0]


def test_textual_claims_need_a_judge() -> None:
    draft = _textual("Net sales grew on higher Widget Pro demand", QUOTE)
    result = verify(draft, TEXT, TEXT_SEEN, judge=None)
    assert not result.ok
    assert "no support judge" in result.reasons[0]


def test_answer_text_amounts_still_need_numeric_evidence() -> None:
    draft = DraftAnswer(
        answer_text="Example Corp's net sales grew 19% on higher Widget Pro demand.",
        claims=[Claim(text="Net sales grew on higher Widget Pro demand", evidence=["chunk_7"],
                      quote=QUOTE)],
    )  # fmt: skip
    result = verify(draft, TEXT, TEXT_SEEN, judge=FixedJudge(quote=QUOTE))
    assert not result.ok
    assert any("19%" in p for p in result.answer_problems)


def test_mixed_answer_with_figure_and_reason_passes() -> None:
    draft = DraftAnswer(
        answer_text=(
            "Example Corp's revenue in fiscal 2024 was $512.3 billion, mainly due to higher"
            " demand for the Widget Pro line."
        ),
        claims=[
            Claim(text="Revenue in fiscal 2024 was $512.3 billion", evidence=["f_2"]),
            Claim(text="Sales grew on Widget Pro demand", evidence=["chunk_7"], quote=QUOTE),
        ],
    )
    result = verify(draft, TEXT, TEXT_SEEN, judge=FixedJudge(quote=QUOTE))
    assert result.ok, result.reasons


def test_without_an_agent_quote_the_judges_quote_is_the_evidence() -> None:
    judge = FixedJudge("supported", quote="higher demand for the Widget Pro line")
    draft = _textual("Net sales grew on higher Widget Pro demand", None)
    result = verify(draft, TEXT, TEXT_SEEN, judge=judge)
    assert result.ok, result.reasons
    assert result.checks[0].quote == "higher demand for the Widget Pro line"


@pytest.mark.parametrize(
    ("judge_quote", "problem"),
    [
        ("Widget Pro", "did not quote"),
        ("higher demand . . . growth in services", "aren't in the passage"),  # stitched
    ],
)
def test_judge_quote_must_be_real_when_it_is_the_evidence(judge_quote: str, problem: str) -> None:
    draft = _textual("Net sales grew on higher Widget Pro demand", None)
    result = verify(draft, TEXT, TEXT_SEEN, judge=FixedJudge("supported", quote=judge_quote))
    assert not result.ok
    assert problem in result.reasons[0]


def test_each_cited_passage_is_tried() -> None:
    other = Passage("chunk_8", "Unrelated text about office leases.", frozenset({2024}),
                    REV_24.entity_names, "Example Corp 10-K FY2024, Item 2")  # fmt: skip
    evidence = {**TEXT, other.ref: other}
    judge = FixedJudge("supported", quote="higher demand for the Widget Pro line")
    draft = _textual("Net sales grew on higher Widget Pro demand", None, ["chunk_8", "chunk_7"])
    result = verify(draft, evidence, set(evidence), judge=judge)
    assert result.ok, result.reasons
    assert len(judge.calls) == 1  # chunk_8 fails the code grounding check before the judge


# --- code grounding (M3, after the eval found a false-premise answer) -------------------------


def test_false_premise_in_the_answer_text_is_blocked() -> None:
    """The judge says 'supported', but the prose names a place no passage mentions."""
    judge = FixedJudge("supported", quote="higher demand for the Widget Pro line")
    draft = DraftAnswer(
        answer_text="Example Corp stopped selling in Antarctica due to higher Widget Pro demand.",
        claims=[Claim(text="Net sales grew on higher Widget Pro demand", evidence=["chunk_7"])],
    )
    result = verify(draft, TEXT, TEXT_SEEN, judge=judge)
    assert not result.ok
    assert "'Antarctica' in the answer text isn't in any cited passage" in result.answer_problems
    assert any("no checked claim says" in p for p in result.answer_problems)  # a second net


@pytest.mark.parametrize(
    ("claim", "problem"),
    [
        ("Net sales grew because of the Antarctica expansion", "'Antarctica' isn't in"),
        ("Profits soared thanks to brilliant marketing campaigns", "most of the claim's words"),
        ("The Company's sales rose on Widget Pro demand", None),  # possessive, sentence start
        ("Net sales grew on higher Widget Pro demand", None),
        ("Example Corp saw higher demand for its Widget Pro line", None),  # company name is fine
    ],
)
def test_grounding_problem(claim: str, problem: str | None) -> None:
    found = grounding_problem(claim, MDA.text, REV_24.entity_names)
    if problem is None:
        assert found is None
    else:
        assert found is not None
        assert problem in found


def test_ungrounded_claim_never_reaches_the_judge() -> None:
    judge = FixedJudge("supported")
    draft = _textual("Net sales grew because of the Antarctica expansion", None)
    result = verify(draft, TEXT, TEXT_SEEN, judge=judge)
    assert not result.ok
    assert judge.calls == []


# --- answer-level checks (M4, after FinanceBench found three wrong answers) ---------------------


@pytest.mark.parametrize(
    ("text", "flagged"),
    [
        ("Coca Cola's COGS % margin in fiscal 2021 was 15.36 billion USD.", True),
        ("The margin was 31.5 percent of revenue.", False),
        ("Operating margin was 31.5%.", False),
        ("Revenue was $512.3 billion.", False),
    ],
)
def test_percent_problem(text: str, flagged: bool) -> None:
    assert (percent_problem(text) is not None) is flagged


def test_answer_prose_must_be_covered_by_claims() -> None:
    names = {"advanced micro devices", "amd"}
    claims = [
        "AMD outsources to third parties certain supply-chain logistics functions",
        "AMD values the importance of employee voice",
    ]
    problem = coverage_problem("AMD did not report customer concentration in FY22.", claims, names)
    assert problem is not None
    assert "customer" in problem
    assert coverage_problem("AMD outsources supply-chain logistics.", claims, names) is None


def test_reason_answers_must_address_the_questions_names() -> None:
    """A true quote that dodges the question ('a base on the Moon') is refused."""
    judge = FixedJudge("supported", quote="higher demand for the Widget Pro line")
    draft = DraftAnswer(
        answer_text="Example Corp says net sales grew on higher Widget Pro demand.",
        claims=[Claim(text="Net sales grew on higher Widget Pro demand", evidence=["chunk_7"])],
    )
    dodge = verify(draft, TEXT, TEXT_SEEN, judge=judge,
                   question="What does Example Corp say about its base on the Moon?")  # fmt: skip
    assert any("'Moon'" in p for p in dodge.answer_problems)
    fair = verify(draft, TEXT, TEXT_SEEN, judge=judge,
                  question="Why did Example Corp's net sales increase?")  # fmt: skip
    assert fair.ok, fair.reasons


# --- metric definitions (M5, after FinanceBench: income growth called a margin change) ---------

OP_MARGIN = MetricRule(
    name="operating_margin",
    aliases=("operating margin", "operating income margin"),
    requires=(frozenset({"operating_income", "revenue"}),),
    percent_only=True,
)
CURRENT_RATIO = MetricRule(
    name="current_ratio",
    aliases=("current ratio",),
    requires=(frozenset({"current_assets", "current_liabilities"}),),
    percent_only=False,
)


def _calc(concepts: set[str], value: str = "7.4") -> Evidence:
    return Evidence("calc_88", Decimal(value), "pure", frozenset({2018, 2019}),
                    REV_24.entity_names, "calc", frozenset(concepts))  # fmt: skip


def test_metric_named_with_the_wrong_inputs_is_blocked() -> None:
    """The real FinanceBench case: (a - b) / b * 100 over operating income only."""
    growth = _calc({"operating_income"})
    text = "The change in operating income margin was 7.4%"
    problem = metric_problem(text, [growth], [OP_MARGIN])
    assert problem is not None
    assert "operating_income and revenue" in problem


def test_metric_with_the_right_inputs_passes() -> None:
    margin = _calc({"operating_income", "revenue"}, "31.5")
    assert metric_problem("Operating margin was 31.5%", [margin], [OP_MARGIN]) is None


def test_percent_metrics_ignore_dollar_amounts() -> None:
    """'operating margin dollars of $5 billion' isn't held to the percentage rule."""
    dollars = _calc({"operating_income"}, "5000000000")
    assert metric_problem("Operating margin was $5.0 billion", [dollars], [OP_MARGIN]) is None


def test_ratio_metrics_always_apply() -> None:
    wrong = _calc({"current_assets"}, "1.5")
    assert metric_problem("The current ratio was 1.5", [wrong], [CURRENT_RATIO]) is not None


def test_verify_applies_metrics_to_claims_and_answer_text() -> None:
    growth = _calc({"operating_income"})
    evidence = {**ALL, growth.ref: growth}
    draft = _draft(
        "Example Corp's operating margin rose 7.4% in fiscal 2019.",
        ("Example Corp's operating margin rose 7.4% in fiscal 2019", ["calc_88"]),
    )
    result = verify(draft, evidence, set(evidence), metrics=[OP_MARGIN])
    assert not result.ok
    assert any("operating margin" in r for r in result.reasons)
    assert verify(draft, evidence, set(evidence)).ok  # without the pack's metrics it passes


def test_fiscal_year_labels_are_checked() -> None:
    """FinanceBench: 'AMD's revenue growth in FY22…' cited passages from the FY2025 10-K."""
    assert labeled_years("growth in FY22 and FY2023, not FY '21") == [
        ("FY22", 2022),
        ("FY2023", 2023),
        ("FY '21", 2021),
    ]
    draft = _textual("Net sales grew in FY22 on higher Widget Pro demand", None)
    result = verify(draft, TEXT, TEXT_SEEN, judge=FixedJudge(quote=QUOTE))
    assert any("FY22" in r for r in result.reasons)  # the passage is fiscal 2024
    fine = _textual("Net sales grew in FY2024 on higher Widget Pro demand", None)
    assert verify(fine, TEXT, TEXT_SEEN, judge=FixedJudge(quote=QUOTE)).ok

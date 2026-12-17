# M5: Calibration

> **One sentence:** M5 gives every verified answer a **confidence score**, picks a **refusal threshold from data** (not a guess), and teaches the verifier what common **metrics** are made of, so a real number can't be passed off as the wrong metric.

**Status:** ✅ Done (branch `m5-calibration`)
**Reading time:** about 25 minutes. Every level ends with a ✅ "check yourself" question.

---

## 🧭 How to use this doc

| Level | Idea | Difficulty |
|---|---|---|
| 1 | The big picture: a gate, then a score | 🟢 |
| 2 | Metric rules: "a margin needs revenue" | 🟢 |
| 3 | The confidence score | 🟡 |
| 4 | The calibration set | 🟡 |
| 5 | Choosing the threshold: 2-fold ⭐ | 🟠 |
| 6 | The result, and what it cost | 🟠 |
| 7 | Problems & fixes ⭐ | 🔴 |
| 🎯 | Interview questions and answers | |

---

## The running example 🏃

*"What was Nike's revenue in fiscal 2024?"*, live, after M5:

```text
Nike's revenue in fiscal 2024 was $51.36 billion.
  - Nike's revenue in fiscal 2024 was $51.36 billion
      f_69552: NIKE, Inc. revenue FY2024 FY
verified (2 model calls, 27.2s, confidence 1.00)
```

It's a clean run: one lookup, an exact name match, no retry. So nothing was subtracted, and the score is **1.00**. The growth question, `calc_6` = 0.28%, is the opposite case: the 3B model struggles with multi-step questions, so it uses extra calls or gets refused.

---

## Level 1 of 7: The big picture 🟢

**🎯 Goal:** know how confidence fits with the verifier.

```mermaid
flowchart LR
    D[draft answer] --> V{verifier<br/>hard gate}
    V -->|fails| R1[refuse]
    V -->|passes| C[confidence score<br/>0 to 1]
    C --> T{score ≥ threshold?}
    T -->|yes| OK[✅ answer + confidence]
    T -->|no| R2["refuse:<br/>verified, but confidence 0.85<br/>is below 0.95"]
```

- **The verifier** answers "is every number and claim backed by evidence?" It's yes or no, and a no is never shown.
- **Confidence** answers "among answers that passed, how smoothly did this one go?" A low score means a refusal too.

✅ **Check yourself:** can a high confidence score rescue an answer that failed verification? *(No. Confidence is only computed after the verifier passes. The verifier is a hard gate.)*

---

## Level 2 of 7: Metric rules 📐 🟢

**🎯 Goal:** understand the fix for M4's open problem.

**M4's problem:** *"Walmart's change in operating margin was 7.4%"*. The number was real (operating **income growth**), but a margin is income ÷ **revenue**, and revenue was never used.

**Fix:** [packs/finance/metrics.yaml](../packs/finance/metrics.yaml) defines 14 metrics. The domain knowledge stays in the pack:
```yaml
- name: operating_margin
  aliases: [operating margin, operating income margin, operating profit margin, ebit margin]
  requires: [[operating_income, revenue]]
  kind: percent
  formula: "operating_income / revenue * 100"
```

**How the generic core enforces it:**
1. Every piece of evidence knows the **concepts** it's built from. Fact `f_69552` → {revenue}; a calculation → the union of its inputs'.
2. A claim that **names** a metric must cite evidence that uses its required concepts.
3. "Operating margin was 7.4%" over {operating_income} only → **blocked**: "names operating margin, but its evidence isn't built from operating_income and revenue".

**Subtlety:** "gross margin" can mean dollars or a percentage, so `percent` metrics apply only when the claim states a percentage. The formulas are also listed in the prompt, so the model knows the right recipe up front.

✅ **Check yourself:** where does the knowledge "margin = income ÷ revenue" live, and why? *(In `packs/finance/metrics.yaml`. Domain knowledge belongs in the pack; the core only checks "the named metric's concepts are in the evidence".)*

---

## Level 3 of 7: The confidence score 🎚️ 🟡

**🎯 Goal:** know what lowers confidence, and why it's built this way.

**File:** [verify/confidence.py](../src/verified_rag/verify/confidence.py), plain Python. It starts at **1.0** and subtracts:

| Warning sign | Penalty | Why it's a warning |
|---|---|---|
| The first draft failed verification (retry) | 0.25 | the model got it wrong once |
| Each tool error | 0.10 (max 0.30) | it fumbled the tools |
| A nudge (it answered without using tools) | 0.10 | it tried to skip the evidence |
| Each model call beyond 2 | 0.05 (max 0.25) | it struggled |
| A company or figure name matched only approximately | 0.15 | it might be the wrong thing |
| Textual claims | 0.10 | they rest on an AI judge, not exact code checks |
| Answer coverage under 80% | the gap | the prose drifts from its claims |

**Why hand-set weights and not a trained model?** Only 66 answered questions and a single wrong one. A learned model would just memorize noise. Readable weights can be explained in an interview, and **the threshold is what the data chooses**.

✅ **Check yourself:** an answer used 3 model calls and an approximate name match. What's its score? *(1.0 − 0.05 − 0.15 = 0.80.)*

---

## Level 4 of 7: The calibration set 🧪 🟡

**🎯 Goal:** know what the threshold was chosen on.

**File:** `build_calib` in [evals/harness/build.py](../evals/harness/build.py), frozen in `evals/sets/calib.jsonl`.

There are **139 generated questions**, all with expected values from the facts table:

| Type | Count | Example |
|---|---|---|
| lookups (incl. quarters) | 63 | "What was PepsiCo's operating cash flow in Q1 of fiscal 2022?" |
| year-over-year growth | 27 | "By what percent did Adobe's operating income change from fiscal 2021 to fiscal 2022?" |
| margins | 21 | "What was Johnson & Johnson's gross margin in fiscal 2024?" |
| cross-company differences | 11 | "How much higher or lower was 3M's revenue than Johnson & Johnson's in fiscal 2019?" |
| refusal traps | 17 | "What was Tesla's revenue…", "Why did X's revenue triple…" |

It's recorded once with the real model (about 22 hours wall-clock, including an overnight sleep), then **replayed for free** every time we calibrate.

✅ **Check yourself:** why not calibrate on the golden set? *(Too small: 21 questions with 0 wrong answers. Choosing a threshold needs a larger set that contains some mistakes.)*

---

## Level 5 of 7: Choosing the threshold, 2-fold ⭐ 🟠

**🎯 Goal:** understand the rule, and why one split wasn't enough.

**The rule** (design.md 8.6): pick **the lowest threshold where the wrong-answer rate stays under 2%**. The lowest one, because every point of threshold costs answers.

**First attempt, one split:** choose on the even questions, test on the odd ones.
- Run 1: the wrong answer landed in the calibration half, so threshold **0.95**.
- Run 2, after a re-record: the only wrong answer landed in the **test** half, so threshold **0.0**, and the test half failed the target.
- **With 1–2 wrong answers in 139, where they land decides everything.** That's fragile.

**Fix: 2-fold.** Choose on A and test on B, then choose on B and test on A, and keep the stricter result:

```mermaid
flowchart LR
    S[139 questions] --> A[half A] & B[half B]
    A -->|choose| TA[threshold 0.0] -->|test on B| RB[1 wrong of 34]
    B -->|choose| TB[threshold 0.95] -->|test on A| RA[0 wrong of 32]
    TA & TB --> K[keep the stricter: 0.95]
```

Every result is still measured on data the threshold wasn't chosen on, and the decision is robust to which half the mistakes fell in.

✅ **Check yourself:** why keep the *stricter* fold's threshold rather than averaging? *(The project's promise is "refuse rather than guess". With so few errors, the cautious choice is the one that would have caught the error in either half.)*

---

## Level 6 of 7: The result, and what it cost 📈 🟠

**🎯 Goal:** state the trade-off with real numbers.

**On all 139 calibration questions:**

| Threshold | Answered | Wrong | Coverage |
|---|---|---|---|
| 0.0 (no threshold) | 66 | 1 (1.5%) | 54.1% |
| **0.95 (chosen)** | **65** | **0** | 53.3% |
| 1.0 | 59 | 0 | 48.4% |

**What 0.95 did there:** it removed **exactly the one wrong answer**, and nothing else. That was AMD "gross margin" answered in dollars, scoring 0.85 because the name matched only approximately. Correct answers scored 0.95 or 1.0.

**What it cost elsewhere:**
- **Smoke:** 1 correct answer refused (Apple growth, 0.65, 5 model calls).
- **FinanceBench:** 2 correct answers refused (KO ROA and MSFT COGS, 0.85 each).
- So gated-set coverage dropped a little, **with 0 wrong answers on every set**.

**Two thresholds:**
- Number answers: **0.95**.
- Answers with textual claims: **0**, *not calibrated yet*. The calibration set has no "why" questions, and textual answers score at most 0.9. One shared threshold would have refused every "why" answer with no evidence for doing so.

**Later: the same method on Claude Haiku, the deployed model (2026-12-17):**

| Threshold | Answered | Wrong | Coverage |
|---|---|---|---|
| **0.0 (chosen for Haiku)** | **113** | 1 (0.9%) | 92.6% |
| 0.95 (qwen's threshold) | 92 | 0 | 75.4% |

- The one "wrong" answer was the trick question "Why did Nike's revenue *triple* in fiscal 2025?". Haiku corrected the premise with verified figures instead of refusing, and the set expects a refusal.
- 0.9% is under the 2% target on both folds, so calibration chose **0.0**, and production runs at 0.0. Local qwen keeps 0.95.
- **The lesson:** a threshold belongs to a model. Moving qwen's 0.95 to Haiku would have thrown away 20 correct answers.

✅ **Check yourself:** what's the honest one-line summary of M5's threshold? *(On held-out data it removed the only wrong answer and cost one or two correct answers per set. The evidence is thin, one or two errors in 139, so it's re-derived whenever the model or prompts change.)*

---

## Level 7 of 7: Problems & fixes ⭐ 🔴

### Problem 1: The threshold flipped between runs 🎲
- **Symptom:** 0.95 in one calibration, 0.0 in the next.
- **Cause:** one wrong answer in 139, so which half it landed in decided the threshold.
- **Fix:** 2-fold calibration, keeping the stricter threshold.
- **Result:** both folds held out at 0 wrong at 0.95.

### Problem 2: One threshold would have refused every "why" answer ✍️
- **Cause:** textual claims always lose 0.1, and the calibration set had none.
- **Fix:** separate thresholds. Text stays at 0 until a "why" calibration set with a trusted grader exists.

### Problem 3: "FY22" claims citing a FY2025 filing 📅 (found by FinanceBench)
- **Symptom:** "AMD's revenue growth in FY22 was driven by…" quoted AMD's **FY2025** 10-K.
- **Cause:** the number reader skips labels like "FY22", so the year check never fired.
- **Fix:** "FY22", "FY2022" and "FY '22" must be years of the evidence, in claims and in the answer text.

### Problem 4: The coverage rule was too strict 🔍 (found by a test)
- **Symptom:** "Revenue **in fiscal 2024** was 1,200 USD" over the claim "Revenue was 1,200 USD" was refused: "fiscal" wasn't covered.
- **Fix:**
  - time words (fiscal, year, quarter) don't count as content;
  - the prose may also draw on **verified quotes**, not just claim text.

### Problem 5: Ambiguous questions count as wrong 🤷
- **Symptom:** 2 "wrong" calibration answers were ambiguity rather than false facts: "gross margin" in dollars, and "how much higher" as a percentage instead of dollars.
- **Lesson:** both scored below 1.0, so **confidence caught them**. That's exactly what it's for.

### Problem 6: An overnight sleep in the middle of a recording 😴
- **Symptom:** one question "took" 1,415 seconds, and later replayed as stale.
- **Fix:** re-recording fills just the stale question, reusing stored model replies.
- **Lesson:** long eval runs need a machine that stays awake.

---

## 🗂️ What M5 added

| File | What |
|---|---|
| [packs/finance/metrics.yaml](../packs/finance/metrics.yaml) | 14 metric definitions |
| [packs/interface.py](../src/verified_rag/packs/interface.py) | `MetricSpec`, `PackSpec.metrics` |
| [verify/verifier.py](../src/verified_rag/verify/verifier.py) | `MetricRule`, `metric_problem`, FY-label year check, `coverage_ratio`, quotes count toward coverage |
| [verify/confidence.py](../src/verified_rag/verify/confidence.py) | `Signals`, `confidence()` |
| [agent/graph.py](../src/verified_rag/agent/graph.py) | collects signals, scores, refuses below the threshold; `Outcome.confidence` and `signals` |
| [agent/tools.py](../src/verified_rag/agent/tools.py) | `ToolOutcome.signals` (name-match scores) |
| [config.py](../src/verified_rag/config.py) | `agent_min_confidence` = 0.95, `agent_min_confidence_textual` = 0 |
| [evals/harness/calibrate.py](../evals/harness/calibrate.py) | 2-fold threshold choice and curve; writes `evals/calibration.json` |
| `build_calib`, `evals/sets/calib.jsonl`, `evals/replay/calib.*` | the 139-question calibration set, recorded and now gated in CI |
| [ADR-13](../docs/adr/0013-confidence-and-metric-rules.md) | the decisions |

---

## 🎯 Interview questions and answers

**Q: How do you decide when an AI system should refuse?**
Two layers. A deterministic verifier refuses anything it can't back with evidence. Above that, a confidence score from warning signs (retries, tool errors, approximate name matches, extra model calls) and a threshold chosen on held-out data: the lowest threshold where the wrong-answer rate stays under 2%. On my calibration set it removed exactly the one wrong answer.

**Q: How did you choose the threshold without overfitting?**
On held-out data, 2-fold. A single split was unstable: with one wrong answer in 139, its position decided the threshold. So I choose on each half, test on the other, and keep the stricter result. I also re-derive it whenever the model or prompts change.

**Q: Why not train a classifier for confidence?**
Sixty-six answered questions with a single error is far too little to learn from. Readable penalties are explainable, and the data chooses the threshold. With more errors, from a bigger benchmark or more models, a learned score becomes worth it.

**Q: How do you stop a correct number being presented as the wrong metric?**
Metric definitions live in the domain pack: operating margin needs operating income and revenue. Evidence carries the concepts it's built from, so a claim naming "operating margin" over income alone is refused. It came from a real FinanceBench failure.

**Q: What does calibration cost?**
Coverage. On held-out data it cost one correct answer per set on smoke, and two on FinanceBench. I report both sides: wrong answers removed and correct answers lost.

---

## 📝 Q&A log (added when you ask about this milestone)

*(Empty so far: questions you ask about M5 will be added here.)*

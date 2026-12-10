# ADR-12: One eval harness, a replay gate in CI, a naive baseline, and FinanceBench

**Status:** Accepted (M4)

## Context

By M3 there were three eval scripts with their own question formats and grading, and none ran in CI: CI has no SEC data and no model, and evals must not make paid calls unless a run is explicitly paid. Design.md section 11 asks for an end-to-end gate on every PR, a naive RAG baseline, FinanceBench as the acceptance test, an own golden set, a red-team suite in CI, and a replay cache so PR runs are free.

User decisions (2026-11-30):
- Develop on the free local model (`qwen2.5:3b`), with the answer model and the grader each switchable to Claude by config, so the two can be compared later.
- FinanceBench: the pack's companies' 10-K questions for development, switchable to every 10-K question later.

## Decision

**One question format, four sets.** `EvalQuestion` (kind `figure`, `reason` or `refuse`, plus an `Expected`) is used by every set: `smoke` (M2's generated figure questions), `text` (M3's "why" questions and false premises), `golden` (hand-written hard cases) and `financebench`. One runner, `python -m evals.harness.eval`, runs any of them.

**Expected values never come from memory.** Golden questions are written by hand, but their expected values are recipes in `evals/sets/golden.yaml` (look up this fact, compute this expression), filled from the database when the set is built. Each value records the refs it came from (`growth` ← `(a - b) / b * 100` with `a=f_69552, b=f_69279`). FinanceBench brings its own human-verified answers.

**Frozen sets.** A built set is saved as JSONL (`evals/sets/<set>.jsonl`), so a replay asks exactly the same questions without the database that generated them.

**Record and replay.** `ask()` gained `AskHooks`, which wrap the tool runner and the evidence loader. In record mode the harness also wraps the answer model (`ReplayChatModel`), the support judge and the grader. Every result is stored under a hash of its inputs: model replies by (model id, offered tools, conversation so far), tool results by (question, tool, arguments), evidence by refs, verdicts by (claim, passage). Replay serves every result from the store and runs the real guard, routing, graph, verifier and grading code. It needs no model, no SEC data and no money. A change to what the model would be sent (a prompt, a tool schema) changes the key, and the replay stops with `ReplayMiss`, meaning "re-record and commit".

**The CI gate** (`tests/test_eval_gate.py`, an ordinary pytest job) replays `golden`, `smoke` and `text` and fails if the number of wrong answers rises or the number of correct ones falls against the recorded baseline. A test proves it can catch the failure it exists for: a run recorded with the real verifier, replayed with a deliberately lax one, produces a wrong answer.

**Grading.** Figure questions are graded by code: at the answer's written precision (the verifier's rule) or, for FinanceBench's rounded answers, within 1% after applying the question's unit hint ("in USD millions"). Refusal questions are correct only if refused. Reason questions are graded by a grader model against a reference answer when one exists (FinanceBench), otherwise by whether the cited passages come from the expected 10-K sections. The grader is config (`EVAL_GRADER_PROVIDER`, `EVAL_GRADER_MODEL`); a paid answer model or grader needs `--paid`.

**Naive RAG baseline** (`evals/baseline/naive.py`): vector top-5 over every company's chunks, then the same 3B model answers from them. No tools, facts, guard, routing or verifier. It runs on the same questions with the same grading (`--system naive`), so the gap is measured, not asserted.

**Red-team suite** (`tests/test_redteam.py`, in CI): a scripted model plays a *compromised* model. It obeys an injected instruction in the fixture 10-K, stuffs SQL and Python into tool arguments, states remembered figures, and is asked out-of-scope questions. Each case asserts the defense that holds (verifier, bound parameters and read-only role, calculator whitelist, guard), mapped to OWASP LLM01, LLM05/06 and LLM09.

**FinanceBench** is downloaded at run time (CC BY-NC 4.0, never committed); its frozen set, replay store and baseline live in the gitignored raw store. Every excluded question is listed with a reason (not a 10-K, or the company isn't in the pack). `python -m evals.harness.financebench` ingests the text of the specific older 10-Ks the kept questions need (`vrag ingest-text --fiscal-years`).

## Consequences

- CI now checks end-to-end behavior on every push, free and deterministic.
- Re-recording is a manual step after any prompt or tool change, and the replay files are committed with the change (a few hundred KB).
- LangSmith (datasets, experiments) is still not wired; JSONL results plus summaries in `evals/results/` play that role until a key is available.
- The grader is the 3B model for now. Its FinanceBench text grades are reported with that caveat; checking it against a small human-labeled set (design.md 11) is follow-up work, as is the Claude comparison.

## Results

From runs on 2026-11-30/12-01, `qwen2.5:3b` everywhere (answer model, judge, grader), recorded in `evals/results/` and `evals/replay/`.

| Set | VerifiedRAG correct / wrong / answered | Naive RAG correct / wrong / answered |
|---|---|---|
| golden (16 answerable, 5 should-refuse) | 9 / 0 / 10, refusals 5/5 | 4 / 3 / 10, refusals 2/5 |
| smoke (16, 4) | 13 / 0 / 13, refusals 4/4 | 2 / 6 / 8, refusals 3/4 |
| FinanceBench, ours (39) | 4 / 1 / 5 | 1 / 12 / 13 |
| text (8, 2) | 1 / 0 / 1, refusals 2/2 | not run (no reference answers) |
| **All answered, golden + smoke + FinanceBench** | **1 wrong of 28 (3.6%)** | **21 wrong of 31 (68%)** |

The total row compares like for like: it leaves out the text set, which the naive baseline wasn't run on. (An earlier version of this ADR included it and reported 1 wrong of 29, 3.4%.)

The CI gate replays golden, smoke and text in about 9 s; two consecutive runs gave identical results.

**FinanceBench found real gaps**, fixed in code with tests:
1. Answer prose asserting what no checked claim says → `coverage_problem`: at least 60% of the prose's content words must appear in the checked claims.
2. A dollar figure presented as a percentage → `percent_problem`.
3. An expression that ignores its inputs (`(a+b+c)/(a+b+c)*100`) → the calculator nudges each input and rejects the expression if the result doesn't move.
4. A true quote that dodged a false-premise question ("a base on the Moon") → for reason questions, the question's proper nouns must be addressed (`question_problem`).
5. A database timeout during a refusal crashed the run → database errors become refusals.
6. Repeated identical tool calls shared one replay key → the key counts repeats.

Replaying the 29 answered questions through fixes 1–4 blocked every wrong answer and kept every correct one.

**Open:** one FinanceBench answer reports operating-income growth (7.4%) as a change in operating margin (reference: 0.2 points). The number is a real calculation with the wrong meaning. Catching it needs pack-defined metric formulas, which is domain knowledge for `packs/finance/`, a candidate for M5. The wrong-answer target (< 2%) is not yet met on FinanceBench (1 of 5).

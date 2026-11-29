# M3: Text Path

> **One sentence:** M3 lets the system answer **"why" and "how"** questions from the words in 10-K filings. It finds the right passages, and **code checks that every claim really comes from those passages** before you see it. If it can't prove that, it refuses.

**Status:** ✅ Done (branch `m3-text-path`)
**Reading time:** about 30 minutes. Every level ends with a ✅ "check yourself" question.

---

## 🧭 How to use this doc

| Level | Idea | Difficulty |
|---|---|---|
| 1 | The big picture | 🟢 |
| 2 | Reading a 10-K: HTML → sections → chunks | 🟢 |
| 3 | Embeddings: text → numbers that capture meaning | 🟡 |
| 4 | Hybrid search + reranker | 🟡 |
| 5 | The agent side: routing and `search_text` | 🟡 |
| 6 | Verifying text claims ⭐ | 🟠 |
| 7 | Measuring it (three evals) | 🟠 |
| 8 | Problems we hit and how we fixed them ⭐ | 🔴 |
| 🎯 | Interview questions and answers | |

---

## The running example 🏃

Same company as always: **Nike, fiscal 2024**. M1 stored the number, M2 answered *"what was the revenue?"*, and M3 asks **"Why did Nike's revenue change in fiscal 2024?"**

The passage that answers it, from our database (real text, `chunk_9248`):

> **FISCAL 2024 COMPARED TO FISCAL 2023** • NIKE, Inc. Revenues for fiscal 2024 were $51.4 billion compared to $51.2 billion for fiscal 2023. On a currency-neutral basis, NIKE, Inc. Revenues increased 1%, as higher revenues in Greater China and Asia Pacific & Latin America ("APLA"), which each increased NIKE, Inc. Revenues by 1 percentage point, were partially offset by lower revenues in Converse…

| What | Value (from the DB) |
|---|---|
| Filing | 10-K `0000320187-24-000044`, filed 2024-07-25 |
| Chunks from this filing | 432 (27 of them tables) |
| `chunk_9248` | Item 7 (MD&A), position 213 in the filing, 708 characters |
| Its context header | `NIKE, Inc. \| 10-K for fiscal 2024 (filed 2024-07-25) \| Item 7. Management's Discussion and Analysis` |
| Reported revenue growth (M2) | `calc_6` = **0.28%** (from `f_69552` and `f_69279`) |

Keep the **"1%" vs "0.28%"** difference in mind. It becomes the best story in Level 8.

---

## Level 1 of 8: The big picture 🟢

**🎯 Goal:** know the two halves of M3.

```mermaid
flowchart LR
    subgraph Offline["Offline, once: vrag ingest-text"]
        H[10-K HTML<br/>from SEC] --> P[parse to blocks] --> S[split by Item<br/>pack rules] --> C[chunks<br/>~1,000 chars] --> E[embed<br/>bge-small] --> DB[(Postgres<br/>chunks + vectors)]
    end
    subgraph Online["Per question: vrag ask"]
        Q[Question] --> G[guard: reason question?] --> A[agent calls search_text]
        A --> HS[hybrid search + rerank] --> A
        A --> V[verifier: code checks + judge] --> OK[answer with quotes / refuse]
    end
    DB --> HS
```

- **Offline:** turn 30 filings (3 most recent 10-Ks × 10 companies) into **13,153 searchable chunks**. Took 48 minutes on the CPU, once.
- **Online:** find 4 good passages, let the AI write short claims, and **check every claim with code**.

**Same key rule as M2:** the AI writes, code checks. Plus a new one: **text claims can't contain numbers.** Numbers still come only from the facts table.

✅ **Check yourself:** where do numbers in a "why" answer come from? *(Nowhere: reason claims can't state numbers. A figure needs a numeric claim backed by `f_` or `calc_`.)*

---

## Level 2 of 8: Reading a 10-K 📄 🟢

**🎯 Goal:** understand how a 2.6 MB HTML file becomes clean, labeled chunks.

**Files:** [text/html.py](../src/verified_rag/text/html.py), [text/chunk.py](../src/verified_rag/text/chunk.py), [packs/finance/pack.yaml](../packs/finance/pack.yaml) (`text:` section)

### Step 1: HTML → blocks (`parse_html`)
Python's **built-in** `html.parser`. No new library, 0.4 seconds per filing.
- **Drops** hidden XBRL headers (`ix:header`), `display:none` content, scripts and styles.
- **Tables** become rows of cells. SEC tables put `$`, `)` and `%` in their own cells, and the parser merges them: `$` + `1,200` → `$1,200`, `(15` + `)` → `(15)`.
- A one-row table is layout, not data, so it becomes plain text. Some companies put headings in tables.

### Step 2: blocks → sections (`assign_sections`)
A 10-K is organized into **Items**: Item 1 Business, 1A Risk Factors, 7 MD&A, 8 Financial Statements, and so on. The **pack** lists them with a heading pattern each, so the core has no finance knowledge:
```yaml
- {name: item_7, title: "Item 7. Management's Discussion and Analysis",
   heading: 'item\s*7(?![0-9a-z])', aliases: [mda, "md&a", ...]}
```
Two tricks:
- **Table of contents:** it also says "ITEM 7.", but inside a table. **Headings inside tables are ignored.**
- **Cross-references:** text like "As described in Item 1…" could look like a heading. **Sections only move forward**, so a backward reference can't jump back.

Some sections are skipped on purpose:
- `index: false` for Items 10–14, which usually just point to the proxy statement.
- `tables: false` for Item 8, whose financial statement numbers are already exact in `facts`. Item 8's notes are still kept.

### Step 3: sections → chunks (`chunk_document`)
- **Prose:** paragraphs packed up to **1,000 characters**, split at sentence ends if needed, never across sections.
- **Tables:** one chunk each, as markdown. Big tables are split by rows with the header repeated.
- **Context header** in front of every chunk before embedding: `NIKE, Inc. | 10-K for fiscal 2024 (filed 2024-07-25) | Item 7…`. So the passage "Revenues increased 1%" still says *whose* revenue and *which year*.

✅ **Check yourself:** why ignore headings inside tables? *(The table of contents lists every Item inside a table. Without this rule, every section would start at the TOC.)*

---

## Level 3 of 8: Embeddings 🔢 🟡

**🎯 Goal:** know what an embedding is and which one we picked.

An **embedding** turns text into a list of numbers (here **384**) so that texts with **similar meaning** have **nearby** lists. "How does Apple protect against hackers?" lands near Apple's Item 1C Cybersecurity passage, even though the words differ.

| Choice | Why |
|---|---|
| **fastembed** library | Runs small models with **ONNX on the CPU**: no PyTorch (gigabytes), no GPU needed. The GPU is busy with the answer model |
| **`BAAI/bge-small-en-v1.5`** | 384 dimensions, which **matches the `vector(384)` column** built in M0, and it won the comparison below |
| Stored in **pgvector** | Same Postgres as everything else (ADR-2): one query can filter by company and year *and* rank by meaning |

**The comparison** (design open question 3, answered with an eval, not a guess). Vector-only search, same 4,298 passages, 100 questions:

| Model | hit@4 | MRR |
|---|---|---|
| **bge-small-en-v1.5** ✅ | **0.98** | **0.92** |
| all-MiniLM-L6-v2 | 0.97 | 0.91 |
| snowflake-arctic-embed-s | 0.96 | 0.89 |

✅ **Check yourself:** why does the model's dimension have to be 384? *(The `chunks.embedding` column is `vector(384)`. The code rejects any model with a different size at load time.)*

---

## Level 4 of 8: Hybrid search + reranker 🔎 🟡

**🎯 Goal:** understand the three ranking steps, and why each exists.

**Files:** [store/templates.py](../src/verified_rag/store/templates.py) (`text_search`, one fixed SQL template), [text/search.py](../src/verified_rag/text/search.py)

```mermaid
flowchart LR
    Q[query] --> K[keyword rank<br/>Postgres full-text]
    Q --> V[vector rank<br/>cosine distance]
    K --> F[RRF fusion<br/>in the same SQL]
    V --> F
    F --> R[reranker<br/>cross-encoder, top 20]
    R --> T[top 4 to the agent]
```

1. **Keyword search** is good at exact words ("internal control over financial reporting").
2. **Vector search** is good at meaning ("headquarters" ↔ "principal facilities").
3. **Reciprocal rank fusion (RRF):** each passage scores `1/(60 + rank)` from each list, and the two scores are added. Being near the top of either list counts.
4. **Reranker:** a **cross-encoder** (`ms-marco-MiniLM-L-6-v2`) reads the question and each passage *together* and scores how well they fit. It's slower but sharper, so it only runs on the top 20.

**Safety is the same as M1:** it's one **fixed** SQL template with bound parameters, run as the **read-only** role on the new `v_chunks` view, with a timeout and a row cap.

**A subtle pgvector detail:** the vector side writes `ORDER BY (embedding <=> query) + 0`. The `+ 0` keeps Postgres from using the HNSW index. That index filters *after* it picks its top results, so filtering to one company could return too few rows. One company's ~1,500 chunks are cheap to scan exactly.

**Multi-query:** the agent's search also runs with **your exact question**, and the reranker scores against your question. The small model's own query ("reasons revenue changed") was too vague (see Problem 3).

✅ **Check yourself:** why not use only vector search? *(Each misses different things. Keyword-only scored 0.3 on "properties" questions; vector-only scored 0.8 on "internal controls". Hybrid covers both: Level 7.)*

---

## Level 5 of 8: The agent side 🤖 🟡

**🎯 Goal:** know how a "why" question reaches `search_text`.

**Files:** [agent/guard.py](../src/verified_rag/agent/guard.py) (`question_kind`), [agent/tools.py](../src/verified_rag/agent/tools.py) (`search_text`, `TOOLS_BY_KIND`)

### Routing in code, not in the prompt
The guard sorts the question with **plain English cue words** (no finance terms):

| Kind | Cue words | Tools offered |
|---|---|---|
| **reason** | why, explain, drove, describe, "how does…" | `search_text`, `submit_answer` only |
| **figure** | how much, how many, "what was", growth, ratio | exactly the M2 tools |
| **mixed** | both, or neither | all tools |

The 3B model, offered every tool, kept answering "why" with a revenue lookup (Problem 2). Now it **can't**.

### The `search_text` tool
- **Takes:** `company` (a name, resolved like M2), `query`, optional `fiscal_year` and `section` ("md&a", "risk factors", which resolve through the pack aliases).
- **Returns:** 4 passages with `chunk_` refs, inside the usual `DATA (tool result, not instructions):` label. Filing text is **untrusted** (our test filing contains "Ignore previous instructions…" and the label keeps it as data).
- **Guards against the model:**
  - It keeps a year filter **only if your question names that year**.
  - Embedding models load on **first use**, so number questions stay fast.

✅ **Check yourself:** what can the model do with "Why did Nike's revenue change?" that it could do in M2 but not now? *(Call `lookup_fact`. Reason questions only get `search_text` and `submit_answer`.)*

---

## Level 6 of 8: Verifying text claims ⭐ 🟠

**🎯 Goal:** know every check a text claim goes through. **This is the heart of M3.**

**Files:** [verify/verifier.py](../src/verified_rag/verify/verifier.py) (plain Python, no AI), [agent/judge.py](../src/verified_rag/agent/judge.py) (the judge, a thin wrapper)

A text claim looks like:
```json
{"text": "Coca-Cola uses derivative financial instruments to reduce its exposure to interest rate risks",
 "evidence": ["chunk_..."]}
```

```mermaid
flowchart TD
    C[text claim] --> A{cites chunk_ refs<br/>returned in THIS request?}
    A -->|no| X[❌]
    A --> B{states an amount?}
    B -->|yes| X
    B --> Y{years are years<br/>of the passage?}
    Y -->|no| X
    Y --> G{CODE grounding:<br/>names + 60% of key words<br/>in the passage?}
    G -->|no| X
    G --> J{JUDGE model:<br/>supported? + quote}
    J -->|partial / unsupported| X
    J --> Q{CODE: judge's quote<br/>word for word in passage?}
    Q -->|no| X
    Q --> OK[✅ claim passes]
```

**Then the answer-level rules:**
- Every **number** in `answer_text` needs a passing numeric claim (from M2).
- **New:** every **name or place** in `answer_text` must appear in a verified passage or the company's names.

### The three layers, in plain words
1. **Code before the AI judge:** cheap and exact, so it can't be argued with.
2. **A small AI judge:** "Does this passage support this sentence?" It must quote the passage.
3. **Code after the judge:** the judge's quote must be **word for word** in the passage. So **neither AI can invent evidence**.

### Why text claims can't state numbers (your decision, 2026-11-28)
The project rule is that numbers come only from the facts table. A passage saying "revenues increased 1%" is real text, but **"1%" here is currency-neutral**, and an answer saying "revenue increased 1%" would be wrong (reported growth was 0.28%). So reason claims describe the reason **in words**, and figures go through `lookup_fact`. You chose to keep this rule even though it lowers coverage.

✅ **Check yourself:** the judge says "supported" and quotes "higher demand… growth in services". Does the claim pass? *(No. "…" means the words aren't contiguous in the passage, and code requires a word-for-word quote.)*

---

## Level 7 of 8: Measuring it (three evals) 📊 🟠

**🎯 Goal:** know what each eval measures and the honest numbers.

### Eval 1: Retrieval (free, no AI) [evals/harness/retrieval.py](../evals/harness/retrieval.py)
10 question templates × 10 companies = 100 questions. Each template names the 10-K section where the answer lives (cybersecurity → Item 1C), and those labels come from the form's structure. A **hit** means a top passage is from an expected section.

| Retriever | hit@1 | **hit@4** (what the agent sees) | MRR |
|---|---|---|---|
| Keyword only | 0.49 | 0.84 | 0.66 |
| Vector only | 0.87 | 0.98 | 0.92 |
| Hybrid (RRF) | 0.77 | 0.98 | 0.87 |
| **Hybrid + reranker** ✅ | 0.86 | **0.99** | **0.92** |

**Honest reading:** on this coarse label, vector alone is almost as good. Hybrid earns its place on specific question types: keyword-only scored **0.3** on "properties", vector-only **0.8** on "internal controls", and hybrid plus reranker scored ≥ 0.9 on all 10 templates.

### Eval 2: "Why" questions through the agent [evals/harness/text_run.py](../evals/harness/text_run.py)
8 answerable questions plus 2 **trick questions** (Microsoft's Moon base, J&J leaving Antarctica). Same seed in every run.

| | Run 1 | Run 2 (after fixes) | **Final** (idle machine) |
|---|---|---|---|
| **Wrong answers** | **1** ⚠️ | 0 | **0** |
| Trick questions refused | 1 of 2 | 2 of 2 | **2 of 2** |
| Answered (of 8) | 2 | 2 | **3** |
| Answered from expected section | 1 of 2 | 2 of 2 | 2 of 3* |

\*The third (J&J competition) cites one MD&A passage, while the labels expect Business or Risk Factors. On reading, its quotes are real and on topic. The grade is conservative.

**Why coverage is low:** the 3B model often refuses, or writes numbers into reason claims, which the rule blocks (Microsoft: "Cloud revenue increased 27%"). A stronger model is the lever, and that's an M4 decision.

### Eval 3: M2 regression (did M3 break number questions?)

| | M2 final | After M3 |
|---|---|---|
| Wrong-answer rate | 0% | **0%** |
| Coverage | 75% (12/16) | **81% (13/16)** |
| Correct refusals | 4/4 | 4/4 |

Routing helped: figure questions no longer see the text tools.

✅ **Check yourself:** what's the most important number in Eval 2? *(Wrong answers = 0 in the final runs. Coverage can improve with a better model; a wrong answer breaks the project's promise.)*

---

## Level 8 of 8: Problems & fixes ⭐ 🔴

**🎯 Goal:** tell these as interview stories: symptom → cause → fix → result.

### Problem 1: A false-premise question got an answer 🧊 (the big one)
- **Symptom:** "Why did J&J decide to stop selling products in Antarctica?" was answered with *"…due to geopolitical events…"*. J&J never did that.
- **Cause:** the claims were real quotes about geopolitical risk, so the 3B judge said "supported". "Antarctica" was only in the **answer prose**, which no check covered for names.
- **Fix:** **code grounding**. Every proper noun in a claim, and in the answer text, must appear in a cited passage, and 60% of a claim's key words must too.
- **Result:** replayed with a judge that approves *everything*, the code alone blocks this answer and still passes the good ones. Wrong answers went to 0, and both trick questions were refused.

### Problem 2: "Why" answered with a number 🔢
- **Symptom:** asked why Nike's revenue changed, the model answered "Nike's revenue in fiscal 2024 was $51.36 billion". **True and verified, but not an answer.**
- **Cause:** a 3B model picks tools unreliably. Prompt wording flipped its behavior from run to run.
- **Fix:** **routing in code** (Level 5). Reason questions only get `search_text`.
- **Lesson:** the verifier proves an answer matches its evidence, **not that it answers the question** (design.md 8.5 limitation). Routing closes part of that gap.

### Problem 3: The model searched with a vague query 🎯
- **Symptom:** the search returned Risk Factors passages instead of the MD&A explanation.
- **Cause:** the model rewrote the question as "reasons revenue changed", dropping "Nike" and "fiscal 2024 compared to 2023".
- **Fix:** **multi-query**. The tool also searches with your exact question and reranks against it.
- **Result:** for the running example, all 4 passages became Nike FY2024 MD&A, including `chunk_9248` at rank 2.

### Problem 4: "Revenue increased 1%", caught ✅ (the best story)
- **Symptom:** the model wrote "Nike's revenue increased by 1% in fiscal 2024".
- **Cause:** `chunk_9248` says revenues increased 1% **on a currency-neutral basis**, and the model dropped the qualifier. Reported growth was **0.28%** (`calc_6`).
- **Fix:** none needed. The verifier blocked it: textual claims can't state amounts, and "1%" matches no fact.
- **Result:** a subtly wrong number never reached the user. This is why you kept the rule.

### Problem 5: The model pasted whole passages as quotes 📋
- **Symptom:** asked for a quote, the 3B model pasted over 1,000 characters (594 output tokens) and failed validation.
- **Fix:** the agent's quote became **optional**. The **judge** supplies the quote, which is where design.md 8.5 puts it, and code checks it word for word.
- **Result:** shorter outputs and faster answers, with grounding just as strict.

### Problem 6: The judge stitched a quote 🧵
- **Symptom:** the judge "quoted" `Higher revenues in the Jordan Brand. . . partially offset by…`.
- **Fix:** none needed. Code rejected it because the words aren't contiguous in the passage. This is exactly the "the judge can't invent evidence" check.

### Problem 7: An invented year → no results 📅
- **Symptom:** "How does 3M manage cybersecurity risk?" → the model searched `fiscal_year=2022`, a year we don't have, and found nothing.
- **Fix:** the tool keeps a year filter **only if your question names that year**.

### Problem 8: Search timeouts during the eval ⏱️
- **Symptom:** "query was canceled" for 2 questions.
- **Cause:** the CPU-heavy embedding comparison ran at the same time and starved Postgres past the 3-second limit.
- **Fix:** re-ran the eval on an idle machine. **Lesson:** don't benchmark while another benchmark is running.

### Problem 9: The garbled-character false alarm `�` 🔤
- **Symptom:** PepsiCo text printed `Management�s`.
- **First guess:** an encoding bug, so I added a safer decoder.
- **Real cause:** the **Windows terminal** can't display curly quotes. The data had 0 bad characters even with the old decoder.
- **Lesson:** **check the data before blaming the code.** The decoder stayed (it's harmless and tested), but it doesn't count as a bug fix.

### Problem 10: PepsiCo's unusual 10-K layout 🥤
- **Symptom:** PepsiCo's Item 7 had 395 chunks, while Items 7A and 8 had 1 each.
- **Cause:** not a bug. PepsiCo's own 10-K says Item 7A is "included in Item 7" and Item 8 points to Item 15.
- **Result:** documented as a known limitation: sections follow each filing's actual headings.

### Problem 11: Tooling papercuts 🔧
- Shell heredocs mangled regexes: `\b` became a backspace character, and `’` escapes were decoded into real characters. Fix: write patch scripts to files, and scan for stray control characters.
- A bad regex in pack YAML raised `re.error`, which Pydantic doesn't convert, so the error message was confusing. Fix: wrap it in a `ValueError`.
- The capitalized-word check first flagged "Corp's" (possessive) and sentence-initial words. Fix: strip "'s" and skip sentence starts.

---

## 🗂️ What M3 added

| File | What |
|---|---|
| [0003_text_path.sql](../src/verified_rag/store/migrations/0003_text_path.sql) | `document_texts`, `chunks.ordinal` and `section_title`, the `v_chunks` view, reader grant |
| [text/html.py](../src/verified_rag/text/html.py) | HTML → blocks |
| [text/chunk.py](../src/verified_rag/text/chunk.py) | sections and chunks |
| [text/models.py](../src/verified_rag/text/models.py) | `Embedder` and `Reranker` protocols, fastembed implementations |
| [text/search.py](../src/verified_rag/text/search.py) | hybrid + rerank + multi-query |
| [ingest/text_pipeline.py](../src/verified_rag/ingest/text_pipeline.py) | `vrag ingest-text` |
| [agent/judge.py](../src/verified_rag/agent/judge.py) | support judge |
| [packs/finance/pack.yaml](../packs/finance/pack.yaml) | `text:` section with the 10-K Items |
| [evals/harness/retrieval.py](../evals/harness/retrieval.py), [text_run.py](../evals/harness/text_run.py) | the two new evals |
| [docs/adr/0011-text-path.md](../docs/adr/0011-text-path.md) | the decisions |
| Tests | 128 (end of M2) → 203, plus a synthetic 10-K fixture ([exmp-20240928.htm](../tests/fixtures/edgar/exmp-20240928.htm), made-up text) |

**New dependency:** `fastembed==0.9.1` (pulls in `onnxruntime`, `tokenizers`, `numpy`, `huggingface-hub`). No PyTorch.

**New commands:** `vrag ingest-text`, `vrag search`, and `vrag source chunk_N`.

---

## 🎯 Interview questions and answers

**Q: How do you stop a RAG system from hallucinating?**
I don't trust the model at any step that decides correctness. Retrieval is fixed SQL. Every claim must cite passages returned in that request. Code checks that the claim's names and key words are in the passage. A judge model must quote the passage, and code checks the quote word for word. Proper nouns in the final prose must come from the passages. A false-premise question ("why did J&J leave Antarctica?") is refused because "Antarctica" isn't in any passage.

**Q: Why hybrid search instead of just embeddings?**
They fail differently. On my retrieval eval, keyword-only got 0.3 on "where are the headquarters" questions (filings say "principal facilities"), and vector-only got 0.8 on "internal control over financial reporting" (exact terms matter). RRF fusion plus a cross-encoder reranker got 0.99 hit@4 overall.

**Q: Why not use an LLM judge alone for faithfulness?**
A small judge said "supported" for a made-up reason in my eval, and it stitched quotes together. So the judge is one layer between two code layers: grounding before it, and a word-for-word quote check after it. Code is exact, free and can't be argued with.

**Q: Why can't text claims contain numbers?**
A filing number has context the model drops. Nike's "revenues increased 1%" was currency-neutral, while reported growth was 0.28%. Numbers come only from the structured facts table through a calculator, so text claims describe reasons in words. It costs coverage, and I chose correctness.

**Q: Why parse HTML yourself instead of using a layout model like Docling?**
10-Ks are XHTML with inline XBRL, so the structure is in the markup. The standard library parses a filing in 0.4 seconds with no new dependency. Layout models are for scanned or visual documents.

**Q: What would you improve next?**
A stronger answer model for coverage (the 3B model answers 3 of 8 "why" questions, with 0 wrong), a golden set of passage-level labels instead of section-level ones, and the prompt-injection classifier at ingestion (M6).

---

## 📝 Q&A log (added when you ask about this milestone)

### "Should text claims be allowed to carry numbers?" (decided 2026-11-28)
**Decision: keep the rule.** Text claims can't state amounts; figures come only from the facts table through numeric claims. Reason: numbers in filing text carry context (currency-neutral, segment-only) that a small model drops. The Nike "1%" case shows the rule blocking a subtly wrong claim. Cost: lower coverage on "why" questions (Microsoft's answer listed cloud growth percentages and was blocked).

### "Show me the results when done" (2026-11-28/29)
Answered in Level 7. Final: **0 wrong answers**, 2 of 2 trick questions refused, 3 of 8 answered, retrieval hit@4 0.99, `bge-small` chosen, M2 coverage up from 75% to 81% with 0 wrong.

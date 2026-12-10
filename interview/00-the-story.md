# The Story of VerifiedRAG: One Question, Seven Milestones

> **One sentence:** I built a system that answers questions about company filings, and it never gives you a number or a reason it can't prove.

**Reading time:** about 30 minutes, in 9 short chapters. Each chapter ends with a 🔗 **link** to the next, so you can feel how every milestone grew out of the one before.

**How to use this doc:**
- Read it **first**, before the milestone docs. It's the map; [M0](M0-skeleton.md), [M1](M1-facts-path.md), [M2](M2-agent-and-verifier.md), [M3](M3-text-path.md), [M4](M4-evals.md), [M5](M5-calibration.md) and [M6](M6-production.md) are the territory.
- In an interview, this is the story you **tell**. The milestone docs are where you go when they ask "how exactly?".

---

## The whole story on one page 🗺️

```mermaid
flowchart LR
    P["😟 Prologue<br/>AI makes up<br/>numbers"] --> M0["🏠 M0<br/>Build the house<br/>(database, tools)"]
    M0 --> M1["🔢 M1<br/>Get the real numbers<br/>(SEC data, no AI)"]
    M1 --> M2["🤖 M2<br/>Let an AI ask,<br/>code checks"]
    M2 --> M3["📄 M3<br/>Answer 'why'<br/>from the text"]
    M3 --> M4["📊 M4<br/>Measure it honestly<br/>(baseline, benchmark, CI)"]
    M4 --> M5["🎚️ M5<br/>How sure is it?<br/>(confidence, threshold)"]
    M5 --> M6["🌐 M6<br/>Open the doors safely<br/>(API, limits, web, AWS)"]
    M6 --> E["🔭 Next<br/>Real users"]
```

**The one question that runs through every chapter:**

| Chapter | The question we can answer | Answer |
|---|---|---|
| M0 | *(none yet: we build where the answer will live)* | an empty `facts` table |
| M1 | "Nike, revenue, fiscal 2024?" typed as a **command** | `f_69552` = 51,362,000,000 USD |
| M2 | "What was Nike's revenue in fiscal 2024?" in **plain English** | "$51.36 billion" ✅ verified |
| M3 | "**Why** did Nike's revenue change in fiscal 2024?" | passage `chunk_9248` from Nike's MD&A, every claim checked |
| M4 | All of the above as **eval questions**, compared with naive RAG | VerifiedRAG 3.6% wrong vs. naive RAG 68% |
| M5 | The same answer, now with a **confidence score** | "$51.36 billion", confidence 1.00 |
| M6 | The same question from a **web page**, signed in, streamed live | "$51.36 billion"; click `f_69552` to see the filing |

---

## 😟 Prologue: the problem

**🎯 Goal:** be able to explain in 20 seconds why this project exists.

Ask a chatbot "What was Nike's revenue in fiscal 2024?" and it will answer **confidently**. It might be right. It might be a year off, a different company's figure, or a number it made up. You can't tell which, and **neither can it**.

In finance, a confident wrong number is worse than no answer.

So the project makes one promise, and every milestone exists to keep it:

> **Every number and claim is traced to its source and checked by code. If it can't be checked, the system refuses.**

Two consequences shape everything that follows:
1. **The AI never decides what's true.** It can choose which tool to call and how to word the answer. Code fetches the data, does the math, and checks every claim.
2. **"I can't answer that" is a good outcome.** A refusal with the evidence found is honest. A wrong answer breaks the promise.

🔗 **Link to M0:** to check claims against sources, we first need somewhere to keep the sources, with rules no bug can break.

---

## 🏠 Chapter 1, M0: Build the house

**🎯 Goal:** know what M0 built and why it matters later.

**Before M0:** nothing. **After M0:** an empty but working house.

```mermaid
flowchart TB
    subgraph House["What M0 built"]
        DB[("Postgres + pgvector<br/>in Docker, port 5433")]
        MIG["Migrations<br/>numbered SQL files,<br/>checksummed"]
        CI["CI<br/>lint · types · tests<br/>on every push"]
    end
    MIG --> DB
    DB --> T1["facts table<br/>(empty, waiting for M1)"]
    DB --> T2["chunks table<br/>vector(384)<br/>(empty, waiting for M3)"]
```

**The decisions that pay off later:**

| M0 decision | Where it pays off |
|---|---|
| A rule *inside the database*: only one "latest" value per figure and period | M1: three filings report Nike's FY2024 revenue, and the database itself guarantees one wins |
| A `chunks` table with a 384-number vector column, built before any text existed | M3: the embedding model was chosen partly because it produces exactly 384 numbers |
| Forward-only migrations: never edit an old one | M1 added `0002`, M3 added `0003`, and nothing old ever broke |
| Integration tests on a real Postgres, not mocks | M1–M3: every safety rule (read-only role, views) is tested for real |

**First lesson (a debugging story):** the password was "wrong". Really, two other Postgres installs were already on port 5432, so we were talking to the wrong server. Fix: our database moved to **5433**. *Check your assumptions before you check your code.*

🔗 **Link to M1:** the house is ready, but the shelves are empty. Next, fill them with real, exact numbers, without any AI.

---

## 🔢 Chapter 2, M1: Get the real numbers (no AI)

**🎯 Goal:** see how a number gets from the SEC into our database, cleaned and traceable.

**The key idea:** don't read numbers off a PDF. Companies already file **machine-readable** numbers (XBRL) with the SEC. Each number arrives with a tag ("revenue"), a unit (USD) and exact dates.

```mermaid
flowchart LR
    SEC["SEC EDGAR<br/>XBRL data"] --> C["connector<br/>rate-limited,<br/>cached"]
    C --> N["normalize<br/>tags → concepts<br/>dates → fiscal year"]
    N --> F[("facts<br/>f_69552")]
    F --> L["lookup / calc<br/>fixed SQL,<br/>read-only"]
```

### Following our number 🏃
Nike's fiscal 2024 revenue appears in **three different annual reports**, because each 10-K repeats earlier years for comparison:

| Fact | Filed | Is it the latest? |
|---|---|---|
| `f_69018` | 2024-07-25 | no |
| `f_69280` | 2025-07-17 | no |
| **`f_69552`** | **2026-07-15** | **✅ yes: newest filing wins** |

All three say **51,362,000,000 USD** for the period 2023-06-01 to 2024-05-31. If a company **restates** a number, the newest filing wins, and the answer says which filing it came from.

### The big M1 decision: fiscal years come from dates, not labels
The SEC's own "fiscal year" field describes the *filing*, not each number, and a 10-K contains three years of numbers. So each number's fiscal year is computed from **its own dates** plus the company's year end (ADR-9).

**A debugging story worth telling:** Johnson & Johnson's fiscal year "ends" on **January 3** in some years, a 52/53-week calendar. That pushed every J&J number into the wrong year: **1,656 mismatches**. Fix: a year end in the first days of January means "December 31". Result: **0 mismatches**.

### And: calculations by reference
`vrag calc "(a - b) / b * 100" a=f_69552 b=f_69279` gives **`calc_6` = 0.283109%**.
- It takes **IDs, not numbers**, so nobody (later: no AI) can slip in a made-up value.
- The math uses exact `Decimal` arithmetic and checks units.
- The result is stored with its inputs, so it can be **recomputed** later.

🔗 **Link to M2:** we can now answer exactly, but only if you type `vrag lookup NKE revenue --year 2024`. People ask in sentences. Time to add an AI, carefully.

---

## 🤖 Chapter 3, M2: Let an AI ask, and let code check

**🎯 Goal:** understand the deal we made with the AI.

**The deal:** the AI may **decide** (which tool, which words). Only code may **compute** and **verify**.

```mermaid
flowchart LR
    Q["'What was Nike's revenue<br/>in fiscal 2024?'"] --> G[guard<br/>advice? forecast?]
    G --> A[🤖 agent<br/>chooses a tool]
    A --> T[lookup_fact<br/>fixed SQL]
    T -->|"f_69552"| A
    A --> V[✅ verifier<br/>plain code]
    V -->|pass| OK["$51.36 billion<br/>+ source"]
    V -->|fail| R[refuse +<br/>evidence found]
```

### What the verifier checks (the heart of the whole project)
The AI submits its answer as structured **claims**, each citing evidence IDs. Then code checks that:
1. every cited ID was actually returned by a tool **in this conversation** (no guessed IDs);
2. every number matches the evidence **at the precision it's written** ("$51.36 billion" matches 51,362,000,000; "$51.4 billion" also matches; "$52 billion" doesn't);
3. every year is a year of the evidence;
4. the company named is the company in the evidence;
5. every calculation is **re-done** from its inputs;
6. **every number in the prose** belongs to a checked claim.

### The real trace (Nike, free local model)
```text
[  1.9s]   tool lookup_fact(fiscal_year=2024, company='Nike', concept='revenue')
[  2.0s]     -> ok: 1 ref(s): f_69552
[  4.7s] verify: passed
Nike's revenue in fiscal 2024 was $51.36 billion.
verified (2 model calls, 4.1s)
```

### The M2 story worth telling: a small AI forced a better design
We used a **free 3B model** on a 4 GB laptop GPU (the first model tried took **419 seconds per call**, so we switched). The small model kept **guessing IDs** and fumbling multi-step tools.

Instead of blaming the model, we **redesigned the tools**: they take *names* ("Nike", "revenue") and resolve them inside, refusing if a name is ambiguous.

| | Before | After (ADR-10) |
|---|---|---|
| Coverage (answered ÷ answerable) | 19% | **75%** |
| Wrong answers | 0% | **0%** |

Both runs had **zero wrong answers**. When the AI struggled, the system refused. **The verifier made the system safe; the redesign made it useful.**

🔗 **Link to M3:** we can say *what* Nike's revenue was. The natural next question is *why* it changed, and that answer isn't a number in a table. It's in the words of the filing.

---

## 📄 Chapter 4, M3: Answer "why" from the text

**🎯 Goal:** see how the same promise ("checked or refused") extends from numbers to sentences.

**The new problem:** checking a *number* is easy for code. How do you check a *sentence* like "revenue grew because of China"?

### Part 1: turn filings into searchable pieces (offline, once)
```mermaid
flowchart LR
    H["10-K HTML<br/>2.6 MB"] --> S["split by Item<br/>(rules in the pack)"]
    S --> C["chunks<br/>~1,000 chars each"]
    C --> E["embed<br/>384 numbers each"]
    E --> DB[("13,153 chunks<br/>30 filings")]
```
Nike's FY2024 10-K became **432 chunks**. One of them, `chunk_9248` from Item 7 (MD&A), says:

> NIKE, Inc. Revenues for fiscal 2024 were $51.4 billion compared to $51.2 billion for fiscal 2023. On a currency-neutral basis, NIKE, Inc. Revenues increased 1%, as higher revenues in Greater China and Asia Pacific & Latin America ("APLA")… were partially offset by lower revenues in Converse…

### Part 2: find the right pieces (per question)
Two searches are run together, because each misses different things:
- **keyword:** exact words;
- **meaning (vectors):** "headquarters" finds "principal facilities".

The two rankings are fused, and a **reranker** reads each candidate with the question and keeps the best 4. **Result: the right section is in the top 4 for 99% of questions.**

### Part 3: check sentences, three layers deep
```mermaid
flowchart LR
    C["claim +<br/>cited passage"] --> K1["🧮 code<br/>names & key words<br/>in the passage?"]
    K1 --> J["🤖 judge<br/>'supported?'<br/>+ a quote"]
    J --> K2["🧮 code<br/>quote word for word<br/>in the passage?"]
    K2 --> OK["✅"]
```
Code before the judge, code after it, so **no AI can invent evidence**. The same rule from M2 also holds: **text claims can't contain numbers.** Numbers still come only from M1's facts table.

### The two best stories in the whole project ⭐

**Story 1: "Revenue increased 1%", caught.**
- The AI read `chunk_9248` and wrote "Nike's revenue increased by 1%".
- But the passage says 1% **currency-neutral**. Reported growth was **0.28%**, which is `calc_6` from M1.
- The verifier blocked it: a text claim may not state a number, and "1%" matches no fact.
- **M1's calculator caught an M3 mistake.** That's the milestones working together.

**Story 2: the Antarctica trap.**
- A trick question: "Why did Johnson & Johnson decide to stop selling products in Antarctica?" (it never did).
- The first version answered with real quotes about "geopolitical events", and the small AI judge **approved it**.
- Fix: a **code** check. Every name in the answer must appear in a cited passage. "Antarctica" appears in none.
- After the fix: **0 wrong answers, and both trick questions refused.**
- Lesson: never let an AI be the last line of defense.

### M3 by the numbers
| | Result |
|---|---|
| Search: right section in top 4 | **99%** |
| "Why" questions: wrong answers | **0** |
| Trick questions refused | **2 of 2** |
| "Why" questions answered | 3 of 8 (the small model often refuses instead) |
| Number questions from M2 (regression check) | **81%** answered, 0 wrong (up from 75%) |

🔗 **Link to M4:** the system looks safe, but on small sets we wrote ourselves. Is it still right on questions *we didn't write*? And how much better is it than plain RAG, really?

---

## 📊 Chapter 5, M4: Measure it honestly

**🎯 Goal:** see how M4 turned "it's safer" into a number, and what the numbers taught us.

**Three new things:**

```mermaid
flowchart LR
    Q["Same questions<br/>golden · smoke · FinanceBench"] --> V["VerifiedRAG"]
    Q --> N["Naive RAG<br/>top-5 passages → answer"]
    V --> G["Same grading<br/>code for numbers"]
    N --> G
    V -. record once .-> R[("Replay store")]
    R -. replay in CI, free .-> CI["CI gate<br/>fails if answers get worse"]
```

1. **A naive RAG baseline**, the textbook pipeline, with the same model and the same questions.
2. **FinanceBench**, a public benchmark with human-verified answers.
3. **A CI gate**: record a run once, then replay it on every push with no AI model and no cost. A test **proves** the gate fails when the verifier is broken.

**The headline:**

| | VerifiedRAG | Naive RAG |
|---|---|---|
| Wrong answers, of all answered | **3.6%** (1 of 28) | **68%** (21 of 31) |

Our running example became golden-set questions. "Nike's revenue in fiscal 2024" (expected value built from `f_69552`) is answered correctly. "Why did Nike's revenue **double**?" (a false premise) is refused.

### The story worth telling: the benchmark found real bugs ⭐
FinanceBench produced answers that passed every check and were still wrong:
- prose claiming more than its checked claims;
- a dollar figure presented as a "%";
- a calculation that ignored its inputs, `(a+b+c)/(a+b+c)` = 100%;
- a true quote dodging a "Moon base" question.

Each became a code check. Replaying every recorded answer confirmed the fixes blocked the bad answers and kept every good one.

One gap is still open: "change in operating **margin**" answered with income **growth**. It's a real number with the wrong meaning, and catching it needs metric definitions from the finance pack.

🔗 **Link to M5:** the system now *knows* how often it's wrong. Next, it should know *how sure* it is about each answer, and refuse below a threshold.

---

## 🎚️ Chapter 6, M5: How sure is it?

**🎯 Goal:** see how a verified answer gets a confidence score, and how the threshold was chosen from data.

```mermaid
flowchart LR
    D[draft] --> V{verifier}
    V -->|fail| R[refuse]
    V -->|pass| C["confidence<br/>1.0 minus warning signs"]
    C -->|≥ 0.95| OK[answer]
    C -->|< 0.95| R
```

**Three things:**
1. **Metric rules in the pack.** A "margin" must be built from revenue. That fixes M4's last wrong answer: income growth presented as a margin change.
2. **A readable confidence score.** It starts at 1.0 and loses points for warning signs: a retry, tool errors, an approximate name match, extra model calls. Our running example scores **1.00**.
3. **A threshold chosen on held-out data.** On 139 generated questions, the lowest threshold that keeps the wrong-answer rate under 2%, chosen 2-fold, because one error in 139 made a single split flip between 0.95 and 0.0.

**The result:** at **0.95**, the calibration set keeps 65 of 66 verified answers and drops the only wrong one, an ambiguous "gross margin" answered in dollars. Elsewhere it cost one or two correct answers per set. Both sides are reported.

🔗 **Link to what's next:** the system is measured and calibrated. Next, other people should be able to use it, safely and cheaply.

---

## 🌐 Chapter 7, M6: Open the doors, safely

**🎯 Goal:** see what changes when strangers, not just me, can ask questions.

```mermaid
flowchart LR
    U["browser or<br/>another AI agent"] --> A["API:<br/>who are you?<br/>within limits?"]
    A --> G["guard:<br/>an injection attempt?"]
    G --> S["the same agent<br/>+ verifier"]
    S --> U
```

**Four new worries, four answers:**
1. **Who is asking?** Sign-in with Amazon Cognito. The API checks every token's signature, issuer, expiry and type.
2. **Who pays?** Every question reserves its worst-case cost *before* calling the model, under a lock, against a hard **$0.25 a day** cap. Twenty simultaneous questions can't overshoot it.
3. **Can text hijack the model?** A local injection classifier screens questions and every passage. It caught 6 of 8 test attacks, and the 14 real passages it flagged (out of 24,061) were all innocent on review, so it's one layer, and the verifier is still the real defence.
4. **What about other AI agents?** An MCP server lets Claude Desktop or an IDE agent use VerifiedRAG. It goes through the same API, so it can't skip a check.

**The running example, M6 style:** the web page streams "looking up facts… verifying… confidence 1.00", then shows **"$51.36 billion"** with a `f_69552` chip. Click it and you see 51,362,000,000 USD and the link to Nike's filing on sec.gov.

**Where it runs:** AWS Lambda (it costs nothing when idle) with Claude Haiku 5.5, a free Neon database, and secrets in Parameter Store. Everything is Terraform; alarms and a budget email me. It's built and tested locally, and the deploy waits on accounts and keys.

🔗 **Link to what's next:** it can be used. The next question is what real users break.

---

## 🔭 Epilogue: what's next

```mermaid
flowchart LR
    M6["✅ M6<br/>API, limits, web,<br/>MCP, Terraform"] --> D["Deploy<br/>Neon + Haiku,<br/>recalibrate"]
    D --> M7["M7 Users<br/>real questions,<br/>failures become tests"]
```

| Milestone | The question it answers |
|---|---|
| **Deploy** | "Does it hold up on Claude Haiku and real infrastructure?" (eval and recalibration first) |
| **M7** | "What breaks with real users, and does each failure become a test?" |

---

## 🧵 The threads that run through every chapter

These four ideas show up in every milestone. In an interview, they're your "what did you learn?" answers.

### 1. Refuse rather than guess
| M0 | M1 | M2 | M3 |
|---|---|---|---|
| a database rule rejects a second "latest" value | ambiguous names → exit code 2, refused | a failed check → retry once, then refuse | a false premise → refused |

### 2. The AI decides; code computes and checks
| M1 | M2 | M3 |
|---|---|---|
| no AI at all | AI picks tools; code verifies numbers | AI picks passages; code verifies words and quotes |

### 3. Measure, don't guess
- M1: "1,656 mismatches" led to the J&J fix, then 0.
- M2: "19% coverage" led to the tool redesign, then 75%.
- M3: "1 wrong answer" led to the grounding check, then 0. "Which embedding model?" got a 3-model comparison instead of a guess.
- M4: a public benchmark found four kinds of verified-but-wrong answers, and each became a code check. A baseline turned "safer" into "3.6% vs 68% wrong".
- M5: the threshold flipped between runs, which showed the evidence was thin, so the method became 2-fold and stricter instead of hiding the flip.
- And the honesty rule: **no metric goes in the README unless an eval produced it.**

### 4. Build for a small, free model, and get a better design
Using a free 3B model wasn't just about cost. Its mistakes exposed every weak spot:
- it guessed IDs, which led to name-based tools;
- it picked the wrong tool, which led to routing in code;
- it judged too leniently, which led to code grounding.

A stronger model would have **hidden** those weak spots. Now they're fixed for every model.

---

## 🎤 Telling it in an interview

### The 30-second version
> "I built VerifiedRAG, which answers questions about SEC filings and never states a number or reason it can't prove. Numbers come from structured XBRL data through fixed SQL, and math goes through a calculator that takes IDs, not values. For 'why' questions it searches the filing text with hybrid search and a reranker. Every claim is checked by code: numbers at their written precision, and sentences against their passages. On the same free 3B model, 3.6% of its answers were wrong versus 68% for plain RAG, it refused every trick question, and a replay-based CI gate checks that on every push for free."

### The 2-minute version: tell it as the chapters
1. **Problem:** AI states numbers confidently and wrongly (Prologue).
2. **Foundation:** real numbers from SEC XBRL, fiscal years computed from dates, and a J&J bug found by measuring (M1).
3. **Agent:** the AI chooses, code verifies. A small model forced a tool redesign: 19% → 75% coverage, 0 wrong (M2).
4. **Text:** hybrid search at 99% top-4, three-layer checking, and the "1%" and Antarctica stories (M3).
5. **Proof:** a naive baseline and FinanceBench (3.6% vs 68% wrong), the bugs the benchmark found, and a free CI gate that's proven to fail when it should (M4).
6. **Calibration:** a confidence score with a threshold chosen 2-fold on held-out data, and metric rules so a real number can't be the wrong metric (M5).
7. **Next:** production (Epilogue).

### Follow-up questions to expect
| They ask | Go to |
|---|---|
| "How do you check a number?" | [M2, Level 6](M2-agent-and-verifier.md) |
| "How do you get fiscal years right?" | [M1](M1-facts-path.md) |
| "Why hybrid search?" | [M3, Level 4](M3-text-path.md) |
| "How do you stop hallucinated reasons?" | [M3, Level 6 and Problem 1](M3-text-path.md) |
| "Why a small model?" | [M2, Level 8](M2-agent-and-verifier.md) and Thread 4 above |
| "How do you evaluate it?" / "How is it tested in CI?" | [M4, Levels 1, 4, 5](M4-evals.md) |
| "When does it refuse?" / "How confident is it?" | [M5, Levels 1, 3, 5](M5-calibration.md) |
| "What would you do differently?" | M3 interview Q&A, M4 Problem 8 (right number, wrong meaning) |

---

✅ **Check yourself (the whole story):** a user asks "Why did Nike's revenue grow 1% in fiscal 2024?" Which milestones are involved, and what happens? *(M3 finds `chunk_9248`, and the agent can explain the reasons in words. But "grew 1%" in the answer is a number, so it needs evidence from M1's facts table. Reported growth there is 0.28% (`calc_6`), which doesn't match "1%", so the verifier blocks any answer that repeats it. The honest answer explains the reasons and doesn't state a growth figure it can't back. Every milestone plays a part.)*

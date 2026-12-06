# Interview Prep: Milestone Implementation Notes

**What this folder is:** a plain-language walkthrough of everything built so far, milestone by milestone, written for interview revision.

**How each doc is built (flow-friendly):**
- 🎯 One idea per level, each with a goal stated up front
- 🟢 → 🔴 Levels get harder slowly
- ✅ A quick "check yourself" question at the end of every level
- 🏃 **One running example across all milestones:** *Nike's revenue in fiscal 2024*, with real values from our database
- ⭐ A **Problems & fixes** section (symptom → cause → fix → result) that works as an interview story bank
- 🎯 Interview Q&A at the end
- 📝 A **Q&A log**: any question you ask about a milestone later gets answered and added there

---

## ⭐ Start here: [The Story of VerifiedRAG](00-the-story.md)

All milestones as one story, following one question about Nike from an empty database to a checked "why" answer. Read it first; the milestone docs below are the details.

---

## Milestones

| | Milestone | One sentence | Doc |
|---|---|---|---|
| ✅ | **M0** Skeleton | Tools, database, safe migrations, CI | [M0-skeleton.md](M0-skeleton.md) |
| ✅ | **M1** Facts path | SEC numbers → cleaned → stored → looked up and calculated, no AI | [M1-facts-path.md](M1-facts-path.md) |
| ✅ | **M2** Agent + verifier | A small AI fetches numbers with tools; code checks every number | [M2-agent-and-verifier.md](M2-agent-and-verifier.md) |
| ✅ | **M3** Text path | Answer "why" questions from filing text; code checks every claim against its passage | [M3-text-path.md](M3-text-path.md) |
| ✅ | **M4** Evals | Measured against naive RAG and FinanceBench; a free replay gate in CI | [M4-evals.md](M4-evals.md) |
| ✅ | **M5** Calibration | A confidence score; a refusal threshold chosen on held-out data; metric rules | [M5-calibration.md](M5-calibration.md) |
| ✅ | **M6** Production | API with sign-in, limits and a spend cap; injection classifier; MCP server; web app; Terraform for AWS | [M6-production.md](M6-production.md) |

---

## The running example across milestones 🏃

```mermaid
flowchart LR
    M1["M1<br/>SEC → facts table<br/>Nike FY2024 revenue<br/>= 51,362,000,000 USD<br/>(f_69552)"] --> M2["M2<br/>'What was Nike's revenue<br/>in fiscal 2024?'<br/>→ agent → verifier<br/>→ $51.36 billion ✅"]
    M2 --> M3["M3<br/>'Why did Nike's revenue<br/>change in fiscal 2024?'<br/>→ chunk_9248 (MD&A)<br/>→ claims checked by code"]
```

---

## 60-second project pitch 🎤

> VerifiedRAG answers questions over SEC filings where **every number is traced to its source and checked by code**. Numbers come from structured XBRL data by exact lookup, not from the model's memory. The model only *chooses* tools; a calculator does math by reference, and a deterministic verifier checks every number in the answer at its written precision before anything is returned. If verification fails, it refuses and shows the evidence it found. I measure it with an eval harness. For "why" questions it searches filing text with hybrid search and a reranker (99% hit@4), and code checks every claim against its passage. I measured it against a naive RAG baseline on the same free 3B model: 3.4% of its answers were wrong versus 68%, and a record-and-replay CI gate checks that on every push without calling a model.

---

## Where else to look
- [docs/design.md](../docs/design.md): the full design
- [docs/code-map.md](../docs/code-map.md): diagrams of how the code connects
- [docs/adr/](../docs/adr/): why each big decision was made

# Evaluation Rubric — SIAM Intelligence Hub

How we know the four LLM features actually work. This rubric is the
single source of truth behind the "Evaluation Results" section of the
README and behind the answers to an interviewer's "how do you know it
works?" question.

Evaluation is split by feature, because each feature has a different
notion of "correct" — text-to-SQL is binary, narrative summaries need a
human rubric.

---

## 1. NL Query (text-to-SQL) — AUTOMATED

**Input**  — `evaluation/test_questions.json` (15 questions across 4
categories).
**Runner** — `scripts/05_evaluate.py`.
**Output** — `evaluation/results/nl_query_results.csv` + a printed table.

### Per-question grade

A question is **PASS** if:

1. No exception was raised.
2. The generated SQL is a read-only SELECT that executes cleanly.
3. At least one of the strings in `expected_answer_contains` appears
   (case-insensitive) in the model's answer text.
4. If `expected_sql_must_reference` is non-empty, EVERY string listed
   must appear in the generated SQL (case-insensitive).

A question is **FAIL** otherwise. The runner also records:
- `sql_ok`            — whether the SQL executed
- `answer_match`      — whether answer contained expected snippet
- `sql_match`         — whether the SQL referenced the required columns/values
- `elapsed_seconds`   — how long the full 2-step pipeline took

### Scoring

| Category | Count | Notes |
|----------|-------|-------|
| Direct aggregation | 5 | Must all pass. These are the spine. |
| Multi-dimensional  | 5 | 4/5 is the minimum bar. |
| Trend              | 3 | 2/3 minimum — month phrasing can vary. |
| Edge cases         | 2 | Must say "not found" / "NOT_SUPPORTED". |

**Overall target pass-rate: ≥ 12/15 (80%)**.

### Why this rubric and not something fancier

We deliberately avoid judging numeric answers by parsing them out — the
NL answer phrasing is free-form and an exact-number match is too brittle.
The `expected_answer_contains` list carries a few spellings (`20769`
**and** `20,769`) and the `expected_sql_must_reference` check verifies
the agent USED the right columns regardless of how it phrased the
answer. This is the same "reference-grounded" evaluation approach used
by the LangChain SQL benchmark.

---

## 2. Executive Summary — MANUAL

LLM narrative cannot be graded automatically with high confidence, so
this is a human rubric. Take one month's summary from
`output/monthly_summaries.csv` and score it 0–2 on each dimension:

| Dimension         | 0                           | 1                              | 2                                        |
|-------------------|-----------------------------|--------------------------------|------------------------------------------|
| Factual accuracy  | Any number contradicts CSV  | All numbers correct but wording vague | All numbers correct AND attributed correctly |
| Specificity       | Generic business-speak      | 1–2 specific numbers cited     | Every claim backed by a number or name   |
| Actionability     | No clear recommendations    | Recommendations are generic    | Recommendations point at a specific supplier/tower/metric |
| Structure         | Missing sections            | All sections present but flat  | All sections + scannable bullet formatting |
| Disclaimer        | Missing                     | Present but easy to miss       | Present AND prominent (own line/italic)  |

**Pass criterion: total ≥ 7/10 across the 5 dimensions.**

### Procedure

1. Pick the month: `April 2016` (largest dataset).
2. Open `output/monthly_summaries.csv`, copy the `summary_text` cell.
3. Open `data/processed/incidents_enriched.csv`, filter
   `opened_year_month == '2016-04'`.
4. For each numeric claim in the summary, verify against the filtered
   incidents.
5. Fill in the rubric and paste the scores into
   `evaluation/results/summary_review.md`.

---

## 3. Anomaly Explanations — INJECTION TEST

The explainer is judged by whether it correctly INTERPRETS the data that
triggered the statistical detector.

### Procedure

1. Take the 9 rows in `output/anomalies.csv` and the corresponding rows
   in `output/anomaly_explanations.csv`.
2. For each pair:
   - **Explanation correctness** — does the `explanation` paraphrase the
     actual metric/baseline from `anomalies.csv`? (Yes / No)
   - **Evidence alignment** — do the stated potential causes reference
     entities (supplier / tower / category) that actually appear in the
     source data for that detected_date window? (Yes / No)
   - **Disclaimer present** — is the canonical disclaimer text present
     at the end of the row? (Yes / No)

**Pass criterion: ≥ 80% Yes across the 9 × 3 = 27 checks.**

### Why an injection test and not metric-based

Automated semantic grading of explanations requires a reference answer,
which we don't have. Instead we inject *known* anomalies (the 9 this
script detected are the ground truth) and check that the explanation
refers to the right entity in the right direction.

---

## 4. Root-Cause Hypotheses — EVIDENCE CHECK

Hypothesis generation is hardest to grade because "correct" is
subjective. We grade it on the one thing that CAN be verified: are the
ticket IDs cited as `supporting_evidence` real ticket IDs and do they
actually match the pattern?

### Procedure

1. Generate hypotheses for three patterns:
   - "Recurring network outages causing SLA breach"
   - "Slow resolution for Capgemini tickets"
   - "Repeat incidents in the Applications tower"
2. For each output, take every `ticket_id` in every hypothesis's
   `supporting_evidence`.
3. For each id:
   - Does it exist in `data/processed/incidents_enriched.csv`?
   - Does its row match the pattern (e.g. tower == "Network",
     supplier_name == "Capgemini")?

**Pass criterion: 100% of evidence IDs exist in the data, AND ≥ 80% of
them match the stated pattern.**

### Why "evidence validity" and not "cause validity"

The LLM CANNOT know the true root cause of a ticket. Grading on true
cause would punish the LLM for an honest limitation. What we CAN demand
is that any evidence it cites is real and on-topic — and that rule maps
directly to the guardrail rules the prompt imposes.

---

## 5. When evaluation fails

Every failure turns into one of three follow-up actions:

| Failure source          | Fix                                                     |
|-------------------------|---------------------------------------------------------|
| Wrong SQL pattern       | Add another few-shot example to `FEW_SHOT_EXAMPLES` in `app/nl_query.py`. |
| Summary missed a number | Tighten the "Rules you MUST follow" in `SUMMARY_SYSTEM_PROMPT`. |
| Explainer hallucinated  | Reduce the ticket sample size or move more facts from the sample into the top-level context pack. |
| Hypothesis cited missing id | Increase K in `TOP_K_RETRIEVAL` and re-run; check the retriever isn't returning noise. |

The important rule: we do NOT regenerate the test set based on a failure.
The test set is the ground truth; the prompts get better against the
ground truth, not the other way round.

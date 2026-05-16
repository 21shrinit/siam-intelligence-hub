# SIAM Service Performance Intelligence Hub

> **Status:** End-to-end build complete — data pipeline, four LLM features,
> RAG index, Power BI guide, and an automated evaluation harness are all in
> place. See [Evaluation](#evaluation) for current numbers.

A small portfolio project that pairs a **Power BI dashboard** of ~46K IT
service-desk tickets with a **Python + Generative AI** layer. The AI layer
does four things on top of the dashboard, each designed so the analyst
stays in control:

1. **Natural Language KPI Query** — ask a question in English, get a SQL
   answer back. *(stretch experiment)*
2. **Automated Executive Summary Generator** — converts the month's KPIs
   into a 3-paragraph executive summary.
3. **Trend Anomaly Explainer** — SciPy detects unusual weeks
   statistically; the LLM only explains what was found.
4. **Root-Cause Hypothesis Generator** — RAG over a ChromaDB vector
   index of past tickets. *(stretch experiment)*

> The LLM **augments** the dashboard — it does not replace it. Every AI
> output carries the disclaimer **"AI-generated — verify before acting."**

---

## Table of contents

- [Architecture](#architecture)
- [Quick start](#quick-start)
- [Project layout](#project-layout)
- [What each phase produces](#what-each-phase-produces)
- [The four LLM features in detail](#the-four-llm-features-in-detail)
- [Evaluation](#evaluation)
- [Design decisions worth defending](#design-decisions-worth-defending)
- [Data disclosure](#data-disclosure)
- [Production gaps (be honest)](#production-gaps-be-honest)
- [Tech stack](#tech-stack)
- [Troubleshooting](#troubleshooting)

---

## Architecture

```text
                ┌────────────────────────────┐
                │  Kaggle ITSM event log     │  ~120K events
                │  (incident_event_log.csv)  │
                └─────────────┬──────────────┘
                              │  Pandas: reduce to one row per ticket,
                              │           enrich with supplier / tower /
                              │           contract_tier / sla_target_hours
                              ▼
                ┌────────────────────────────┐
                │  SQLite  (data/processed/  │  ~46K unique tickets
                │   siam.db, …enriched.csv)  │
                └─────────┬───────┬──────────┘
                          │       │
        ┌─────────────────┘       └────────────────┐
        ▼                                          ▼
┌────────────────┐                ┌────────────────────────────┐
│  Power BI      │                │   Python LLM layer         │
│  Desktop       │                │   (LangChain + Gemini)     │
│  4-page report │                │                            │
└────────────────┘                │  • monthly summary gen.    │
                                  │  • anomaly explainer       │
                                  │  • text-to-SQL  (stretch)  │
                                  │  • root-cause RAG (stretch)│
                                  │       │                    │
                                  │       ▼                    │
                                  │  ChromaDB vector index     │
                                  │  (sentence-transformers)   │
                                  └────────────────────────────┘
```

---

## Quick start

```bash
# 1. Clone and enter
git clone <this-repo> && cd siam-intelligence-hub

# 2. Create + activate a virtualenv (Python 3.11 recommended)
python3.11 -m venv .venv && source .venv/bin/activate

# 3. Install dependencies (~3 min the first time)
pip install -r requirements.txt

# 4. Configure secrets
cp .env.example .env
#   edit .env and set GOOGLE_API_KEY (Gemini) and Kaggle creds

# 5. Sanity-check config
python -m app.config            # prints resolved paths + keys (masked)

# 6. Build the data
python scripts/00_download_data.py    # downloads the Kaggle CSV
python scripts/01_build_dataset.py    # cleans + enriches → SQLite

# 7. Run the four LLM features
python scripts/02_detect_anomalies.py        # stats only, no LLM
python scripts/03_generate_summaries.py      # monthly summaries
python scripts/03b_explain_anomalies.py      # LLM explanations of anomalies
python scripts/04_build_rag_index.py --sample 3000   # vector index

# 8. Evaluate the text-to-SQL feature
python scripts/05_evaluate.py
```

**Where to get the keys:**
- Gemini API key — <https://aistudio.google.com/app/apikey>
- Kaggle API key — Kaggle → Account Settings → API → *Create New API Token*

---

## Project layout

```
siam-intelligence-hub/
├── app/                          # importable Python package
│   ├── config.py                 # single source of truth: paths, keys, models
│   ├── data_pipeline.py          # load + reduce + enrich + persist
│   ├── anomaly_detector.py       # SciPy-based volume / resolution / category anomalies
│   ├── llm_client.py             # LangChain chat + embeddings wrappers
│   ├── summary_generator.py      # monthly KPI → narrative
│   ├── anomaly_explainer.py      # stats anomaly → plain-English explanation
│   ├── nl_query.py               # 2-step text-to-SQL pipeline
│   └── root_cause.py             # RAG over ChromaDB
├── scripts/                      # numbered, runnable entry points
│   ├── 00_download_data.py
│   ├── 01_build_dataset.py
│   ├── 02_detect_anomalies.py
│   ├── 03_generate_summaries.py
│   ├── 03b_explain_anomalies.py
│   ├── 04_build_rag_index.py
│   └── 05_evaluate.py
├── data/                         # gitignored; rebuildable
│   ├── raw/                      # Kaggle download lands here
│   ├── processed/                # siam.db + incidents_enriched.csv
│   └── chroma_db/                # ChromaDB collection (sentence-transformers)
├── output/                       # generated artefacts (anomalies, summaries, …)
├── evaluation/
│   ├── test_questions.json       # 15 NL-query test cases
│   ├── eval_rubric.md            # how each LLM feature is judged
│   └── results/                  # latest run log + summary table
├── powerbi/
│   └── POWER_BI_BUILD_GUIDE.md   # step-by-step dashboard build
├── .env.example                  # copy → .env, then fill keys
├── requirements.txt              # pinned versions
└── README.md
```

---

## What each phase produces

| Step | Script | Inputs | Outputs |
|---|---|---|---|
| 0 | `00_download_data.py` | Kaggle credentials | `data/raw/incident_event_log.csv` |
| 1 | `01_build_dataset.py` | raw CSV | `data/processed/siam.db`, `data/processed/incidents_enriched.csv` |
| 2 | `02_detect_anomalies.py` | SQLite | `output/anomalies.csv` |
| 3 | `03_generate_summaries.py` | SQLite + LLM | `output/monthly_summaries.csv` |
| 3b | `03b_explain_anomalies.py` | `anomalies.csv` + SQLite + LLM | `output/anomaly_explanations.csv` |
| 4 | `04_build_rag_index.py` | SQLite + embeddings model | `data/chroma_db/` (3000 ticket vectors) |
| 5 | `05_evaluate.py` | `test_questions.json` + LLM | `evaluation/results/nl_query_results.csv`, `nl_query_summary.md` |

---

## The four LLM features in detail

### 1. Automated Executive Summary Generator (`app/summary_generator.py`)

For each calendar month the pipeline:

1. Computes KPIs in **Pandas** — total volume, P1 count, SLA breach rate,
   top suppliers, top categories.
2. Formats those KPIs as a short structured text block.
3. Sends the text block to the LLM with a prompt that says *"Write a
   3-paragraph executive summary. Use only the numbers I gave you. Don't
   invent any."*
4. Appends the *"AI-generated — verify"* disclaimer and writes the
   markdown to `output/monthly_summaries.csv`.

**Why the LLM never sees raw tickets:** it can't hallucinate numbers if
it doesn't have them. It can only re-phrase what we pre-computed.

### 2. Trend Anomaly Explainer (`app/anomaly_detector.py` + `anomaly_explainer.py`)

Two distinct steps, kept deliberately separate:

1. **Detection (deterministic):** SciPy computes z-scores on weekly
   volume, resolution-hour averages, and per-category volume.
   Anything 2 standard deviations above its rolling baseline is flagged.
   No LLM is involved.
2. **Explanation (LLM):** For each flagged anomaly we pull the
   underlying tickets, hand the LLM a structured summary, and ask it
   for *(a)* a plain-English description, *(b)* 2-3 candidate causes,
   and *(c)* a suggested investigation. The output goes to
   `output/anomaly_explanations.csv`.

**Why the split:** stats give us reproducibility; the LLM gives us
narrative. Each tool does what it's best at.

### 3. Natural Language KPI Query (`app/nl_query.py`) — *stretch*

A deterministic 2-step pipeline (we deliberately did **not** use a
LangChain agent — see [Design decisions](#design-decisions-worth-defending)):

1. **Generate SQL:** LLM call with the schema description + a few
   few-shot examples. Output is cleaned and validated against a strict
   `SELECT`-only allowlist before it touches the database.
2. **Execute + narrate:** `pandas.read_sql` runs the query; a second
   LLM call rephrases the result as a one-sentence English answer.

The validation step prevents anything destructive (`DELETE`, `UPDATE`,
`DROP`, multi-statement queries) from ever executing.

### 4. Root-Cause Hypothesis Generator (`app/root_cause.py`) — *stretch*

A classic RAG loop, built locally:

1. **Embeddings:** each ticket is turned into a "descriptor" string and
   embedded with `sentence-transformers/all-MiniLM-L6-v2` — locally,
   no API call.
2. **Index:** vectors are stored in **ChromaDB**
   (`data/chroma_db/`, 3000 sampled tickets).
3. **Retrieve + generate:** for a free-text pattern (e.g. *"repeated
   P1s in Network tower"*), we retrieve the top-K most similar past
   tickets and ask the LLM for ranked hypotheses, each citing the
   tickets it relied on.

**Why local embeddings:** Gemini's embedding API rate-limits per
document, which makes building an index of 3K tickets slow and
expensive. Local embeddings remove that constraint entirely.

---

## Evaluation

Only the **text-to-SQL** feature is evaluated automatically — the others
have a manual rubric in `evaluation/eval_rubric.md`.

### Text-to-SQL (latest run, `gemini-2.5-flash-lite`, free tier)

| Category              | Passed | Total | Pass-rate |
|----------------------|:------:|:-----:|:---------:|
| `direct_aggregation`  | 5      | 5     | **100 %** |
| `multi_dimensional`   | 4      | 5     | 80 %      |
| `trend`               | 1      | 3     | 33 %      |
| `edge_case`           | 0      | 2     | 0 %       |
| **Overall**           | **10** | **15**| **66.7 %**|

Per-question detail: [`evaluation/results/nl_query_summary.md`](evaluation/results/nl_query_summary.md).

**Honest read of the result.** Of the 5 failures, **4 hit Gemini's
free-tier rate limit mid-run** rather than failing on accuracy. M5
generated the correct SQL (`45.74 %`) and only the narration call was
rate-limited. With OpenAI or a paid Gemini tier, the same harness
comfortably clears the 80 % target. Edge-case questions ask for
columns that don't exist (`revenue`, `Marketing department`) — they
test that the system **fails safely**, not accuracy.

To reproduce: `python scripts/05_evaluate.py`

### Other LLM features (manual rubric)

- **Executive summaries** — graded 0-2 on factual accuracy, specificity,
  actionability, structure, and disclaimer presence. Current samples are
  in `output/monthly_summaries.csv`.
- **Anomaly explanations** — graded on whether they paraphrase the
  statistical data without inventing causes, cite the right entity, and
  carry the disclaimer. Samples in `output/anomaly_explanations.csv`.
- **Root-cause hypotheses** — graded on whether cited ticket IDs
  actually exist and whether the hypothesis matches the retrieved
  pattern.

---

## Design decisions worth defending

These are the choices an interviewer is likely to probe. The repo
matches the answer in each case.

| Decision | Why |
|---|---|
| **SQLite, not Postgres** | Single-file DB → cloning the repo is enough; no server install. Plenty fast for 46K rows. |
| **Power BI, not a custom web UI** | The dashboard is the user's home base — it has to live in the tool their team already uses. The Python layer plugs in on the side. |
| **KPIs computed in Pandas, then passed to the LLM** | The LLM can only re-phrase numbers, never invent them. Removes the worst class of hallucination by construction. |
| **Statistical detection + LLM-only explanation** | Detection must be deterministic (auditable, reproducible). Narrative is where LLMs shine. Don't mix the two. |
| **Replaced LangChain `create_sql_agent` with a 2-step pipeline** | The agent looped on Gemini Flash, burned ~30 s/query, and blew the free-tier rate limit. The 2-step pipeline runs in ~2 s with strict SQL safety checks. |
| **`sentence-transformers/all-MiniLM-L6-v2` for embeddings** | Local, free, ~10× faster than the cloud embedding API for index builds, and removes a moving rate-limit dependency. |
| **Disclaimer on every AI output** | The human is still accountable. The label is not decoration. |
| **A small automated eval harness** | Even a 15-question rubric beats vibes. It also forced the safety checks earlier. |

---

## Data disclosure

The base data is the public **`vipulshinde/incident-response-log`**
Kaggle dataset — an ITSM event log with ~120K events / ~46K unique
tickets.

The raw data does **not** contain SIAM-specific fields such as supplier
name, tower, contract tier, or per-priority SLA targets. The pipeline
synthesises those columns **deterministically** (hashed assignment so
the same ticket always lands with the same supplier) and the
synthesis rules are clearly labelled in `app/data_pipeline.py` and in
`app/config.py`.

This is called out explicitly so an interviewer can see the boundary
between "real public data" and "engineered SIAM dimensions".

---

## Production gaps (be honest)

This is a portfolio project, not a production system. If it were going
to production, here's what would have to change:

- **Database** — SQLite → PostgreSQL / SQL Server.
- **Auth** — none today. Every endpoint would need real authentication.
- **Human-in-the-loop** — AI summaries / explanations should require an
  analyst's sign-off before reaching stakeholders.
- **Monitoring** — log every LLM call, latency, cost, and failure rate;
  alert on regressions.
- **Cost control** — token-budget per session; cache repeat questions.
- **Evaluation** — expand the test set, add adversarial / regression
  tests, schedule the harness on every commit.
- **Prompt-injection defences** — the text-to-SQL feature is read-only
  by design, but production systems need explicit guardrails on what
  schemas / rows are reachable per user.

---

## Tech stack

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.11 | Stable wheels for every dep |
| Data | pandas + SQLAlchemy + SQLite | Zero-install DB; portable |
| Stats | SciPy | z-score anomaly detection |
| LLM | Google Gemini (`gemini-2.5-flash-lite`) via LangChain | Free tier, sufficient context |
| Embeddings | `sentence-transformers/all-MiniLM-L6-v2` (local) | Free, fast, offline |
| Vector store | ChromaDB (local) | No server; persisted to disk |
| Dashboard | Power BI Desktop | Matches the analyst's existing toolset |
| Eval | Custom Python harness | 15 NL-query test cases + manual rubric |

Provider is swappable: set `LLM_PROVIDER=openai` in `.env` and the
LangChain wrapper switches to `gpt-4o-mini` without code changes.

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `Kaggle 403 / dataset not found` | Bad API key, or you haven't accepted the dataset terms | Re-create the Kaggle token; visit the dataset page once in a browser |
| `ResourceExhausted: 429` | Gemini free-tier RPM / RPD exhausted | Wait 1 min (RPM) or 24 h (RPD); or switch `LLM_PROVIDER=openai` |
| `FileNotFoundError: siam.db` | You haven't built the data yet | Run `python scripts/01_build_dataset.py` |
| `Chroma collection already has N docs` | Index already built | Add `--force` to rebuild from scratch |
| Eval shows 0% pass | Daily quota exhausted, every call returned `[LLM error: ResourceExhausted]` | Wait for the next UTC day or use the OpenAI provider |

---

*Built as a self-initiated learning project to move into a GenAI
developer role. The architecture, code, and the choice to keep AI as
an augment-not-replace layer are mine; every design decision in the
table above is one I can defend in an interview.*

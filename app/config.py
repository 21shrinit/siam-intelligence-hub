"""
app/config.py
=============
Central configuration module for the SIAM Service Performance Intelligence Hub.

WHERE THIS SITS IN THE ARCHITECTURE
-----------------------------------
Every other module in `app/` and every script in `scripts/` imports from here.
Nothing else in the project should hard-code a path, a model name, a threshold,
or an API key. If a value might ever need tuning, it lives here with a comment
explaining what it does, why this default, and what changing it would do.

INTERVIEW NOTE
--------------
"I keep all configuration in one file so I can answer two interview questions
in one breath: 'where is X configured?' and 'why this value?'. In production
I would split this into a YAML file plus environment overrides, but for a
portfolio project a single Python module is easier to reason about and ships
type hints for free."
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# 1. Load .env into os.environ
# ---------------------------------------------------------------------------
# load_dotenv() reads the .env file at the project root and pushes its
# key=value pairs into os.environ. We do this once, here, at import time,
# so every other module gets a populated environment for free just by
# importing config.
#
# INTERVIEW NOTE: We read .env once at startup rather than re-reading it on
# every API call. This avoids disk I/O in the hot path and mirrors how
# 12-factor apps handle config in production.
# ---------------------------------------------------------------------------
PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=PROJECT_ROOT / ".env")


# ---------------------------------------------------------------------------
# 2. Path constants
# ---------------------------------------------------------------------------
# All file system paths are derived from PROJECT_ROOT using pathlib.Path.
# This makes the project portable: clone the repo to any machine and every
# path resolves correctly with no edits needed.
#
# INTERVIEW NOTE: pathlib.Path is preferred over string concatenation because
# (a) it handles OS-specific separators (Windows vs Mac) automatically and
# (b) it makes intent clear — Path objects have methods like .exists() and
# .mkdir() that read like English.
# ---------------------------------------------------------------------------
DATA_DIR: Path = PROJECT_ROOT / "data"
RAW_DATA_DIR: Path = DATA_DIR / "raw"
PROCESSED_DATA_DIR: Path = DATA_DIR / "processed"
CHROMA_DB_DIR: Path = DATA_DIR / "chroma_db"
OUTPUT_DIR: Path = PROJECT_ROOT / "output"
EVAL_DIR: Path = PROJECT_ROOT / "evaluation"
EVAL_RESULTS_DIR: Path = EVAL_DIR / "results"

# The Kaggle dataset slug and the expected filename inside the downloaded zip.
# If Kaggle ever renames the dataset we change ONE line here, not 14 places.
#
# NOTE on the dataset choice:
# The original brief named `vipulshahi/itsmprocess-enhancement`, but at build
# time that slug returned 403/Not-Found from the Kaggle API. We swapped to
# `vipulshinde/incident-response-log`, which is the canonical UCI / Kaggle
# "Incident Management Process Enhancement" event log (CC0 licensed). It
# contains ~120k state-transition events spanning ~20.7k unique incidents.
# The data pipeline reduces this to one row per incident (latest Closed
# state), which gives us the per-incident table the brief assumes.
KAGGLE_DATASET_SLUG: str = "vipulshinde/incident-response-log"
KAGGLE_RAW_FILENAME: str = "incident_event_log.csv"

# The single source-of-truth path for the cleaned, enriched dataset.
RAW_CSV_PATH: Path = RAW_DATA_DIR / KAGGLE_RAW_FILENAME
PROCESSED_CSV_PATH: Path = PROCESSED_DATA_DIR / "incidents_enriched.csv"
SQLITE_DB_PATH: Path = PROCESSED_DATA_DIR / "siam.db"

# The table name we'll create inside the SQLite DB. Kept as a constant so the
# text-to-SQL agent prompt and the data pipeline cannot drift apart.
SQLITE_TABLE_NAME: str = "incidents"

# Generated CSVs that the Power BI dashboard ingests.
ANOMALIES_CSV_PATH: Path = OUTPUT_DIR / "anomalies.csv"
ANOMALY_EXPLANATIONS_CSV_PATH: Path = OUTPUT_DIR / "anomaly_explanations.csv"
MONTHLY_SUMMARIES_CSV_PATH: Path = OUTPUT_DIR / "monthly_summaries.csv"


# ---------------------------------------------------------------------------
# 3. LLM provider selection + model names
# ---------------------------------------------------------------------------
# We support two providers behind one switch so we can demonstrate the
# LangChain abstraction in interviews. Default is Gemini because Google's
# free tier is generous enough for this project. OpenAI is documented as a
# one-line swap.
#
# INTERVIEW NOTE: "LangChain abstracts the provider so switching is a
# one-line change in config.py. In practice you also have to handle subtle
# differences — token limits, function-calling schemas, rate-limit headers —
# but for a project this size the abstraction holds."
# ---------------------------------------------------------------------------
LLM_PROVIDER: Literal["gemini", "openai"] = (
    os.getenv("LLM_PROVIDER", "gemini").strip().lower()  # type: ignore[assignment]
)

# The actual API keys, read from .env. We do NOT validate them here —
# validation happens lazily when a module first tries to instantiate an LLM
# client. This means scripts like 01_build_dataset.py (which does not need
# an LLM) can run even if the user hasn't filled in their Gemini key yet.
GOOGLE_API_KEY: str | None = os.getenv("GOOGLE_API_KEY")
OPENAI_API_KEY: str | None = os.getenv("OPENAI_API_KEY")

# Gemini model. `gemini-2.0-flash-lite` is the right pick for this project:
# - Free-tier quota is 30 RPM and 1500 requests/day — the SQL agent chains
#   2-3 LLM calls per user question, and demos/evaluations burn through
#   budget quickly. 2.0-flash has only 200 RPD; 2.5-flash only 5 RPM. Lite
#   is the only variant with headroom for realistic portfolio use.
# - Fast (low latency for the Streamlit UI, ~1-2s per call).
# - Accuracy is comfortably sufficient for text-to-SQL over our single
#   well-described table and for the narrative tasks.
# Alternative: `gemini-2.5-pro` or paid-tier `gemini-2.0-flash` for higher
# quality. `gemini-1.5-*` was retired by Google — do not use.
GEMINI_MODEL_NAME: str = "gemini-2.5-flash-lite"

# OpenAI model used when LLM_PROVIDER=openai. `gpt-4o-mini` chosen because
# it has very strong text-to-SQL performance per dollar. Larger models like
# `gpt-4o` would improve quality marginally at ~10x cost.
OPENAI_MODEL_NAME: str = "gpt-4o-mini"

# Temperature controls how "creative" the LLM is. 0.0 = deterministic
# (always picks the highest-probability next token). For this project we
# want REPRODUCIBLE outputs — same input → same answer — so an interviewer
# can re-run a demo and see the same result. Higher temperatures (0.7-1.0)
# would be appropriate for brainstorming or creative writing.
LLM_TEMPERATURE: float = 0.0

# Verbose flag. When true, LangChain prints every prompt and every LLM
# response. Useful for debugging "why did the agent generate that SQL?".
# Defaults to false so production runs aren't noisy.
VERBOSE_LLM: bool = os.getenv("VERBOSE_LLM", "false").strip().lower() == "true"


# ---------------------------------------------------------------------------
# 4. RAG / vector store constants (used by app/root_cause.py)
# ---------------------------------------------------------------------------
# These control how ticket text is chunked, embedded, and retrieved.
# ---------------------------------------------------------------------------

# CHUNK_SIZE: number of CHARACTERS per chunk before embedding.
# Why 800: ITSM ticket descriptions are short (typically 200–600 chars) and
# resolution notes are longer (sometimes 2000+). 800 keeps short tickets in
# a single chunk (better semantic coherence) while splitting long notes into
# 2–3 chunks. Going smaller (e.g. 300) fragments tickets and weakens
# retrieval. Going larger (e.g. 2000) buries the relevant sentence inside a
# wall of unrelated text and dilutes the embedding.
CHUNK_SIZE: int = 800

# CHUNK_OVERLAP: characters that adjacent chunks share. Prevents a key
# sentence from being cut in half at a chunk boundary. 100 chars (~15 words)
# is enough to preserve sentence context without much storage waste.
CHUNK_OVERLAP: int = 100

# TOP_K_RETRIEVAL: how many nearest-neighbour chunks we pull from Chroma to
# stuff into the LLM prompt for hypothesis generation.
# Why 5: enough variety to surface multiple root-cause angles, few enough
# that the prompt stays under ~3K tokens. Going higher (10–20) gives the
# LLM more context but also more noise; lower (1–2) over-relies on a single
# similar ticket and can mislead.
TOP_K_RETRIEVAL: int = 5

# The collection name inside ChromaDB. One project = one collection.
CHROMA_COLLECTION_NAME: str = "siam_tickets"

# Embedding model — LOCAL sentence-transformer. Not an API call.
# Why local instead of Google/OpenAI embeddings:
#   - Free tier API embeddings are capped at 100 requests/min per model,
#     which turns into 30+ minutes for a 3 000-ticket index.
#   - A local model runs in ~10 seconds for the whole batch on a laptop CPU.
#   - No network dependency → the RAG index rebuilds offline.
# `all-MiniLM-L6-v2` is 384-dim, ~90 MB on disk, and is the canonical
# free baseline. Swap to `BAAI/bge-small-en-v1.5` if higher retrieval
# accuracy is ever needed.
EMBEDDING_MODEL_NAME: str = "sentence-transformers/all-MiniLM-L6-v2"


# ---------------------------------------------------------------------------
# 5. Anomaly detection thresholds (used by app/anomaly_detector.py)
# ---------------------------------------------------------------------------
# Pure statistical detection — no LLM. The LLM only INTERPRETS anomalies
# that this module flags.
# ---------------------------------------------------------------------------

# ANOMALY_Z_THRESHOLD: number of standard deviations from the rolling mean
# that counts as an anomaly. 2.0 corresponds to roughly the top/bottom 2.5%
# of a normal distribution — i.e. statistically unusual but not extreme.
# Lowering to 1.5 floods the dashboard with noise; raising to 3.0 misses
# meaningful operational shifts.
ANOMALY_Z_THRESHOLD: float = 2.0

# ANOMALY_WINDOW_DAYS: size of the rolling baseline window for volume
# anomalies. 7 days = one full week, which absorbs weekday/weekend cycles
# without smoothing over genuine multi-week trends.
ANOMALY_WINDOW_DAYS: int = 7

# RESOLUTION_DEGRADATION_PCT: week-over-week % increase in average
# resolution time that counts as a degradation anomaly. 0.30 = 30%.
# Picked as a SIAM-realistic threshold: anything smaller is operational
# noise; anything 30%+ would prompt a real conversation with the supplier.
RESOLUTION_DEGRADATION_PCT: float = 0.30

# CATEGORY_SURGE_MULTIPLIER: how many times the previous-4-weeks average
# a category's count must exceed to be flagged. 2.0 = "doubled".
CATEGORY_SURGE_MULTIPLIER: float = 2.0


# ---------------------------------------------------------------------------
# 6. SIAM enrichment dimensions (used by app/data_pipeline.py)
# ---------------------------------------------------------------------------
# These are the simulated SIAM dimensions we add to the public Kaggle
# dataset. Clearly labelled as enriched/simulated in the README.
#
# INTERVIEW NOTE: "We use real ticket data structure and add supplier
# dimensions that would exist in a real SIAM contract — this is clearly
# labeled enrichment, not fabricated data. Same pattern an analyst would
# use to augment a client extract with a lookup table."
# ---------------------------------------------------------------------------

# The supplier panel for our simulated SIAM operating model. Five suppliers
# is enough for interesting comparisons without overwhelming visuals.
SUPPLIERS: list[str] = ["Atos", "Capgemini", "TCS", "HCL", "DXC"]

# Service towers — the four classic SIAM towers in most enterprise contracts.
TOWERS: list[str] = ["Network", "Applications", "End User", "Infrastructure"]

# Contract tiers — used to demonstrate that tier influences SLA targets and
# performance expectations.
CONTRACT_TIERS: list[str] = ["Gold", "Silver", "Bronze"]

# SLA targets in HOURS, keyed by priority code AS IT APPEARS in the source
# data ("1 - Critical", "2 - High", "3 - Moderate", "4 - Low"). These mirror
# typical enterprise SIAM SLAs:
#   P1 (Critical) — 4h resolution
#   P2 (High)     — 8h
#   P3 (Moderate) — 24h
#   P4 (Low)      — 48h
# Any unknown / missing priority falls back to SLA_DEFAULT_HOURS.
SLA_TARGETS_HOURS: dict[str, int] = {
    "1 - Critical": 4,
    "2 - High": 8,
    "3 - Moderate": 24,
    "4 - Low": 48,
}
SLA_DEFAULT_HOURS: int = 48  # fallback when priority is missing or unknown

# Probability weights for assigning suppliers per category. We bias the
# distribution slightly so different suppliers "own" different towers —
# making the supplier scorecard in Power BI tell a richer story.
# All weights sum to 1.0 within each tower.
SUPPLIER_TOWER_WEIGHTS: dict[str, dict[str, float]] = {
    "Network":        {"Atos": 0.15, "Capgemini": 0.15, "TCS": 0.20, "HCL": 0.20, "DXC": 0.30},
    "Applications":   {"Atos": 0.20, "Capgemini": 0.30, "TCS": 0.25, "HCL": 0.15, "DXC": 0.10},
    "End User":       {"Atos": 0.30, "Capgemini": 0.15, "TCS": 0.20, "HCL": 0.25, "DXC": 0.10},
    "Infrastructure": {"Atos": 0.10, "Capgemini": 0.20, "TCS": 0.20, "HCL": 0.20, "DXC": 0.30},
}

# Each supplier's historical mix of contract tiers. Again, biased so the
# dashboard reveals interesting patterns.
SUPPLIER_TIER_WEIGHTS: dict[str, dict[str, float]] = {
    "Atos":      {"Gold": 0.40, "Silver": 0.40, "Bronze": 0.20},
    "Capgemini": {"Gold": 0.50, "Silver": 0.35, "Bronze": 0.15},
    "TCS":       {"Gold": 0.30, "Silver": 0.50, "Bronze": 0.20},
    "HCL":       {"Gold": 0.25, "Silver": 0.45, "Bronze": 0.30},
    "DXC":       {"Gold": 0.35, "Silver": 0.40, "Bronze": 0.25},
}

# RANDOM_SEED: passed to numpy/pandas for every randomised operation in
# the enrichment step. Hard-coding this means re-running the pipeline on
# any machine produces byte-for-byte identical output — critical for
# reproducible interviews and trustworthy evaluations.
RANDOM_SEED: int = 42


# ---------------------------------------------------------------------------
# 7. Disclaimers — hard-coded so the LLM cannot forget them
# ---------------------------------------------------------------------------
# Every AI-generated artefact must be tagged with one of these strings,
# both in the prompt (so the LLM is told to include it) AND in the
# post-processing wrapper (so we still tag it even if the LLM omits it).
#
# INTERVIEW NOTE: "Defence in depth — we instruct the model to add the
# disclaimer AND we wrap the output to add it ourselves. Belt and braces.
# This kind of guardrail is non-negotiable when LLM output reaches business
# stakeholders."
# ---------------------------------------------------------------------------
AI_DISCLAIMER_SHORT: str = "AI-generated — verify before acting."
AI_DISCLAIMER_LONG: str = (
    "AI-generated content — this output was produced by a language model "
    "and may contain errors. Verify with the underlying data and service "
    "owners before acting."
)


# ---------------------------------------------------------------------------
# 8. Helper: ensure all needed directories exist
# ---------------------------------------------------------------------------
# Called by every script at startup so first-time runs don't fail with
# "FileNotFoundError: data/processed/...". Idempotent — safe to call N times.
# ---------------------------------------------------------------------------
def ensure_directories() -> None:
    """Create all project directories if they don't already exist."""
    for path in (
        RAW_DATA_DIR,
        PROCESSED_DATA_DIR,
        CHROMA_DB_DIR,
        OUTPUT_DIR,
        EVAL_RESULTS_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# 9. Helper: human-readable summary of current config (for sanity checks)
# ---------------------------------------------------------------------------
# Scripts call this at startup so the user can SEE which provider, which
# paths, which keys are loaded — without us ever printing the secret value.
# ---------------------------------------------------------------------------
def describe_config() -> str:
    """Return a multi-line, human-readable summary of the active config."""
    has_google = "yes" if GOOGLE_API_KEY else "NO"
    has_openai = "yes" if OPENAI_API_KEY else "NO"
    return (
        f"SIAM Intelligence Hub — active configuration\n"
        f"  project root      : {PROJECT_ROOT}\n"
        f"  LLM provider      : {LLM_PROVIDER}\n"
        f"  Gemini model      : {GEMINI_MODEL_NAME}\n"
        f"  OpenAI model      : {OPENAI_MODEL_NAME}\n"
        f"  Google API key    : {has_google}\n"
        f"  OpenAI API key    : {has_openai}\n"
        f"  SQLite DB         : {SQLITE_DB_PATH}\n"
        f"  Chroma directory  : {CHROMA_DB_DIR}\n"
        f"  Anomaly z-threshold: {ANOMALY_Z_THRESHOLD}\n"
        f"  Random seed       : {RANDOM_SEED}\n"
    )


# ---------------------------------------------------------------------------
# 10. Run-as-script: print the config so the user can verify .env was read
# ---------------------------------------------------------------------------
# Lets the user run `python -m app.config` as a sanity check before any
# heavier work begins.
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    ensure_directories()
    print(describe_config())

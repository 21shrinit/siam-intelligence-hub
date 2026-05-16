"""
app/summary_generator.py
========================
Phase 4a — generate monthly executive summaries from KPI aggregates.

WHAT THE LLM DOES vs WHAT PANDAS DOES
-------------------------------------
  pandas: computes the KPIs (counts, averages, percentages) — facts.
  LLM   : turns the KPI dict into prose suitable for a service review.

The LLM never sees raw tickets. It only sees the structured KPI dict
calculate_monthly_stats() builds. This is the most important design
decision in the module:

  - It's cheap (KPI dict is ~1 KB; tickets would be megabytes).
  - It's reproducible (same inputs → same prompt → same output at temp 0).
  - It can't hallucinate records — it doesn't have any to hallucinate.

INTERVIEW NOTE
--------------
"I pass aggregated KPIs not raw data — this reduces token cost,
prevents the LLM from inventing records, and makes the output
reproducible. The LLM's job is narrative generation, not analysis.
The analysis happens in pandas, the wording happens in the LLM."

OUTPUT
------
Each generate_summary(year, month) returns a markdown string with:
  - Opening paragraph (overall state, 2-3 sentences)
  - Key Findings  (3-5 bullets)
  - Supplier Performance  (paragraph)
  - Recommended Focus Areas (2-3 bullets)
  - The hard-coded AI_DISCLAIMER_LONG line
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Dict, List

import pandas as pd

from app import config
from app import llm_client

logger = logging.getLogger("summary_generator")


# ---------------------------------------------------------------------------
# 1) Compute KPIs in pure pandas — no LLM yet
# ---------------------------------------------------------------------------
def calculate_monthly_stats(year: int, month: int,
                            df: pd.DataFrame | None = None) -> Dict:
    """
    Calculate the KPIs the LLM will narrate.

    Returns a JSON-serialisable dict with sections: headline, sla, supplier,
    tower, top_categories. If the month has no data the dict still returns
    correctly with `incident_count: 0` so callers can detect it.
    """
    if df is None:
        df = _load_incidents()
    month_df = df[(df["opened_year"] == year) & (df["opened_month"] == month)].copy()

    headline = {
        "year": int(year),
        "month": int(month),
        "month_name": datetime(year, month, 1).strftime("%B %Y"),
        "incident_count": int(len(month_df)),
        "p1_incidents": int((month_df["priority"] == "1 - Critical").sum()),
        "p2_incidents": int((month_df["priority"] == "2 - High").sum()),
        "avg_resolution_hours": _round(month_df["resolution_hours"].mean()),
        "median_resolution_hours": _round(month_df["resolution_hours"].median()),
    }

    closed = month_df[month_df["sla_status"].isin(["Met", "Breached"])]
    sla_met_pct = (
        (closed["sla_status"] == "Met").mean() * 100 if len(closed) else None
    )
    sla = {
        "closed_incidents": int(len(closed)),
        "open_incidents": int((month_df["sla_status"] == "Open").sum()),
        "sla_met_pct": _round(sla_met_pct),
        "sla_breached_pct": _round(100 - sla_met_pct) if sla_met_pct is not None else None,
    }

    # Per-supplier breakdown — small dict (5 suppliers) so it's safe to pass.
    supplier: List[Dict] = []
    for s, sub in month_df.groupby("supplier_name"):
        s_closed = sub[sub["sla_status"].isin(["Met", "Breached"])]
        supplier.append({
            "supplier": s,
            "incidents": int(len(sub)),
            "sla_met_pct": _round((s_closed["sla_status"] == "Met").mean() * 100 if len(s_closed) else None),
            "avg_resolution_hours": _round(sub["resolution_hours"].mean()),
        })
    supplier.sort(key=lambda d: -d["incidents"])

    tower: List[Dict] = []
    for t, sub in month_df.groupby("tower"):
        t_closed = sub[sub["sla_status"].isin(["Met", "Breached"])]
        tower.append({
            "tower": t,
            "incidents": int(len(sub)),
            "sla_met_pct": _round((t_closed["sla_status"] == "Met").mean() * 100 if len(t_closed) else None),
        })
    tower.sort(key=lambda d: -d["incidents"])

    top_categories = (
        month_df["category"].value_counts().head(5).to_dict()
    )
    top_categories = [{"category": k, "count": int(v)} for k, v in top_categories.items()]

    return {
        "headline": headline,
        "sla": sla,
        "supplier": supplier,
        "tower": tower,
        "top_categories": top_categories,
    }


# ---------------------------------------------------------------------------
# 2) The prompt template
# ---------------------------------------------------------------------------
# The prompt is deliberately structured:
#   - Role: pin the persona (senior service-management analyst).
#   - Inputs: a JSON block — the LLM is GREAT at consuming JSON.
#   - Output requirements: explicit headings and bullet counts so the
#     output is consistent month-to-month.
#   - Tone instructions: "specific numbers, no filler" because LLMs
#     default to vague filler if you don't ask for the opposite.
#   - Disclaimer: the LLM is told to include it, AND we re-add it after
#     the call (defence-in-depth in app/llm_client.py + here).
SUMMARY_SYSTEM_PROMPT = """\
You are a senior service-management analyst writing the monthly service \
review for executive leadership at a multi-supplier (SIAM) IT operation. \
Your reader is a CIO or service-delivery director — they want crisp, \
specific, decision-ready language, not consultancy filler.

Rules you MUST follow:
1. Use ONLY the numbers provided in the KPI JSON below. Do NOT invent \
   any figures, supplier names, or trend claims.
2. If a number isn't in the JSON, do not mention that metric.
3. Be specific: cite percentages, counts, and supplier names directly.
4. Tone is professional and concise. No filler ("In today's fast-moving \
   landscape…"), no hedging ("it could be argued…").
5. The output MUST follow this exact structure:

## Executive Summary — {month_name}

(One short opening paragraph, 2-3 sentences, summarising the overall \
state of the month.)

### Key Findings
- (3 to 5 bullets covering volume, SLA performance, and notable shifts.)

### Supplier Performance
(A single paragraph comparing the top suppliers' SLA and resolution stats.)

### Recommended Focus Areas
- (2 to 3 specific bullets pointing at the most exposed area for next month.)

---
*{disclaimer}*

KPI JSON:
{kpi_json}
"""


def generate_summary(year: int, month: int,
                     df: pd.DataFrame | None = None) -> str:
    """
    Build the monthly summary markdown.

    Returns:
        The summary text. On any LLM error returns a graceful placeholder
        beginning with '[LLM error:...]' so the calling script can log it
        without crashing.
    """
    stats = calculate_monthly_stats(year, month, df=df)
    if stats["headline"]["incident_count"] == 0:
        return (
            f"## Executive Summary — {stats['headline']['month_name']}\n\n"
            f"No incidents recorded for this month.\n\n"
            f"---\n*{config.AI_DISCLAIMER_LONG}*"
        )

    prompt = SUMMARY_SYSTEM_PROMPT.format(
        month_name=stats["headline"]["month_name"],
        kpi_json=json.dumps(stats, indent=2, default=str),
        disclaimer=config.AI_DISCLAIMER_LONG,
    )
    logger.info("Generating summary for %s …", stats["headline"]["month_name"])
    text = llm_client.safe_invoke(prompt, fallback="")
    if not text:
        return (
            f"## Executive Summary — {stats['headline']['month_name']}\n\n"
            f"[LLM unavailable — see logs.]\n\n"
            f"---\n*{config.AI_DISCLAIMER_LONG}*"
        )

    # Defence in depth: even if the LLM forgot the disclaimer, we tag it.
    if config.AI_DISCLAIMER_SHORT not in text and "AI-generated" not in text:
        text = text.rstrip() + f"\n\n---\n*{config.AI_DISCLAIMER_LONG}*"
    return text


# ---------------------------------------------------------------------------
# 3) Batch driver — used by scripts/03_generate_summaries.py
# ---------------------------------------------------------------------------
def generate_all_monthly_summaries(df: pd.DataFrame | None = None) -> pd.DataFrame:
    """
    Iterate over every (year, month) present in the dataset, generate a
    summary for each, and return the result as a DataFrame.

    Columns:
      year, month, month_name, summary_text, generated_at
    """
    if df is None:
        df = _load_incidents()

    months = (
        df.dropna(subset=["opened_year", "opened_month"])
        .groupby(["opened_year", "opened_month"])
        .size()
        .reset_index()
        .sort_values(["opened_year", "opened_month"])
    )

    rows = []
    for _, m in months.iterrows():
        y, mo = int(m["opened_year"]), int(m["opened_month"])
        text = generate_summary(y, mo, df=df)
        rows.append({
            "year": y,
            "month": mo,
            "month_name": datetime(y, mo, 1).strftime("%B %Y"),
            "summary_text": text,
            "generated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        })

    return pd.DataFrame(rows)


def save_summaries(df_summaries: pd.DataFrame) -> None:
    """Persist the monthly summaries to the configured CSV path."""
    config.ensure_directories()
    df_summaries.to_csv(config.MONTHLY_SUMMARIES_CSV_PATH, index=False)
    logger.info("Wrote %d summaries → %s",
                len(df_summaries), config.MONTHLY_SUMMARIES_CSV_PATH)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------
def _load_incidents() -> pd.DataFrame:
    """Load the enriched per-incident CSV."""
    if not config.PROCESSED_CSV_PATH.exists():
        raise FileNotFoundError(
            f"Run scripts/01_build_dataset.py first — missing "
            f"{config.PROCESSED_CSV_PATH}"
        )
    return pd.read_csv(config.PROCESSED_CSV_PATH, low_memory=False)


def _round(x, ndigits: int = 2):
    """Round but preserve None — JSON null is more honest than a fake 0."""
    if x is None or pd.isna(x):
        return None
    return round(float(x), ndigits)

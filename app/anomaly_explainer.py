"""
app/anomaly_explainer.py
========================
Phase 4b — turn each statistical anomaly into a plain-English interpretation.

WHERE THIS SITS IN THE ARCHITECTURE
-----------------------------------
INPUT  : output/anomalies.csv         (produced by app/anomaly_detector.py)
        + data/processed/incidents_enriched.csv  (for context tickets)
OUTPUT : output/anomaly_explanations.csv
         (consumed by Power BI page 4 and the Streamlit Anomaly Explorer)

WHY A SECOND PASS WITH AN LLM?
------------------------------
Statistics tells you THAT something happened. The LLM helps a human
understand WHAT it might mean by:
  - paraphrasing the numbers in business language
  - listing 2-3 plausible HYPOTHESES (clearly labelled as such)
  - suggesting what to check next

The split keeps detection deterministic and audit-ready, while still
giving the dashboard reader a starting point for investigation.

INTERVIEW NOTE
--------------
"The LLM is grounded by the actual metric value, baseline, affected
entity, and a small sample of related tickets from the same period.
It can paraphrase what it SEES; it cannot speculate on data it doesn't
have. We also force the prompt to label every cause as a HYPOTHESIS
and to include the disclaimer — defence in depth."
"""

from __future__ import annotations

import json
import logging
from typing import Dict, List

import pandas as pd

from app import config
from app import llm_client

logger = logging.getLogger("anomaly_explainer")


# ---------------------------------------------------------------------------
# 1) Build the per-anomaly "context pack" the LLM will see
# ---------------------------------------------------------------------------
def _context_for_anomaly(anomaly: pd.Series, incidents: pd.DataFrame) -> Dict:
    """
    Build a compact JSON-serialisable context pack for one anomaly.

    The pack contains:
      - the anomaly numbers themselves
      - up to 5 sample tickets from the affected period/entity, with
        category/priority/short description so the LLM sees real evidence

    We CAP the sample at 5 tickets and TRUNCATE descriptions to keep the
    prompt small (~1-2K tokens) — Gemini Flash is cheap but rate limits
    matter for batch runs.
    """
    detected_date = pd.to_datetime(anomaly["detected_date"])
    # Look at the 7 days leading up to (and including) the detected date,
    # because most anomalies represent the END of a period (week-end,
    # spike day) — the relevant tickets sit BEFORE that point.
    window_start = detected_date - pd.Timedelta(days=7)
    window_end = detected_date + pd.Timedelta(days=1)

    incidents_dt = incidents.copy()
    incidents_dt["opened_at"] = pd.to_datetime(incidents_dt["opened_at"], errors="coerce")
    in_window = incidents_dt[
        (incidents_dt["opened_at"] >= window_start)
        & (incidents_dt["opened_at"] < window_end)
    ]

    entity = anomaly["affected_entity"]
    if anomaly["anomaly_type"] == "RESOLUTION_DEGRADATION":
        in_window = in_window[in_window["supplier_name"] == entity]
    elif anomaly["anomaly_type"] == "CATEGORY_SURGE":
        in_window = in_window[in_window["category"] == entity]

    # Tiny sample — 5 tickets, only the columns the LLM actually needs.
    sample_cols = ["number", "category", "priority", "supplier_name",
                   "tower", "resolution_hours", "sla_status"]
    sample = (
        in_window[sample_cols].head(5).to_dict(orient="records")
        if not in_window.empty else []
    )

    return {
        "anomaly_id": anomaly["anomaly_id"],
        "anomaly_type": anomaly["anomaly_type"],
        "detected_date": str(anomaly["detected_date"]),
        "metric_name": anomaly["metric_name"],
        "metric_value": float(anomaly["metric_value"]),
        "baseline_value": float(anomaly["baseline_value"]),
        "severity_score": float(anomaly["severity_score"]),
        "affected_entity": entity,
        "tickets_in_window_count": int(len(in_window)),
        "ticket_sample": sample,
    }


# ---------------------------------------------------------------------------
# 2) The prompt template
# ---------------------------------------------------------------------------
EXPLAINER_PROMPT = """\
You are an SRE/operations analyst writing a one-paragraph note about a \
detected anomaly for a service review.

RULES YOU MUST FOLLOW
1. Use ONLY facts from the JSON below. Do not invent ticket IDs, suppliers, \
   or numbers that are not present.
2. The "potential_causes" must be HYPOTHESES — write them as such ("may be \
   driven by…", "consistent with…", never "is caused by").
3. Cite the metric value vs the baseline so the reader understands magnitude.
4. Keep the explanation to 2-3 sentences. Keep each cause to one sentence.
5. Keep the suggested_investigation actionable: name a system, owner, or \
   check, not a vague "investigate further".
6. Output VALID JSON ONLY — no markdown fences, no commentary outside the \
   JSON object.

OUTPUT JSON SCHEMA
{{
  "anomaly_id": "<copy from input>",
  "explanation": "<2-3 sentence plain-English description>",
  "potential_causes": ["<hypothesis 1>", "<hypothesis 2>", "<hypothesis 3>"],
  "suggested_investigation": "<1-2 sentences>",
  "disclaimer": "{disclaimer}"
}}

ANOMALY CONTEXT JSON
{context_json}
"""


# ---------------------------------------------------------------------------
# 3) Single-anomaly explainer
# ---------------------------------------------------------------------------
def explain_anomaly(anomaly_row: pd.Series,
                    incidents: pd.DataFrame) -> Dict:
    """
    Return a dict with explanation/causes/investigation for one anomaly.

    On any LLM error returns a dict with the disclaimer and a
    placeholder explanation, so batch runs can continue.
    """
    context = _context_for_anomaly(anomaly_row, incidents)
    prompt = EXPLAINER_PROMPT.format(
        context_json=json.dumps(context, indent=2, default=str),
        disclaimer=config.AI_DISCLAIMER_LONG,
    )
    raw = llm_client.safe_invoke(prompt, fallback="")

    parsed = _parse_json_object(raw)
    if parsed is None:
        # Fall back to a deterministic explanation when the LLM fails or
        # returns non-JSON. The dashboard still gets a row for this anomaly
        # — it just won't be as polished.
        return _fallback_explanation(anomaly_row, context)

    # Always overwrite the disclaimer with the canonical one — defence in depth.
    parsed["anomaly_id"] = anomaly_row["anomaly_id"]
    parsed["disclaimer"] = config.AI_DISCLAIMER_LONG
    return parsed


# ---------------------------------------------------------------------------
# 4) Batch driver
# ---------------------------------------------------------------------------
def explain_all_anomalies() -> pd.DataFrame:
    """
    Read the anomalies CSV, generate an explanation for each, and return
    the result as a DataFrame ready to write to disk.
    """
    if not config.ANOMALIES_CSV_PATH.exists():
        raise FileNotFoundError(
            f"Run scripts/02_detect_anomalies.py first — missing "
            f"{config.ANOMALIES_CSV_PATH}"
        )
    if not config.PROCESSED_CSV_PATH.exists():
        raise FileNotFoundError(
            f"Run scripts/01_build_dataset.py first — missing "
            f"{config.PROCESSED_CSV_PATH}"
        )

    anomalies = pd.read_csv(config.ANOMALIES_CSV_PATH)
    incidents = pd.read_csv(config.PROCESSED_CSV_PATH, low_memory=False)
    logger.info("Explaining %d anomalies …", len(anomalies))

    rows: List[Dict] = []
    for _, anomaly in anomalies.iterrows():
        result = explain_anomaly(anomaly, incidents)
        # Flatten potential_causes into a single string for CSV ergonomics —
        # Power BI doesn't like list cells.
        result["potential_causes"] = " | ".join(result.get("potential_causes", []) or [])
        rows.append(result)

    return pd.DataFrame(rows)


def save_explanations(df_expl: pd.DataFrame) -> None:
    """Persist the explanations CSV."""
    config.ensure_directories()
    df_expl.to_csv(config.ANOMALY_EXPLANATIONS_CSV_PATH, index=False)
    logger.info("Wrote %d explanations → %s",
                len(df_expl), config.ANOMALY_EXPLANATIONS_CSV_PATH)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------
def _parse_json_object(raw: str) -> Dict | None:
    """
    Parse a JSON object out of an LLM response, tolerant of code fences.

    Returns None if no valid JSON object can be extracted.
    """
    if not raw:
        return None
    cleaned = raw.strip()
    # Strip ```json fences if the model added them despite our instruction.
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].lstrip()
    try:
        # Find the outermost {...} so we ignore any pre/post-amble.
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1:
            return None
        return json.loads(cleaned[start:end + 1])
    except json.JSONDecodeError as exc:
        logger.warning("Could not parse LLM JSON (%s). First 200 chars: %s",
                       exc, raw[:200])
        return None


def _fallback_explanation(anomaly_row: pd.Series, context: Dict) -> Dict:
    """Deterministic, non-LLM explanation used when the LLM call fails."""
    return {
        "anomaly_id": anomaly_row["anomaly_id"],
        "explanation": (
            f"{anomaly_row['anomaly_type']} on {anomaly_row['detected_date']} "
            f"for {anomaly_row['affected_entity']}: {anomaly_row['metric_name']} "
            f"= {anomaly_row['metric_value']} vs baseline {anomaly_row['baseline_value']}."
        ),
        "potential_causes": "LLM unavailable — manual review required.",
        "suggested_investigation": (
            "Open the affected entity's incident list for the detected date "
            "window and review for common patterns."
        ),
        "disclaimer": config.AI_DISCLAIMER_LONG,
    }

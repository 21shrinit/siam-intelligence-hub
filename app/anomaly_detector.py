"""
app/anomaly_detector.py
=======================
Phase 3 — pure-statistical anomaly detection. NO LLM in this module.

WHERE THIS SITS IN THE ARCHITECTURE
-----------------------------------
Reads the enriched 'incidents' table from SQLite and writes the detected
anomalies to output/anomalies.csv. That CSV is consumed by:
  - Power BI page 4 (AI Insights Hub)        — for the anomaly list
  - app/anomaly_explainer.py                  — to feed the LLM with what to
                                                 explain
  - the Streamlit Anomaly Explorer page      — for filtering/inspection

WHY STATISTICS NOT LLM HERE
---------------------------
Detection is a math problem (z-scores, percent change). LLMs are
non-deterministic and expensive. Doing the maths in pandas/scipy means:
  - identical anomalies are detected on every run (audit-friendly)
  - no API cost
  - the LLM's job is the next layer up: INTERPRET what these anomalies
    might mean. Cleanly separating "find" from "explain" is a senior-level
    architecture choice and a strong interview talking point.

THE THREE ANOMALY TYPES
-----------------------
1. VOLUME_SPIKE
   Daily incident count where the count's z-score against a rolling
   ANOMALY_WINDOW_DAYS-day window exceeds ANOMALY_Z_THRESHOLD.
2. RESOLUTION_DEGRADATION
   Per-supplier weekly mean resolution time that worsens by more than
   RESOLUTION_DEGRADATION_PCT versus the previous week.
3. CATEGORY_SURGE
   A category's weekly count that exceeds CATEGORY_SURGE_MULTIPLIER ×
   the trailing 4-week average.

OUTPUT SCHEMA — output/anomalies.csv
------------------------------------
  anomaly_id        : stable string id, e.g. 'VOL-2016-04-08'
  anomaly_type      : one of VOLUME_SPIKE / RESOLUTION_DEGRADATION / CATEGORY_SURGE
  detected_date     : ISO date string of the day or week-end the anomaly applies to
  metric_name       : e.g. 'daily_incident_count', 'avg_resolution_hours'
  metric_value      : the observed value (float)
  baseline_value    : the rolling/baseline value the metric is compared to
  severity_score    : abs(z) for spikes, % change for degradations, ratio for surges
  affected_entity   : supplier name, category name, or 'ALL' for whole-business spikes
"""

from __future__ import annotations

import logging
from typing import List

import numpy as np
import pandas as pd

from app import config

logger = logging.getLogger("anomaly_detector")


# ---------------------------------------------------------------------------
# Public API: load + detect everything + save
# ---------------------------------------------------------------------------
def detect_all_anomalies(df: pd.DataFrame | None = None) -> pd.DataFrame:
    """
    Run all three detectors and return a single DataFrame of anomalies.

    Args:
        df: enriched incidents DataFrame. If None, loads from the processed
            CSV produced by data_pipeline.run_pipeline().

    Returns:
        DataFrame with the OUTPUT SCHEMA documented at the top of the module.
    """
    if df is None:
        df = _load_incidents()
    logger.info("Running anomaly detection on %d incidents …", len(df))

    parts: List[pd.DataFrame] = [
        _detect_volume_spikes(df),
        _detect_resolution_degradation(df),
        _detect_category_surges(df),
    ]
    result = pd.concat(parts, ignore_index=True)
    # Sort by detected_date so the dashboard / LLM see chronological order.
    result = result.sort_values(
        ["detected_date", "anomaly_type", "affected_entity"]
    ).reset_index(drop=True)
    logger.info("Detected %d anomalies (%s)",
                len(result),
                result["anomaly_type"].value_counts().to_dict())
    return result


def save_anomalies(anomalies: pd.DataFrame) -> None:
    """Write the anomalies CSV to the path configured in config.py."""
    config.ensure_directories()
    anomalies.to_csv(config.ANOMALIES_CSV_PATH, index=False)
    logger.info("Wrote %d anomalies → %s",
                len(anomalies), config.ANOMALIES_CSV_PATH)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------
def _load_incidents() -> pd.DataFrame:
    """Load the enriched per-incident CSV and parse dates."""
    path = config.PROCESSED_CSV_PATH
    if not path.exists():
        raise FileNotFoundError(
            f"Enriched CSV not found at {path}.\n"
            f"FIX: run `python scripts/01_build_dataset.py` first."
        )
    df = pd.read_csv(path, low_memory=False)
    for col in ["opened_at", "closed_at", "resolved_at"]:
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], errors="coerce")
    return df


# ---------------------------------------------------------------------------
# 1) Volume spike detector
# ---------------------------------------------------------------------------
def _detect_volume_spikes(df: pd.DataFrame) -> pd.DataFrame:
    """
    Flag days whose incident count is more than ANOMALY_Z_THRESHOLD standard
    deviations above the trailing ANOMALY_WINDOW_DAYS-day mean.

    z-score = (today's count - rolling mean) / rolling std

    We require at least the full window of history before we score a day,
    so the first ANOMALY_WINDOW_DAYS days get no anomalies (their baseline
    isn't trustworthy yet). This is a deliberate trade — fewer false alarms
    at the start of the time series.
    """
    daily = (
        df.groupby(df["opened_at"].dt.date)
        .size()
        .rename("count")
        .reset_index()
        .rename(columns={"opened_at": "day"})
    )
    daily["day"] = pd.to_datetime(daily["day"])
    daily = daily.sort_values("day").reset_index(drop=True)

    window = config.ANOMALY_WINDOW_DAYS
    # min_periods=window means the rolling stats only become non-NaN once
    # we have a full window — the early days return NaN and get filtered out.
    daily["rolling_mean"] = daily["count"].rolling(window, min_periods=window).mean()
    daily["rolling_std"] = daily["count"].rolling(window, min_periods=window).std()
    # Avoid divide-by-zero on flat windows.
    daily["z"] = (daily["count"] - daily["rolling_mean"]) / daily["rolling_std"].replace(0, np.nan)

    spikes = daily[daily["z"] >= config.ANOMALY_Z_THRESHOLD].copy()

    out = pd.DataFrame({
        "anomaly_id": [f"VOL-{d.date()}" for d in spikes["day"]],
        "anomaly_type": "VOLUME_SPIKE",
        "detected_date": spikes["day"].dt.date.astype(str),
        "metric_name": "daily_incident_count",
        "metric_value": spikes["count"].astype(float).round(2),
        "baseline_value": spikes["rolling_mean"].round(2),
        "severity_score": spikes["z"].round(2),
        "affected_entity": "ALL",
    })
    logger.info("Volume spikes : %d (z ≥ %s over %dd window)",
                len(out), config.ANOMALY_Z_THRESHOLD, window)
    return out


# ---------------------------------------------------------------------------
# 2) Resolution degradation detector
# ---------------------------------------------------------------------------
def _detect_resolution_degradation(df: pd.DataFrame) -> pd.DataFrame:
    """
    For each supplier, flag a week whose mean resolution time exceeds the
    previous week's mean by more than RESOLUTION_DEGRADATION_PCT.

    We use a calendar-week resample (W-MON) rather than a sliding 7-day
    window because business stakeholders think in weeks, not 7-day deltas.
    """
    closed = df[df["resolution_hours"].notna()].copy()
    if closed.empty:
        return _empty_anomalies()

    closed["week_end"] = closed["opened_at"].dt.to_period("W-MON").dt.end_time.dt.normalize()
    weekly = (
        closed.groupby(["supplier_name", "week_end"])["resolution_hours"]
        .mean()
        .reset_index()
        .sort_values(["supplier_name", "week_end"])
    )
    weekly["prev"] = weekly.groupby("supplier_name")["resolution_hours"].shift(1)
    weekly["pct_change"] = (weekly["resolution_hours"] - weekly["prev"]) / weekly["prev"]

    bad = weekly[weekly["pct_change"] > config.RESOLUTION_DEGRADATION_PCT].copy()

    out = pd.DataFrame({
        "anomaly_id": [
            f"RES-{s}-{d.date()}"
            for s, d in zip(bad["supplier_name"], bad["week_end"])
        ],
        "anomaly_type": "RESOLUTION_DEGRADATION",
        "detected_date": bad["week_end"].dt.date.astype(str),
        "metric_name": "avg_resolution_hours_week",
        "metric_value": bad["resolution_hours"].round(2),
        "baseline_value": bad["prev"].round(2),
        # Severity = % change expressed as 0-1. Easy to compare across suppliers.
        "severity_score": bad["pct_change"].round(3),
        "affected_entity": bad["supplier_name"],
    })
    logger.info("Resolution degradations : %d (week-over-week ≥ %.0f%%)",
                len(out), config.RESOLUTION_DEGRADATION_PCT * 100)
    return out


# ---------------------------------------------------------------------------
# 3) Category surge detector
# ---------------------------------------------------------------------------
def _detect_category_surges(df: pd.DataFrame) -> pd.DataFrame:
    """
    For each category, flag any week whose ticket count exceeds
    CATEGORY_SURGE_MULTIPLIER × the average count over the previous 4 weeks.

    Why a 4-week trailing average:
      - Smooths out single-week noise.
      - Long enough to define "normal" for that category.
      - Short enough to react before the surge becomes the new normal.
    """
    df = df.copy()
    df["week_end"] = df["opened_at"].dt.to_period("W-MON").dt.end_time.dt.normalize()
    weekly = (
        df.groupby(["category", "week_end"])
        .size()
        .rename("count")
        .reset_index()
        .sort_values(["category", "week_end"])
    )
    # Trailing 4-week average EXCLUDES the current week (shift by 1).
    weekly["baseline"] = (
        weekly.groupby("category")["count"]
        .transform(lambda s: s.shift(1).rolling(4, min_periods=4).mean())
    )
    weekly["ratio"] = weekly["count"] / weekly["baseline"]

    surges = weekly[
        (weekly["baseline"].notna())
        & (weekly["baseline"] >= 5)         # ignore noisy categories with tiny baselines
        & (weekly["ratio"] >= config.CATEGORY_SURGE_MULTIPLIER)
    ].copy()

    out = pd.DataFrame({
        "anomaly_id": [
            f"CAT-{c}-{d.date()}".replace(" ", "_")
            for c, d in zip(surges["category"], surges["week_end"])
        ],
        "anomaly_type": "CATEGORY_SURGE",
        "detected_date": surges["week_end"].dt.date.astype(str),
        "metric_name": "weekly_category_count",
        "metric_value": surges["count"].astype(float).round(2),
        "baseline_value": surges["baseline"].round(2),
        "severity_score": surges["ratio"].round(2),
        "affected_entity": surges["category"],
    })
    logger.info("Category surges : %d (count ≥ %.1f × trailing 4-week mean, baseline ≥ 5)",
                len(out), config.CATEGORY_SURGE_MULTIPLIER)
    return out


def _empty_anomalies() -> pd.DataFrame:
    """Return an empty DataFrame with the canonical schema."""
    return pd.DataFrame(columns=[
        "anomaly_id", "anomaly_type", "detected_date", "metric_name",
        "metric_value", "baseline_value", "severity_score", "affected_entity",
    ])

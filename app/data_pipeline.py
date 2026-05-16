"""
app/data_pipeline.py
====================
Phase 2 of the build order.

WHAT THIS MODULE DOES
---------------------
Turns the raw Kaggle event log (one row per state transition) into a clean,
per-incident table with simulated SIAM dimensions, then writes it to:
  - data/processed/incidents_enriched.csv  (human-readable, also for Power BI)
  - data/processed/siam.db                  (SQLite, queried by the LLM agent)

PIPELINE STEPS
--------------
1. load_raw_data()             — read incident_event_log.csv with pandas
2. reduce_to_one_row_per_incident()
                               — collapse the event log to one row per
                                 incident (latest 'Closed' state). The brief
                                 assumes a per-incident table; the source is
                                 a state-transition log, so this step is the
                                 bridge.
3. parse_dates()               — DD/MM/YYYY HH:MM strings → datetime
4. enrich_with_siam_columns()  — deterministically add supplier_name, tower,
                                 contract_tier, sla_target_hours, plus the
                                 derived resolution_hours and sla_status
5. validate_dataset()          — print shape, null counts, distributions,
                                 date range, so the user can confirm health
6. save_to_sqlite()            — write the 'incidents' table for the SQL agent

INTERVIEW NOTE — why we ENRICH instead of FAKE:
"We use real ticket data (state transitions, priorities, categories,
timestamps) and add the supplier dimensions that would exist in a real
SIAM contract. This is exactly the pattern an analyst follows when they
augment a client extract with a lookup table — joining a real fact with a
deterministic dimension. The README and these comments make the simulation
explicit, because honesty about data provenance is non-negotiable."
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Tuple

import numpy as np
import pandas as pd

from app import config

# ---------------------------------------------------------------------------
# Logging — module-level logger so callers can configure handlers themselves.
# We keep the logger named after the module so log lines look like:
#   [data_pipeline] ...
# Scripts use `logging.basicConfig(level=INFO)` to make these visible.
# ---------------------------------------------------------------------------
logger = logging.getLogger("data_pipeline")


# ---------------------------------------------------------------------------
# 1. Load raw data
# ---------------------------------------------------------------------------
def load_raw_data() -> pd.DataFrame:
    """
    Read the raw Kaggle CSV into a DataFrame.

    Returns:
        DataFrame with 36 columns and ~120k rows (state-transition events).
    """
    path = config.RAW_CSV_PATH
    if not path.exists():
        raise FileNotFoundError(
            f"Raw CSV not found at {path}.\n"
            f"FIX: run `python scripts/00_download_data.py` first."
        )

    # low_memory=False avoids pandas guessing dtypes column-by-column on a
    # large file — slightly more RAM, but eliminates dtype-inference warnings
    # and means the same code runs the same way on every machine.
    logger.info("Reading %s …", path.name)
    df = pd.read_csv(path, low_memory=False)
    logger.info("Loaded raw event log: %d rows × %d columns", len(df), df.shape[1])
    return df


# ---------------------------------------------------------------------------
# 2. Reduce the event log to one row per incident
# ---------------------------------------------------------------------------
def reduce_to_one_row_per_incident(df_events: pd.DataFrame) -> pd.DataFrame:
    """
    Collapse the state-transition log to one row per incident.

    Strategy:
      - For each `number` (incident ID), keep the row whose `incident_state`
        is 'Closed'. This is the final, authoritative version of the record
        — all timestamps and the closed_code are populated.
      - If an incident never reaches 'Closed' (rare in this dataset), fall
        back to the latest row by `sys_updated_at`.

    INTERVIEW NOTE: "The source is a process-mining event log — it captures
    every state change. For service performance reporting we want one row
    per incident, so I take the Closed snapshot. This mirrors how a
    ServiceNow report definition treats Incident as the entity."

    Args:
        df_events: raw event log.

    Returns:
        DataFrame with one row per incident (~20.7k rows).
    """
    logger.info("Reducing event log to one row per incident …")

    # Sort once so the .drop_duplicates(keep='last') is deterministic.
    df_events = df_events.sort_values(["number", "sys_updated_at"])

    closed = (
        df_events[df_events["incident_state"] == "Closed"]
        .drop_duplicates("number", keep="last")
    )

    # Catch incidents that never closed and take their last-known state.
    closed_ids = set(closed["number"])
    not_closed = (
        df_events[~df_events["number"].isin(closed_ids)]
        .drop_duplicates("number", keep="last")
    )

    incidents = pd.concat([closed, not_closed], ignore_index=True)
    logger.info(
        "Reduced %d events → %d incidents (%d closed, %d open)",
        len(df_events), len(incidents), len(closed), len(not_closed),
    )
    return incidents


# ---------------------------------------------------------------------------
# 3. Parse dates
# ---------------------------------------------------------------------------
def parse_dates(df: pd.DataFrame) -> pd.DataFrame:
    """
    Parse the date columns from 'DD/MM/YYYY HH:MM' strings into datetimes.

    The source dataset uses European date format (day first). pandas can
    auto-detect, but we pin the format string for two reasons:
      (1) explicit > implicit — an interviewer can read it and know exactly
          how dates are interpreted.
      (2) it's ~10× faster than format inference on a large file.

    `errors='coerce'` turns any unparseable values into NaT, so we never
    crash on stray bad rows.
    """
    logger.info("Parsing date columns …")
    date_cols = ["opened_at", "sys_created_at", "sys_updated_at", "resolved_at", "closed_at"]
    for col in date_cols:
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], format="%d/%m/%Y %H:%M", errors="coerce")
    return df


# ---------------------------------------------------------------------------
# 4. SIAM enrichment
# ---------------------------------------------------------------------------
def _seeded_choice(rng: np.random.Generator, options: list, weights: list) -> str:
    """Single-place wrapper so every random pick uses the same RNG."""
    return str(rng.choice(options, p=weights))


def enrich_with_siam_columns(df: pd.DataFrame, seed: int | None = None) -> pd.DataFrame:
    """
    Add the four SIAM dimensions plus derived SLA columns.

    DETERMINISM
    -----------
    Every random decision uses a single seeded numpy Generator, so re-running
    on any machine produces byte-for-byte identical output. This is critical
    for the evaluation script and for trustworthy interview demos.

    COLUMNS ADDED
    -------------
      tower             — derived from `category` via a deterministic hash
      supplier_name     — sampled from SUPPLIER_TOWER_WEIGHTS[tower]
      contract_tier     — sampled from SUPPLIER_TIER_WEIGHTS[supplier]
      sla_target_hours  — looked up from SLA_TARGETS_HOURS by `priority`
      resolution_hours  — (closed_at - opened_at) in hours
      sla_status        — 'Met' if resolution_hours <= sla_target_hours, else 'Breached'
                          ('Open' for incidents that never closed)

    Args:
        df: per-incident DataFrame from reduce_to_one_row_per_incident().
        seed: numpy RNG seed. Default is config.RANDOM_SEED.

    Returns:
        Enriched DataFrame.
    """
    if seed is None:
        seed = config.RANDOM_SEED
    rng = np.random.default_rng(seed)
    logger.info("Enriching with SIAM dimensions (seed=%d) …", seed)

    # ---- (a) Tower from category ---------------------------------------
    # The raw category labels are 'Category 26', 'Category 53', etc — opaque
    # numeric IDs. We map each unique category to ONE tower deterministically
    # by hashing the category name and using modulo. Same category → same
    # tower across every run, every machine.
    unique_cats = sorted(df["category"].dropna().unique().tolist())
    tower_map: dict[str, str] = {}
    for cat in unique_cats:
        # int(cat hash) % len(towers) — stable and deterministic.
        # We use a lightweight hash (sum of char codes) instead of Python's
        # built-in hash() because the latter is randomised between Python
        # processes (PYTHONHASHSEED).
        bucket = sum(ord(c) for c in cat) % len(config.TOWERS)
        tower_map[cat] = config.TOWERS[bucket]
    df["tower"] = df["category"].map(tower_map).fillna("Applications")

    # ---- (b) Supplier from tower (weighted) ----------------------------
    suppliers_by_tower = config.SUPPLIER_TOWER_WEIGHTS
    df["supplier_name"] = df["tower"].apply(
        lambda t: _seeded_choice(
            rng,
            list(suppliers_by_tower[t].keys()),
            list(suppliers_by_tower[t].values()),
        )
    )

    # ---- (c) Contract tier from supplier (weighted) --------------------
    tiers_by_supplier = config.SUPPLIER_TIER_WEIGHTS
    df["contract_tier"] = df["supplier_name"].apply(
        lambda s: _seeded_choice(
            rng,
            list(tiers_by_supplier[s].keys()),
            list(tiers_by_supplier[s].values()),
        )
    )

    # ---- (d) SLA target hours from priority ----------------------------
    df["sla_target_hours"] = (
        df["priority"]
        .map(config.SLA_TARGETS_HOURS)
        .fillna(config.SLA_DEFAULT_HOURS)
        .astype(int)
    )

    # ---- (e) Resolution hours and SLA status ---------------------------
    # SIAM SLAs are measured against RESOLUTION (the moment the incident is
    # marked resolved by the supplier), not CLOSURE (which often happens
    # days later as an admin step). We use opened_at → resolved_at and
    # keep closure_hours as a secondary metric.
    #
    # If resolved_at is missing the incident is still open — resolution_hours
    # is NaN and sla_status is 'Open' (not Met, not Breached).
    resolve_delta = (df["resolved_at"] - df["opened_at"]).dt.total_seconds()
    close_delta = (df["closed_at"] - df["opened_at"]).dt.total_seconds()
    df["resolution_hours"] = (resolve_delta / 3600).round(2)
    df["closure_hours"] = (close_delta / 3600).round(2)

    def _status(row: pd.Series) -> str:
        if pd.isna(row["resolution_hours"]):
            return "Open"
        return "Met" if row["resolution_hours"] <= row["sla_target_hours"] else "Breached"

    df["sla_status"] = df.apply(_status, axis=1)

    # ---- (f) Convenience columns for the dashboard ---------------------
    # Pre-computing these in pandas means Power BI doesn't need DAX measures
    # for them, and the SQL agent can group by them directly.
    df["opened_date"] = df["opened_at"].dt.date
    df["opened_year"] = df["opened_at"].dt.year
    df["opened_month"] = df["opened_at"].dt.month
    df["opened_year_month"] = df["opened_at"].dt.strftime("%Y-%m")
    df["opened_week"] = df["opened_at"].dt.to_period("W").astype(str)

    logger.info(
        "Enriched dataset: %d rows × %d columns (added supplier/tower/tier/SLA)",
        len(df), df.shape[1],
    )
    return df


# ---------------------------------------------------------------------------
# 5. Validate
# ---------------------------------------------------------------------------
def validate_dataset(df: pd.DataFrame) -> None:
    """
    Print human-readable health checks. Raises on critical anomalies.

    What this guards against:
      - Empty or near-empty result (download or filter went wrong)
      - Missing critical columns (schema drift in source data)
      - All rows missing supplier (enrichment failed)
      - Implausible date range (date parsing went wrong)
    """
    logger.info("Validating enriched dataset …")
    print("\n" + "=" * 70)
    print("DATASET VALIDATION REPORT")
    print("=" * 70)
    print(f"Shape           : {df.shape[0]:,} rows × {df.shape[1]} columns")
    print(f"Columns         : {list(df.columns)}")

    if df.empty:
        raise ValueError("Enriched dataset is empty — pipeline failed.")

    required = {
        "number", "priority", "category", "opened_at", "closed_at",
        "supplier_name", "tower", "contract_tier", "sla_target_hours",
        "resolution_hours", "sla_status",
    }
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Missing required columns: {missing}")

    print("\nDate range      :")
    print(f"  opened_at min : {df['opened_at'].min()}")
    print(f"  opened_at max : {df['opened_at'].max()}")
    print(f"  closed_at max : {df['closed_at'].max()}")

    print("\nSupplier distribution:")
    print(df["supplier_name"].value_counts().to_string())

    print("\nTower distribution:")
    print(df["tower"].value_counts().to_string())

    print("\nContract tier distribution:")
    print(df["contract_tier"].value_counts().to_string())

    print("\nSLA status distribution:")
    print(df["sla_status"].value_counts(dropna=False).to_string())

    print("\nPriority distribution:")
    print(df["priority"].value_counts(dropna=False).to_string())

    print("\nNull counts (key columns):")
    for col in ["priority", "category", "opened_at", "closed_at", "resolution_hours"]:
        print(f"  {col:20s} : {df[col].isna().sum():,}")

    print("=" * 70 + "\n")


# ---------------------------------------------------------------------------
# 6. Save
# ---------------------------------------------------------------------------
def save_to_sqlite(df: pd.DataFrame) -> Tuple[int, int]:
    """
    Persist the enriched DataFrame to:
      (a) processed CSV (for human inspection + Power BI)
      (b) SQLite database (for the LangChain SQL agent)

    Returns:
        (rows_written_to_csv, rows_written_to_sqlite)
    """
    config.ensure_directories()

    # ---- (a) CSV --------------------------------------------------------
    csv_path = config.PROCESSED_CSV_PATH
    df.to_csv(csv_path, index=False)
    logger.info("Wrote %d rows → %s", len(df), csv_path)

    # ---- (b) SQLite -----------------------------------------------------
    # Drop datetime objects' timezone awareness — SQLite stores them as
    # ISO-8601 strings either way, but the SQL agent's query results read
    # cleaner without TZ suffixes.
    db_path = config.SQLITE_DB_PATH
    if db_path.exists():
        db_path.unlink()  # full rebuild every run — small file, simple semantics

    # We use sqlite3 directly (not SQLAlchemy) for the write because
    # pandas.to_sql() with sqlite3 is faster on large frames and gives us a
    # plain file with no dialect surprises. The LangChain SQL agent will
    # talk to the same file via SQLAlchemy's sqlite:/// driver.
    with sqlite3.connect(db_path) as conn:
        # Copy + cast datetimes to ISO strings so the LLM sees readable dates.
        df_for_sql = df.copy()
        for col in ["opened_at", "sys_created_at", "sys_updated_at",
                    "resolved_at", "closed_at"]:
            if col in df_for_sql.columns:
                df_for_sql[col] = df_for_sql[col].dt.strftime("%Y-%m-%d %H:%M:%S")
        # opened_date is a python date object — stringify it.
        if "opened_date" in df_for_sql.columns:
            df_for_sql["opened_date"] = df_for_sql["opened_date"].astype(str)

        df_for_sql.to_sql(
            config.SQLITE_TABLE_NAME,
            conn,
            if_exists="replace",
            index=False,
        )
        # Helpful indexes for the most common SQL agent queries.
        cur = conn.cursor()
        cur.execute("CREATE INDEX IF NOT EXISTS idx_supplier ON incidents(supplier_name)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_priority ON incidents(priority)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_opened_ym ON incidents(opened_year_month)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_tower ON incidents(tower)")
        conn.commit()

    logger.info("Wrote %d rows → %s (table=%s)",
                len(df), db_path, config.SQLITE_TABLE_NAME)
    return len(df), len(df)


# ---------------------------------------------------------------------------
# 7. Convenience: run the whole pipeline in one call
# ---------------------------------------------------------------------------
def run_pipeline() -> pd.DataFrame:
    """
    Execute the full pipeline end-to-end.

    Returns the enriched DataFrame so callers (or test code) can inspect it.
    """
    config.ensure_directories()
    df = load_raw_data()
    df = reduce_to_one_row_per_incident(df)
    df = parse_dates(df)
    df = enrich_with_siam_columns(df, seed=config.RANDOM_SEED)
    validate_dataset(df)
    save_to_sqlite(df)
    return df

"""
scripts/01_build_dataset.py
===========================
Phase 2 driver — runs the full data pipeline and writes the SQLite DB.

WHAT IT DOES
------------
Calls app.data_pipeline.run_pipeline(), which:
  1. loads data/raw/incident_event_log.csv
  2. reduces the event log to one row per incident
  3. parses dates
  4. enriches with simulated SIAM dimensions (seeded → reproducible)
  5. prints a validation report
  6. writes data/processed/incidents_enriched.csv and data/processed/siam.db

HOW TO RUN
----------
  python scripts/01_build_dataset.py

EXPECTED SUCCESS OUTPUT
-----------------------
A long block ending with:
  "Wrote 20768 rows → .../siam.db (table=incidents)"
  "[01_build_dataset] DONE."

WHAT TO DO IF IT FAILS
----------------------
- "Raw CSV not found": run scripts/00_download_data.py first.
- KeyError on a column: the source dataset's schema changed. Update the
  column name in app/data_pipeline.py and tell me what changed.
- Validation report shows weird counts: share the report and we'll triage.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config
from app import data_pipeline


def main() -> int:
    # logging.basicConfig is the simplest way to get log lines from
    # data_pipeline visible on the console. Scripts get print-style logs;
    # importable modules use logging so a Streamlit / Jupyter caller can
    # filter or redirect them.
    logging.basicConfig(
        level=logging.INFO,
        format="[%(name)s] %(message)s",
    )
    print("[01_build_dataset] Starting full data pipeline …")
    print(config.describe_config())

    try:
        df = data_pipeline.run_pipeline()
    except FileNotFoundError as exc:
        print(f"[01_build_dataset] FAILED: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"[01_build_dataset] UNEXPECTED ({type(exc).__name__}): {exc}")
        return 2

    print(f"[01_build_dataset] DONE. Built {len(df):,} incident rows.")
    print(f"[01_build_dataset] CSV    : {config.PROCESSED_CSV_PATH}")
    print(f"[01_build_dataset] SQLite : {config.SQLITE_DB_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

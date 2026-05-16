"""
scripts/02_detect_anomalies.py
==============================
Phase 3 driver — runs the three statistical anomaly detectors and writes
output/anomalies.csv.

HOW TO RUN
----------
  python scripts/02_detect_anomalies.py

EXPECTED SUCCESS OUTPUT
-----------------------
  [02_detect_anomalies] Loaded 20,768 incidents
  [anomaly_detector] Volume spikes : N
  [anomaly_detector] Resolution degradations : N
  [anomaly_detector] Category surges : N
  [02_detect_anomalies] Wrote anomalies.csv with N rows.

WHAT THIS DOES NOT DO
---------------------
This script does NOT call any LLM. The natural-language EXPLANATIONS for
the anomalies are produced by scripts/03_generate_summaries.py /
app/anomaly_explainer.py in Phase 4.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import anomaly_detector


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="[%(name)s] %(message)s")
    print("[02_detect_anomalies] Starting anomaly detection …")
    try:
        anomalies = anomaly_detector.detect_all_anomalies()
        anomaly_detector.save_anomalies(anomalies)
    except FileNotFoundError as exc:
        print(f"[02_detect_anomalies] FAILED: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"[02_detect_anomalies] UNEXPECTED ({type(exc).__name__}): {exc}")
        return 2

    # Show the user a tiny preview so they don't have to open the CSV.
    print(f"[02_detect_anomalies] Wrote anomalies.csv with {len(anomalies)} rows.")
    if not anomalies.empty:
        print("\nFirst 8 anomalies:")
        print(anomalies.head(8).to_string(index=False))
    print("\n[02_detect_anomalies] DONE.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

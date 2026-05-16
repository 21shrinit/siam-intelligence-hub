"""
scripts/03b_explain_anomalies.py
================================
Phase 4b driver — call app.anomaly_explainer.explain_all_anomalies() and
save output/anomaly_explanations.csv.

Why a separate script instead of tacking this onto 02_detect_anomalies.py:
  - Detection is deterministic + free (no LLM); explanation is LLM-backed.
    Keeping them separate means a user can re-run detection any time
    without spending LLM quota, and can re-run explanation independently
    if they change the prompt.

HOW TO RUN
----------
  python scripts/03b_explain_anomalies.py

PREREQS
-------
  - scripts/02_detect_anomalies.py has produced output/anomalies.csv
  - GOOGLE_API_KEY is set (see .env)
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import anomaly_explainer


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="[%(name)s] %(message)s")
    print("[03b_explain_anomalies] Explaining anomalies …")
    try:
        df = anomaly_explainer.explain_all_anomalies()
        anomaly_explainer.save_explanations(df)
    except FileNotFoundError as exc:
        print(f"[03b_explain_anomalies] FAILED: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"[03b_explain_anomalies] UNEXPECTED ({type(exc).__name__}): {exc}")
        return 2
    print(f"[03b_explain_anomalies] DONE. {len(df)} explanations written.")
    if not df.empty:
        print("\nFirst explanation:")
        print("  explanation     :", df.iloc[0].get("explanation", "")[:200])
        print("  potential_causes:", df.iloc[0].get("potential_causes", "")[:200])
    return 0


if __name__ == "__main__":
    sys.exit(main())

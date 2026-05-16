"""
scripts/03_generate_summaries.py
================================
Phase 4a driver — generate one executive summary per month present in the
dataset, save them to output/monthly_summaries.csv (consumed by Power BI
and the Streamlit Executive Summary page).

HOW TO RUN
----------
  python scripts/03_generate_summaries.py            # all months
  python scripts/03_generate_summaries.py 2016 4     # one month only

WHAT TO EXPECT
--------------
For our dataset (Feb-May 2016) you'll see 4 LLM calls. With Gemini Flash
each takes ~3-6 seconds, so the whole run completes in well under a minute.

WHAT TO DO IF IT FAILS
----------------------
- "GOOGLE_API_KEY is not set": check .env. The script never starts the LLM
  unless the key is present.
- "[LLM error: ResourceExhausted]": Gemini free-tier rate limit. Wait a
  minute and re-run.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config
from app import summary_generator


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="[%(name)s] %(message)s")
    print("[03_generate_summaries] Starting summary generation …")

    if len(sys.argv) == 3:
        # Single-month mode: useful for testing one month before batch.
        try:
            year = int(sys.argv[1])
            month = int(sys.argv[2])
        except ValueError:
            print("Usage: python scripts/03_generate_summaries.py [YEAR MONTH]")
            return 1

        text = summary_generator.generate_summary(year, month)
        print("\n" + "=" * 70)
        print(text)
        print("=" * 70)
        return 0

    try:
        df_sum = summary_generator.generate_all_monthly_summaries()
        summary_generator.save_summaries(df_sum)
    except FileNotFoundError as exc:
        print(f"[03_generate_summaries] FAILED: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"[03_generate_summaries] UNEXPECTED ({type(exc).__name__}): {exc}")
        return 2

    print(f"\n[03_generate_summaries] Wrote {len(df_sum)} summaries.")
    print("\nFirst summary preview:")
    print("-" * 70)
    if not df_sum.empty:
        print(df_sum.iloc[0]["summary_text"][:600] + " …")
    print("-" * 70)
    print("[03_generate_summaries] DONE.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

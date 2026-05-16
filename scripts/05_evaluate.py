"""
scripts/05_evaluate.py
======================
Phase 7 evaluation driver — runs the NL Query test set end-to-end and
prints a pass/fail table.

WHAT IT EVALUATES
-----------------
Only the NL Query feature (text-to-SQL) — that's the only feature with a
fully automated rubric. The other three (summary, anomaly explanations,
root-cause hypotheses) are scored manually per `evaluation/eval_rubric.md`.

HOW TO RUN
----------
  python scripts/05_evaluate.py

WHAT YOU'LL SEE
---------------
  - a progress log, one line per question
  - a summary table with per-question PASS/FAIL
  - overall pass-rate per category and in total
  - a CSV written to evaluation/results/nl_query_results.csv

INTERVIEW NOTE
--------------
"A portfolio ML/LLM project without an evaluation loop is a demo, not a
system. Even a 15-question test set catches regressions when we tweak
prompts. In production this grows into a CI job that fails PRs whose
pass-rate drops."
"""

from __future__ import annotations

import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Dict

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config
from app import nl_query


# ---------------------------------------------------------------------------
# Per-question grading
# ---------------------------------------------------------------------------
def _grade(q: Dict, result: Dict, elapsed: float) -> Dict:
    """Apply the rubric rules in evaluation/eval_rubric.md."""
    answer = (result.get("answer") or "").lower()
    sql = (result.get("sql_query") or "").lower()
    expected_answer_any = [s.lower() for s in q.get("expected_answer_contains", [])]
    expected_sql_all = [s.lower() for s in q.get("expected_sql_must_reference", [])]

    sql_ok = result.get("sql_query") is not None and result.get("row_count", 0) >= 0
    answer_match = (
        not expected_answer_any
        or any(s in answer for s in expected_answer_any)
    )
    sql_match = (
        not expected_sql_all
        or all(s in sql for s in expected_sql_all)
    )
    passed = bool(sql_ok and answer_match and sql_match)

    return {
        "id": q["id"],
        "category": q["category"],
        "question": q["question"],
        "sql_ok": sql_ok,
        "answer_match": answer_match,
        "sql_match": sql_match,
        "pass": passed,
        "answer": (result.get("answer") or "")[:200],
        "sql_query": (result.get("sql_query") or "")[:200],
        "row_count": result.get("row_count"),
        "elapsed_seconds": round(elapsed, 2),
    }


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------
def main() -> int:
    logging.basicConfig(level=logging.WARNING, format="[%(name)s] %(message)s")

    test_path = config.EVAL_DIR / "test_questions.json"
    if not test_path.exists():
        print(f"[05_evaluate] Test set not found at {test_path}")
        return 1

    with test_path.open() as fh:
        spec = json.load(fh)
    questions = spec["questions"]
    print(f"[05_evaluate] Running {len(questions)} NL-query tests "
          f"against model={config.LLM_PROVIDER}/{config.GEMINI_MODEL_NAME}")
    print()

    # Gemini's free tier caps gemini-2.5-flash-lite at 15 requests/min.
    # Each question fires 2 LLM calls (SQL gen + narration). We aim at
    # 12 seconds per question (=> 5 q/min, 10 LLM calls/min) which
    # leaves comfortable headroom for the occasional retry-with-backoff
    # the underlying client does on transient 429s. Paid-tier / OpenAI
    # users can lower this freely.
    PACE_SECONDS_PER_QUESTION = 12

    rows = []
    for i, q in enumerate(questions):
        t0 = time.time()
        try:
            result = nl_query.answer_question(q["question"])
        except Exception as exc:  # noqa: BLE001
            result = {
                "answer": f"[error: {type(exc).__name__}: {exc}]",
                "sql_query": None, "row_count": 0,
            }
        elapsed = time.time() - t0
        graded = _grade(q, result, elapsed)
        mark = "PASS" if graded["pass"] else "FAIL"
        print(f"  {mark:4s} [{q['id']}] ({q['category']}) "
              f"{q['question'][:60]:60s}  {elapsed:>5.1f}s")
        rows.append(graded)

        # Pace the next call to stay under free-tier quota. We skip the
        # wait on the last question.
        if i < len(questions) - 1:
            sleep_for = max(0.0, PACE_SECONDS_PER_QUESTION - elapsed)
            if sleep_for > 0:
                time.sleep(sleep_for)

    # ---- summary by category ------------------------------------------
    df = pd.DataFrame(rows)
    print("\n" + "=" * 72)
    print("SUMMARY")
    print("=" * 72)
    by_cat = (
        df.groupby("category")["pass"]
        .agg(["sum", "count"])
        .rename(columns={"sum": "passed", "count": "total"})
    )
    by_cat["rate"] = (by_cat["passed"] / by_cat["total"] * 100).round(1).astype(str) + "%"
    print(by_cat.to_string())
    overall_pass = int(df["pass"].sum())
    overall_total = len(df)
    print(f"\nOVERALL: {overall_pass}/{overall_total} "
          f"({overall_pass / overall_total * 100:.1f}%)  "
          f"— target ≥ 80% (12/15)")

    # ---- persist ------------------------------------------------------
    config.ensure_directories()
    out_path = config.EVAL_RESULTS_DIR / "nl_query_results.csv"
    df["evaluated_at"] = datetime.utcnow().isoformat(timespec="seconds") + "Z"
    df.to_csv(out_path, index=False)
    print(f"\n[05_evaluate] Wrote results → {out_path}")

    # Shell exit code 0 on target met, 1 otherwise — useful in CI later.
    return 0 if overall_pass / overall_total >= 0.80 else 1


if __name__ == "__main__":
    sys.exit(main())

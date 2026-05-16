"""
app/nl_query.py
===============
Phase 4c — natural-language → SQL over the SIAM SQLite database.

DESIGN: A DELIBERATELY SIMPLE 2-STEP PIPELINE
----------------------------------------------
LangChain ships a generic `create_sql_agent` that uses tool-calling in a
ReAct loop — list tables, read schema, try a query, reflect, retry. For a
multi-schema warehouse that is the right tool. For us it is overkill AND
unreliable on small Gemini Flash variants (they sometimes stop after the
first tool call).

We have exactly ONE table with a stable schema, so we use a simpler,
faster pipeline that is the essence of every production text-to-SQL
system:

    Step 1 (LLM call #1): given the SCHEMA + a few example Q→SQL pairs,
                          produce a single SELECT query. Nothing else.
    Step 2 (pandas):      execute that SQL read-only against SQLite.
    Step 3 (LLM call #2): given the question + SQL + result sample,
                          produce a 1-3 sentence natural-language answer.

Benefits over the generic agent:
  - exactly 2 LLM calls per question (predictable cost + quota)
  - full SQL is always available for the UI transparency panel
  - the SQL is validated by a simple SELECT-only guard BEFORE execution
  - errors surface cleanly — a bad SQL produces a single clear message
    rather than a loop that retries until it runs out of iterations

INTERVIEW NOTE — TEXT-TO-SQL RISKS AND MITIGATIONS
--------------------------------------------------
"Text-to-SQL can generate incorrect queries. Mitigations I built in:
   (1) restrict to a single table with a known schema (dramatically
       reduces the problem surface),
   (2) refuse to execute anything that isn't a plain SELECT
       (read-only safety, plus a regex check for forbidden keywords),
   (3) always show the user the SQL that was executed,
   (4) cap result-set size on the query itself (LIMIT 100),
   (5) evaluate on a stable test set (evaluation/test_questions.json).
In production I'd layer on row-cost estimation, query-log auditing, and
human-in-the-loop sign-off for high-stakes questions."
"""

from __future__ import annotations

import logging
import re
from typing import Dict, List

import pandas as pd
from sqlalchemy import create_engine, text

from app import config
from app import llm_client

logger = logging.getLogger("nl_query")


# ---------------------------------------------------------------------------
# 1) The schema prompt (static) — passed to the LLM in step 1
# ---------------------------------------------------------------------------
# We describe the schema in natural English, NOT in raw CREATE TABLE form.
# English prose gives the LLM the column semantics (not just the types) and
# uses fewer tokens. We also show 4 worked examples — few-shot examples are
# the single most effective accuracy lever in text-to-SQL.
SCHEMA_DESCRIPTION = """\
Database: SQLite. One table only:

TABLE incidents  (one row per ITSM incident, ~20 700 rows)

Columns you should use:
  number             TEXT       — incident id, e.g. 'INC0000045'
  priority           TEXT       — EXACTLY one of '1 - Critical', '2 - High',
                                   '3 - Moderate', '4 - Low'
  category           TEXT       — e.g. 'Category 26'
  subcategory        TEXT
  supplier_name      TEXT       — EXACTLY one of Atos, Capgemini, TCS, HCL, DXC
  tower              TEXT       — EXACTLY one of Network, Applications,
                                   End User, Infrastructure
  contract_tier      TEXT       — Gold, Silver or Bronze
  sla_target_hours   INTEGER    — 4, 8, 24 or 48
  resolution_hours   REAL       — NULL for still-open incidents
  sla_status         TEXT       — 'Met', 'Breached' or 'Open'
  opened_at          TEXT       — ISO timestamp 'YYYY-MM-DD HH:MM:SS'
  closed_at          TEXT       — ISO timestamp or NULL
  opened_year        INTEGER    — e.g. 2016
  opened_month       INTEGER    — 1..12
  opened_year_month  TEXT       — 'YYYY-MM'
  reassignment_count INTEGER
  reopen_count       INTEGER

Date range in the data: 2016-02-29 to 2016-05-13.
"""

FEW_SHOT_EXAMPLES = """\
Example 1
Q: How many P1 incidents are there in total?
SQL: SELECT COUNT(*) AS p1_count FROM incidents WHERE priority = '1 - Critical';

Example 2
Q: What is the SLA breach rate by supplier?
SQL: SELECT supplier_name,
            ROUND(100.0 * SUM(CASE WHEN sla_status = 'Breached' THEN 1 ELSE 0 END)
                        / NULLIF(SUM(CASE WHEN sla_status IN ('Met','Breached') THEN 1 ELSE 0 END), 0), 2)
              AS breach_rate_pct,
            SUM(CASE WHEN sla_status IN ('Met','Breached') THEN 1 ELSE 0 END) AS closed
     FROM incidents
     GROUP BY supplier_name
     ORDER BY breach_rate_pct DESC;

Example 3
Q: Show average resolution time by tower for April 2016.
SQL: SELECT tower,
            ROUND(AVG(resolution_hours), 2) AS avg_hours,
            COUNT(*) AS incidents
     FROM incidents
     WHERE opened_year_month = '2016-04' AND resolution_hours IS NOT NULL
     GROUP BY tower
     ORDER BY avg_hours DESC;

Example 4
Q: Which supplier had the most P1 incidents in the data?
SQL: SELECT supplier_name, COUNT(*) AS p1_count
     FROM incidents
     WHERE priority = '1 - Critical'
     GROUP BY supplier_name
     ORDER BY p1_count DESC
     LIMIT 5;
"""

SQL_GEN_PROMPT = """\
You are a text-to-SQL generator for a SIAM service-management dashboard.

{schema}

RULES YOU MUST FOLLOW
1. Write EXACTLY ONE SQLite SELECT statement. No comments, no commentary,
   no markdown fences, no multiple queries, no semicolons mid-statement.
2. Use only columns and values listed in the schema. Priority values must
   be quoted in full ('1 - Critical', not 'P1' or '1').
3. Prefer COUNT, AVG, SUM, percentages and GROUP BY over listing rows.
4. ALWAYS add LIMIT 100 if your query could return more than 100 rows.
5. If the question cannot be answered from this schema, output exactly
   the string:   SELECT 'NOT_SUPPORTED' AS reason;

{examples}

Now answer this question. Output ONLY the SQL, one line or multi-line,
nothing else.

Q: {question}
SQL:"""

NARRATE_PROMPT = """\
You are a SIAM analyst. Given the user's question, the SQL that was run,
and the first few rows of the result, write a SHORT (1-3 sentence) answer
in plain English.

Rules:
- Use ONLY the numbers in the result rows below. Do not invent figures.
- If the result is empty, say "I couldn't find data matching that question".
- Do not mention SQL, the schema, or ask follow-up questions.
- End with the row count ("Based on N rows.") so the user knows the basis.

Question: {question}
SQL executed: {sql}
Result rows (first {row_count}):
{rows}

Answer:"""


# ---------------------------------------------------------------------------
# 2) Public entry point
# ---------------------------------------------------------------------------
def answer_question(question: str) -> Dict:
    """
    End-to-end: NL → SQL → execute → NL answer.

    Returns:
        {
          "question": str,
          "answer":   str,                   # the natural-language answer
          "sql_query": str | None,           # SQL actually executed
          "data_preview": list[dict] | None, # up to 5 result rows
          "row_count": int,                  # total rows returned by SQL
          "confidence_note": str,
          "disclaimer": str,
        }
    """
    if not config.SQLITE_DB_PATH.exists():
        raise FileNotFoundError(
            f"SQLite DB not found at {config.SQLITE_DB_PATH}.\n"
            f"FIX: run `python scripts/01_build_dataset.py` first."
        )

    # --- Step 1: generate SQL ------------------------------------------
    prompt = SQL_GEN_PROMPT.format(
        schema=SCHEMA_DESCRIPTION,
        examples=FEW_SHOT_EXAMPLES,
        question=question.strip(),
    )
    raw_sql = llm_client.safe_invoke(prompt)
    # Distinguish an LLM failure (quota/transport/etc.) from a genuinely
    # empty model response so we can give the user an actionable message.
    if raw_sql.startswith(llm_client.LLM_ERROR_PREFIX):
        return _make_result(
            question,
            answer=(f"Language model is currently unavailable ({raw_sql}). "
                    "This is often a free-tier rate-limit / daily-quota "
                    "issue — wait a minute and retry, or switch provider "
                    "via LLM_PROVIDER in .env."),
            sql=None, rows=[],
        )
    sql = _clean_sql(raw_sql)

    if not sql:
        return _make_result(question, answer="I couldn't generate SQL for that "
                            "question — try rephrasing.",
                            sql=None, rows=[])

    if "NOT_SUPPORTED" in sql.upper():
        return _make_result(question, answer="That question isn't answerable "
                            "from the incidents table. Try one that uses "
                            "priority, supplier, tower, SLA status, or dates.",
                            sql=sql, rows=[])

    if not _is_safe_select(sql):
        logger.warning("Refusing unsafe SQL: %s", sql[:160])
        return _make_result(question,
                            answer="The generated SQL did not pass the safety "
                                   "check (read-only SELECTs only). No data "
                                   "was touched.",
                            sql=sql, rows=[])

    # --- Step 2: execute --------------------------------------------------
    df, sql_error = _execute(sql)
    if sql_error:
        return _make_result(question,
                            answer=f"The generated SQL failed to run: {sql_error}. "
                                   "You can inspect the SQL below and rephrase.",
                            sql=sql, rows=[])

    preview = df.head(5).to_dict(orient="records")
    rows_for_prompt = df.head(20).to_dict(orient="records")

    # --- Step 3: narrate --------------------------------------------------
    narrate = NARRATE_PROMPT.format(
        question=question,
        sql=sql,
        row_count=len(df),
        rows=_compact_rows(rows_for_prompt),
    )
    answer = llm_client.safe_invoke(narrate, fallback="").strip()
    if not answer or answer.startswith(llm_client.LLM_ERROR_PREFIX):
        # Degrade gracefully: if narration fails (quota, network, empty),
        # at least show the numeric result so the dashboard isn't blank.
        answer = (f"SQL returned {len(df)} rows. "
                  f"First rows: {preview[:3]}  "
                  "(AI narration unavailable; showing raw result.)")

    return _make_result(question, answer=answer, sql=sql,
                        rows=preview, total=len(df))


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------
def _make_result(question: str, *, answer: str, sql: str | None,
                 rows: list, total: int | None = None) -> Dict:
    if total is None:
        total = len(rows)
    if total == 0:
        note = "Query returned 0 rows — answer reflects 'not found in data'."
    else:
        note = f"Based on {total} row(s) returned by the SQL below."
    return {
        "question": question,
        "answer": answer,
        "sql_query": sql,
        "data_preview": rows,
        "row_count": total,
        "confidence_note": note,
        "disclaimer": config.AI_DISCLAIMER_LONG,
    }


def _clean_sql(raw: str) -> str:
    """Strip ```sql fences, leading 'SQL:' prefix, trailing semicolon."""
    if not raw:
        return ""
    s = raw.strip()
    if s.startswith("```"):
        s = s.strip("`").strip()
        if s.lower().startswith("sql"):
            s = s[3:].lstrip("\n ").lstrip(":").lstrip()
    # If the model prefixed 'SQL:' anyway.
    if s.lower().startswith("sql:"):
        s = s[4:].lstrip()
    return s.rstrip(";").strip()


def _is_safe_select(sql: str) -> bool:
    """Belt-and-braces: only allow read-only single-statement SELECTs."""
    stripped = sql.strip().rstrip(";")
    if ";" in stripped:
        return False
    if not re.match(r"^\s*select\b", stripped, re.IGNORECASE):
        return False
    forbidden = ("insert", "update", "delete", "drop", "alter",
                 "create", "attach", "pragma")
    lowered = stripped.lower()
    return not any(re.search(rf"\b{w}\b", lowered) for w in forbidden)


def _execute(sql: str) -> tuple[pd.DataFrame, str | None]:
    """Run the SQL read-only. Returns (df, error_msg_or_None)."""
    try:
        engine = create_engine(f"sqlite:///{config.SQLITE_DB_PATH}")
        with engine.connect() as conn:
            df = pd.read_sql(text(sql), conn)
        return df, None
    except Exception as exc:  # noqa: BLE001
        return pd.DataFrame(), str(exc).split("\n")[0][:200]


def _compact_rows(rows: List[dict]) -> str:
    """Stringify rows in a compact form that the LLM handles well."""
    if not rows:
        return "(no rows)"
    lines = []
    for r in rows:
        lines.append(", ".join(f"{k}={v}" for k, v in r.items()))
    return "\n".join(lines)


# Back-compat shim for any caller that used the agent helper name.
def get_sql_agent():  # pragma: no cover
    """Deprecated — kept so old callers don't break; use answer_question()."""
    raise NotImplementedError(
        "The generic SQL agent was replaced by a deterministic 2-step "
        "pipeline. Use app.nl_query.answer_question(question) instead."
    )

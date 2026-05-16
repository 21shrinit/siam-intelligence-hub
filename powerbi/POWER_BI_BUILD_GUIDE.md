# Power BI Build Guide — SIAM Service Performance Intelligence Hub

This guide takes you from a fresh Power BI Desktop install to the finished
`SIAM_Intelligence_Hub.pbix` in **about 45 minutes**. Every step names the
specific file, column, and visual setting so you can follow it in order
without second-guessing.

> **Before you start** — run the four Python scripts so the data is
> ready:
> ```
> python scripts/01_build_dataset.py     # creates data/processed/siam.db + CSV
> python scripts/02_detect_anomalies.py  # creates output/anomalies.csv
> python scripts/03_generate_summaries.py     # creates output/monthly_summaries.csv
> python scripts/03b_explain_anomalies.py     # creates output/anomaly_explanations.csv
> ```

---

## 0. One-off: install Power BI Desktop + the SQLite ODBC driver

Power BI reads SQLite through an ODBC connection, so you need one extra
driver on Windows:

1. Install **Power BI Desktop** from the Microsoft Store (free).
2. Install the **SQLite ODBC driver** from http://www.ch-werner.de/sqliteodbc
   (pick `sqliteodbc_w64.exe` for 64-bit Windows).
3. Open **ODBC Data Sources (64-bit)** from the Windows start menu.
4. On the **User DSN** tab click **Add…**, choose **SQLite3 ODBC Driver**,
   click **Finish**.
5. Fill in:
   - **Data Source Name**: `siam_db`
   - **Database Name**: browse to `…/siam-intelligence-hub/data/processed/siam.db`
6. Click **OK**. You now have a DSN called `siam_db` that Power BI can use.

> Mac users: Power BI Desktop does not run on macOS. Either use a Windows
> VM / virtual machine, or skip the SQLite connection and load
> `data/processed/incidents_enriched.csv` directly — every step below
> still works, just pick "Text/CSV" where it says "ODBC".

---

## 1. Connect the data sources

Open Power BI Desktop → **Home → Get data**.

Add all four sources one at a time:

| # | Source type | Pointer | Promote first row as headers? |
|---|------------|---------|-------------------------------|
| 1 | **ODBC** | DSN `siam_db` → table `incidents` | n/a |
| 2 | **Text/CSV** | `output/monthly_summaries.csv` | yes |
| 3 | **Text/CSV** | `output/anomalies.csv` | yes |
| 4 | **Text/CSV** | `output/anomaly_explanations.csv` | yes |

After the final **Load**, the right-hand **Fields** pane should show four
tables: `incidents`, `monthly_summaries`, `anomalies`,
`anomaly_explanations`.

---

## 2. Fix a few column types

Click **Home → Transform data** to open Power Query. For each table make
sure these columns have the right type — Power BI sometimes imports dates
as text:

| Table | Column | Set type to |
|---|---|---|
| incidents | opened_at, closed_at, resolved_at | Date/Time |
| incidents | opened_date | Date |
| incidents | resolution_hours, sla_target_hours | Decimal / Whole |
| monthly_summaries | year, month | Whole number |
| anomalies | detected_date | Date |
| anomalies | metric_value, baseline_value, severity_score | Decimal |

Click **Close & Apply** when done.

---

## 3. Build the DAX measures (Modeling → New measure)

These are the KPIs every page reuses. Create them on the `incidents` table.

```DAX
Total Incidents = COUNTROWS ( incidents )

SLA Met % =
VAR Closed  = CALCULATE ( [Total Incidents], incidents[sla_status] IN { "Met", "Breached" } )
VAR Met     = CALCULATE ( [Total Incidents], incidents[sla_status] = "Met" )
RETURN DIVIDE ( Met, Closed )

SLA Breach % =
VAR Closed    = CALCULATE ( [Total Incidents], incidents[sla_status] IN { "Met", "Breached" } )
VAR Breached  = CALCULATE ( [Total Incidents], incidents[sla_status] = "Breached" )
RETURN DIVIDE ( Breached, Closed )

Avg MTTR (hrs) =
AVERAGE ( incidents[resolution_hours] )

P1 Incidents =
CALCULATE ( [Total Incidents], incidents[priority] = "1 - Critical" )

P1 Incidents % =
DIVIDE ( [P1 Incidents], [Total Incidents] )

Open Incidents =
CALCULATE ( [Total Incidents], incidents[sla_status] = "Open" )
```

Format **SLA Met %** and **SLA Breach %** as **Percentage** (0.0%) in the
**Measure tools** ribbon so cards don't display `0.5289`.

---

## 4. Page 1 — Executive Overview

Rename the default page `Executive Overview`. Drop the following visuals
onto the canvas:

### KPI cards (top row)

Five **Card** visuals, left to right:

| Card | Field |
|---|---|
| 1 | [Total Incidents] |
| 2 | [SLA Met %] |
| 3 | [Avg MTTR (hrs)] |
| 4 | [P1 Incidents] |
| 5 | [Open Incidents] |

Format each card: turn off **Category label**, set **Data label** text size
to 28 pt, change **Background** to a light tile colour.

### Line chart — weekly incident volume

- Visual: **Line chart**
- X-axis: `incidents[opened_week]`
- Y-axis: `[Total Incidents]`
- Title: "Incident volume by week"
- Format: turn on data labels, axis title off.

### Clustered bar chart — SLA breach rate by supplier

- Visual: **Clustered bar chart**
- Y-axis: `incidents[supplier_name]`
- X-axis: `[SLA Breach %]`
- Sort: descending by value
- Title: "SLA breach rate by supplier"

### Donut — priority distribution

- Visual: **Donut chart**
- Legend: `incidents[priority]`
- Values: `[Total Incidents]`
- Title: "Incidents by priority"

### Slicer row (bottom)

- Horizontal slicer on `incidents[opened_year_month]`
- Horizontal slicer on `incidents[tower]`

---

## 5. Page 2 — Supplier Scorecard

Add a new page called `Supplier Scorecard`.

### Matrix — supplier × tower with SLA counts

- Visual: **Matrix**
- Rows: `incidents[supplier_name]`
- Columns: `incidents[tower]`
- Values: `[Total Incidents]` and `[SLA Breach %]`
- Turn on **conditional formatting** (Format pane → Cell elements) for
  **SLA Breach %**: red scale.

### Column chart — avg resolution by supplier

- Visual: **Clustered column chart**
- X-axis: `incidents[supplier_name]`
- Y-axis: `[Avg MTTR (hrs)]`
- Sort descending.

### Scatter — tier vs SLA adherence

- Visual: **Scatter chart**
- Legend: `incidents[supplier_name]`
- Details: `incidents[contract_tier]`
- X-axis: `[SLA Met %]`
- Y-axis: `[Avg MTTR (hrs)]`
- Size: `[Total Incidents]`

### Slicers

- `incidents[tower]`
- `incidents[priority]`
- `incidents[opened_year_month]`

---

## 6. Page 3 — Incident Analytics

Add a page called `Incident Analytics`.

### Tree map — category breakdown

- Visual: **Treemap**
- Group: `incidents[category]`
- Values: `[Total Incidents]`

### Clustered bar — MTTR by category (top 15)

- Visual: **Clustered bar chart**
- Y-axis: `incidents[category]`
- X-axis: `[Avg MTTR (hrs)]`
- Filter pane → Top N → `[Total Incidents]` → top 15.

### Backlog age distribution

- Create a column on `incidents` in Power Query:
  ```
  Backlog Days = if [sla_status] = "Open" then Duration.Days(DateTime.LocalNow() - [opened_at]) else null
  ```
- Visual: **Clustered column chart**
- X-axis: `Backlog Days` binned 0-7 / 8-30 / 31-90 / 90+
- Y-axis: `[Total Incidents]`

### Repeat incidents table (top 10 by reopen_count)

- Visual: **Table**
- Columns: `number`, `category`, `supplier_name`, `reopen_count`,
  `resolution_hours`
- Filter: `reopen_count > 0`; Top 10 by `reopen_count` desc.

---

## 7. Page 4 — AI Insights Hub

Add a final page called `AI Insights Hub`.

### Banner — prominent disclaimer

- Visual: **Text box**, full width, pale yellow background.
- Text: **"AI-generated content — review before acting. Produced by a
  language model and may contain errors."**

### Monthly summary selector + display

- Slicer (drop-down) on `monthly_summaries[month_name]`.
- **Text box** bound to `monthly_summaries[summary_text]`:
  - Use visual **Multi-row card** OR **Table** with **Word wrap: On** on
    the `summary_text` column and the font reduced to 10 pt.

### Anomaly list with AI explanation

- Create a Power Query **Merge Queries** step:
  - Base: `anomalies`
  - Join: `anomaly_explanations` on `anomaly_id`
  - Add columns: `explanation`, `potential_causes`,
    `suggested_investigation`
- Visual: **Table**
- Columns: `detected_date`, `anomaly_type`, `affected_entity`,
  `metric_value`, `baseline_value`, `severity_score`, `explanation`,
  `potential_causes`, `suggested_investigation`
- Word wrap on the three text columns.

### Slicers

- `anomalies[anomaly_type]`
- `anomalies[affected_entity]`

### Link to Streamlit (optional — or NL Query talking-point placeholder)

Since Streamlit is not part of this build, replace with a **button** that
opens `https://github.com/<you>/siam-intelligence-hub` — talking-point
showing "this dashboard is paired with an LLM app".

---

## 8. Apply the theme (optional but recommended)

**View → Themes → Browse for themes** → paste this JSON into a `.json`
file first, then select it:

```json
{
  "name": "SIAM Slate",
  "dataColors": ["#1F4E79", "#2E75B6", "#9DC3E6", "#F4B183", "#C00000", "#7F7F7F"],
  "background": "#FFFFFF",
  "foreground": "#1F2A44",
  "tableAccent": "#1F4E79"
}
```

This produces a clean blue/grey palette with a red accent for SLA
breaches — the colours the screenshots in the README assume.

---

## 9. Save

**File → Save As** → `powerbi/SIAM_Intelligence_Hub.pbix`.

Commit the file:
```
git add powerbi/SIAM_Intelligence_Hub.pbix
git commit -m "Power BI dashboard: 4 pages, DAX measures, AI Insights Hub"
```

---

## Troubleshooting

**"The column X does not exist"** — you're looking at the wrong table.
Every measure above targets `incidents`. CSVs are for the AI Insights Hub
page only.

**Dates show as text / sort wrongly** — go back to Power Query, select
the column, and change its type to Date/Time. Re-apply.

**ODBC DSN isn't listed** — the driver installed for the wrong
architecture. Install the 64-bit version (`sqliteodbc_w64.exe`) and use
**ODBC Data Sources (64-bit)**.

**Relationships pop up automatically** — Power BI tries to auto-link
tables. For this project there is no relationship between `incidents`
and the CSV tables — leave them unrelated. Slicers on page 4 only drive
the anomaly/summary tables, not `incidents`.

# Phoenix Air Quality Data Pipeline

![CI](../../actions/workflows/ci.yml/badge.svg) ![Daily ETL](../../actions/workflows/daily-etl.yml/badge.svg)

An automated daily ETL pipeline that loads hourly air-pollution data for **6 Phoenix-metro cities**
from a REST API into a **SQLite star schema**, runs **data-quality checks** with a quarantine table,
computes the **U.S. EPA Air Quality Index (AQI)**, and produces **SQL analyses** using window
functions. It runs every morning on **GitHub Actions**, with **14 pytest tests** in CI.

**Stack:** Python · pandas · requests · SQLite / SQL · pytest · GitHub Actions

---

## How it works

```mermaid
flowchart LR
    A[Open-Meteo Air Quality API<br/>hourly PM2.5, PM10, O3, NO2, CO, SO2] -->|extract<br/>retries + backoff| B[Transform<br/>wide JSON to long rows]
    B --> C{Data-quality checks<br/>schema, timestamps, nulls,<br/>range, duplicates}
    C -->|pass| D[(SQLite star schema<br/>idempotent upserts,<br/>one atomic transaction)]
    C -->|fail| Q[(quarantine table)]
    D --> E[Daily EPA AQI<br/>75% completeness rule]
    E --> F[SQL analysis<br/>RANK, LAG, rolling averages]
    F --> R[reports/*.csv + analysis.md]
    D --> L[(etl_run_log)]
```

| Step | What happens | Code |
|---|---|---|
| **Extract** | One REST call per city (Phoenix, Mesa, Chandler, Scottsdale, Tempe, Glendale). Timeouts, 3 retries with exponential backoff; one failing city doesn't stop the others. | `aqp/extract.py` |
| **Transform** | Wide JSON arrays become one row per city × hour × pollutant. Forecast hours after the run time are dropped. | `aqp/quality.py` |
| **Validate** | Schema, timestamp, null, range and duplicate checks. Failing rows go to `quarantine` with a reason. | `aqp/quality.py` |
| **Load** | Idempotent `INSERT … ON CONFLICT DO UPDATE` into the star schema, all inside **one transaction**: a failure rolls everything back. | `aqp/load.py` |
| **AQI** | Daily sub-index per pollutant with EPA breakpoints (2024 PM2.5 update); overall AQI = highest sub-index. | `aqp/aqi.py` |
| **Log** | Every run is recorded in `etl_run_log` (status, row counts, errors), even when it fails. | `aqp/load.py` |
| **Analyze** | SQL with window functions writes CSV + Markdown reports. | `sql/analysis.sql` |

## Star schema

```mermaid
erDiagram
    dim_city ||--o{ fact_air_quality_hourly : ""
    dim_date ||--o{ fact_air_quality_hourly : ""
    dim_pollutant ||--o{ fact_air_quality_hourly : ""
    dim_city ||--o{ fact_daily_pollutant : ""
    dim_date ||--o{ fact_daily_pollutant : ""
    dim_pollutant ||--o{ fact_daily_pollutant : ""
    dim_city ||--o{ fact_daily_aqi : ""
    dim_date ||--o{ fact_daily_aqi : ""
    dim_pollutant ||--o{ fact_daily_aqi : "dominant"
    fact_air_quality_hourly {
        int city_id PK
        int date_key PK
        int hour PK
        int pollutant_id PK
        real value
    }
    fact_daily_pollutant {
        int city_id PK
        int date_key PK
        int pollutant_id PK
        real completeness
        int sub_index
    }
    fact_daily_aqi {
        int city_id PK
        int date_key PK
        int aqi
        text category
        int dominant_pollutant_id FK
    }
```

| Table | Grain / purpose |
|---|---|
| `fact_air_quality_hourly` | city × date × hour × pollutant (µg/m³) |
| `fact_daily_pollutant` | city × date × pollutant: hours reported, completeness, AQI sub-index |
| `fact_daily_aqi` | city × date: overall AQI, category, dominant pollutant |
| `dim_city`, `dim_date`, `dim_pollutant` | dimensions (date has weekday/weekend, month, season) |
| `quarantine` | rows that failed a check, with reason and how many runs saw them |
| `etl_run_log` | one row per run: status, window, rows extracted / loaded / quarantined |
| `vw_daily_aqi` | joined view for analysis |

Full DDL: [`sql/schema.sql`](sql/schema.sql)

## Data quality

| Check | Rule | On failure |
|---|---|---|
| Schema | response has `hourly.time` and all 6 pollutants, arrays of equal length | whole city payload quarantined (`schema`) |
| Timestamp | parses as `YYYY-MM-DDTHH:MM` | row quarantined (`bad_timestamp`) |
| Missing | value is not null | row quarantined (`null_value`) |
| Range | 0 ≤ value ≤ plausibility ceiling per pollutant | row quarantined (`out_of_range`) |
| Duplicates | one row per city / hour / pollutant | extra rows quarantined (`duplicate`) |
| Completeness | a pollutant needs ≥ 75% of hours (18 of 24) for a daily AQI | no sub-index that day; recorded in `fact_daily_pollutant` |

**Idempotent and atomic.** Each daily run reloads the last 3 days, so late or corrected values are
picked up. Natural primary keys + upserts mean a re-run updates rows instead of duplicating them, and
daily AQIs are recomputed from everything in the database. All data writes for a run share one
transaction, so a crash leaves the database unchanged, and the run log records the failure.

## EPA AQI

Computed with the standard piecewise-linear formula and EPA breakpoints, including the **May 2024
PM2.5 update** (Good = 0.0–9.0 µg/m³). API values in µg/m³ are converted to ppm/ppb for gases
(at 25 °C). Averaging per day:

| Pollutant | Daily concentration | AQI unit |
|---|---|---|
| PM2.5, PM10 | 24-hour mean | µg/m³ |
| O3, CO | maximum 8-hour rolling mean | ppm |
| NO2, SO2 | maximum 1-hour value | ppb |

Overall AQI = the highest sub-index; that pollutant is the *dominant pollutant*. Only finished days get an AQI.

## SQL analysis

[`sql/analysis.sql`](sql/analysis.sql) → `reports/analysis.md` and one CSV per query:

- **City rankings** over the last 30 days: `RANK() OVER (ORDER BY AVG(aqi))`
- **Monthly rankings:** `RANK() OVER (PARTITION BY month ORDER BY AVG(aqi) DESC)`
- **Day-over-day change:** `LAG(aqi) OVER (PARTITION BY city ORDER BY date)`
- **7-day rolling average:** `AVG(aqi) OVER (… ROWS BETWEEN 6 PRECEDING AND CURRENT ROW)`
- **Time patterns:** ozone/PM2.5/NO2 by hour of day; weekday vs weekend
- **Dominant pollutant** and **AQI category** share (`SUM(COUNT(*)) OVER (PARTITION BY …)`)
- **Data-quality summary:** quarantine reasons and recent runs

## Run it locally

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

pytest -v                                   # 14 tests, no internet needed
python -m aqp.pipeline                      # load the last 3 days into data/air_quality.db
python -m aqp.pipeline --past-days 92       # or load the last 92 days
python -m aqp.pipeline --start 2025-01-01 --end 2025-06-30   # backfill (data from Aug 2022)
python -m aqp.analysis                      # write reports/
```

Open `data/air_quality.db` with any SQLite viewer (e.g. DB Browser for SQLite, or the VS Code
"SQLite Viewer" extension) to explore the tables.

## Automation (GitHub Actions)

- **`ci.yml`:** runs the test suite on every push and pull request.
- **`daily-etl.yml`:** every day at 6:17 a.m. Phoenix time it runs the tests, the pipeline and the
  analysis, then commits the updated `data/air_quality.db` and `reports/` back to the repo. It can
  also be started by hand from the **Actions** tab (**Run workflow**, with a custom number of days).

If the commit step fails with a permission error, go to **Settings → Actions → General → Workflow
permissions** and select **Read and write permissions**. GitHub pauses scheduled workflows in
repositories with no activity for 60 days; re-enable it from the Actions tab if that happens.

## Tests (14)

| File | What is tested |
|---|---|
| `tests/test_aqi.py` (5) | 2024 PM2.5 breakpoints, µg/m³ → ppm conversion for 8-hour ozone, category boundaries, overall AQI / dominant pollutant, capping above the table |
| `tests/test_quality.py` (4) | schema rejection, null and out-of-range quarantine, duplicate handling, 75% completeness rule |
| `tests/test_pipeline.py` (5) | star schema + daily AQI end to end, idempotent re-runs, rollback + failure logging, incomplete days and partial runs, analysis queries |

The tests use a fake API with responses in the Open-Meteo format, so they run offline in CI.

## Project structure

```
air-quality-pipeline/
├── aqp/
│   ├── config.py       cities, pollutants, API + data-quality settings
│   ├── extract.py      REST API client (retries, backoff)
│   ├── quality.py      transform + data-quality checks
│   ├── aqi.py          EPA AQI breakpoints and daily averaging
│   ├── load.py         SQLite star schema, upserts, daily AQI, run log
│   ├── pipeline.py     orchestration + CLI
│   └── analysis.py     runs sql/analysis.sql, writes reports
├── sql/
│   ├── schema.sql      star schema DDL + view
│   └── analysis.sql    window-function analysis queries
├── tests/              14 pytest tests + API fixture
├── data/               air_quality.db (created and updated by the pipeline)
├── reports/            analysis.md + CSVs (updated daily)
└── .github/workflows/  ci.yml, daily-etl.yml
```

## Limitations

- **Model estimates, not monitor readings.** Open-Meteo serves CAMS atmospheric-model data at about
  0.4° (~45 km) resolution. Phoenix-metro cities are close together, so several may fall in the same
  grid cell and get nearly identical values; `dim_city.grid_latitude/grid_longitude` records the cell
  used. City rankings reflect model differences, not neighborhood-level measurements. The EPA
  AirNow API (free key) provides official monitor data and would be a natural next step.
- **Not an official AQI.** EPA "NowCast" and monitor-based reporting differ from this daily
  calculation. 8-hour windows stay within the calendar day, and 8-hour ozone above 0.200 ppm is capped
  at 300 instead of using the 1-hour ozone table.
- **SQLite in git** is fine for a portfolio-sized dataset (a few MB per year). A larger deployment
  would move to PostgreSQL.

## Data source and attribution

Air-quality data: [Open-Meteo Air Quality API](https://open-meteo.com/en/docs/air-quality-api), based on
**CAMS (Copernicus Atmosphere Monitoring Service)** forecasts. Free for non-commercial use. AQI
breakpoints: U.S. EPA, 40 CFR Part 58 Appendix G and the 2024 Technical Assistance Document.

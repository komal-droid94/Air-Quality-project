"""Load: SQLite star schema, idempotent upserts, daily AQI and run logging.

Idempotency: every fact table has a natural primary key and is written with
`INSERT ... ON CONFLICT DO UPDATE`, so re-running the same window updates rows instead
of duplicating them. All data writes for one run happen in a single transaction
(see pipeline.py), so a failure leaves the database exactly as it was.
"""
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd

from . import aqi, config, quality

SEASONS = {12: "Winter", 1: "Winter", 2: "Winter", 3: "Spring", 4: "Spring", 5: "Spring",
           6: "Summer", 7: "Summer", 8: "Summer", 9: "Fall", 10: "Fall", 11: "Fall"}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(db_path) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Create tables (if missing) and seed the city and pollutant dimensions."""
    conn.executescript(config.SCHEMA_SQL.read_text(encoding="utf-8"))
    with conn:
        conn.executemany(
            """INSERT INTO dim_city (city_id, city_name, county, state, latitude, longitude)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(city_id) DO UPDATE SET city_name = excluded.city_name,
                   latitude = excluded.latitude, longitude = excluded.longitude""",
            [(i + 1, c["city_name"], config.COUNTY, config.STATE, c["latitude"], c["longitude"])
             for i, c in enumerate(config.CITIES)])
        conn.executemany(
            """INSERT INTO dim_pollutant (pollutant_id, code, name, unit, aqi_averaging, aqi_unit)
               VALUES (?, ?, ?, 'µg/m³', ?, ?)
               ON CONFLICT(pollutant_id) DO UPDATE SET name = excluded.name,
                   aqi_averaging = excluded.aqi_averaging, aqi_unit = excluded.aqi_unit""",
            [(i + 1, code, m["name"], m["aqi_averaging"], m["aqi_unit"])
             for i, (code, m) in enumerate(config.POLLUTANTS.items())])


def id_maps(conn):
    cities = dict(conn.execute("SELECT city_name, city_id FROM dim_city"))
    pollutants = dict(conn.execute("SELECT code, pollutant_id FROM dim_pollutant"))
    return cities, pollutants


# --------------------------------------------------------------------------- run log
def start_run(conn, mode, window_start, window_end, cities_requested) -> int:
    with conn:  # committed on its own so a failed run is still recorded
        cur = conn.execute(
            """INSERT INTO etl_run_log (started_at, status, mode, window_start, window_end,
                                        cities_requested) VALUES (?, 'running', ?, ?, ?, ?)""",
            (utc_now(), mode, window_start, window_end, cities_requested))
    return cur.lastrowid


def finish_run(conn, run_id, status, error=None, **counts) -> None:
    sets = ", ".join(f"{k} = :{k}" for k in counts)
    with conn:
        conn.execute(
            f"""UPDATE etl_run_log SET finished_at = :finished_at, status = :status,
                    error_message = :error {', ' + sets if sets else ''} WHERE run_id = :run_id""",
            dict(finished_at=utc_now(), status=status, error=error, run_id=run_id, **counts))


# --------------------------------------------------------------------------- loaders
def upsert_dates(conn, date_keys) -> None:
    rows = []
    for dk in sorted(set(int(d) for d in date_keys)):
        d = datetime.strptime(str(dk), "%Y%m%d").date()
        rows.append((dk, d.isoformat(), d.year, (d.month - 1) // 3 + 1, d.month,
                     d.strftime("%B"), d.day, d.weekday(), d.strftime("%A"),
                     int(d.weekday() >= 5), SEASONS[d.month]))
    conn.executemany(
        """INSERT INTO dim_date VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(date_key) DO NOTHING""", rows)


def update_grid_points(conn, grid_points: dict) -> None:
    conn.executemany("UPDATE dim_city SET grid_latitude = ?, grid_longitude = ? WHERE city_name = ?",
                     [(lat, lon, name) for name, (lat, lon) in grid_points.items()])


def upsert_hourly(conn, clean: pd.DataFrame, run_id: int) -> int:
    if clean.empty:
        return 0
    cities, pollutants = id_maps(conn)
    loaded_at = utc_now()
    rows = [(cities[r.city_name], int(r.date_key), int(r.hour), pollutants[r.pollutant],
             float(r.value), run_id, loaded_at)
            for r in clean.itertuples(index=False)]
    conn.executemany(
        """INSERT INTO fact_air_quality_hourly
               (city_id, date_key, hour, pollutant_id, value, run_id, loaded_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(city_id, date_key, hour, pollutant_id) DO UPDATE SET
               value = excluded.value, run_id = excluded.run_id, loaded_at = excluded.loaded_at""",
        rows)
    return len(rows)


def upsert_quarantine(conn, quarantine: pd.DataFrame, run_id: int) -> int:
    if quarantine.empty:
        return 0
    rows = [(r.city_name or "", r.ts_local or "", r.pollutant_code or "", r.raw_value,
             r.reason, r.detail, run_id, run_id)
            for r in quarantine.itertuples(index=False)]
    conn.executemany(
        """INSERT INTO quarantine (city_name, ts_local, pollutant_code, raw_value, reason, detail,
                                   first_run_id, last_run_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(city_name, ts_local, pollutant_code, reason) DO UPDATE SET
               raw_value = excluded.raw_value, detail = excluded.detail,
               last_run_id = excluded.last_run_id, times_seen = times_seen + 1""",
        rows)
    return len(rows)


def recompute_daily(conn, city_date_pairs, run_id: int, today: date) -> int:
    """Rebuild daily pollutant sub-indices and overall AQI for the given (city_id, date_key)
    pairs from ALL hourly rows in the database. Only finished days (before `today`)."""
    today_key = int(today.strftime("%Y%m%d"))
    pairs = sorted({(c, d) for c, d in city_date_pairs if d < today_key})
    if not pairs:
        return 0
    code_by_id = {v: k for k, v in id_maps(conn)[1].items()}
    id_by_code = {k: v for v, k in code_by_id.items()}
    n_aqi = 0
    for city_id, date_key in pairs:
        hourly = pd.read_sql_query(
            """SELECT pollutant_id, hour, value FROM fact_air_quality_hourly
               WHERE city_id = ? AND date_key = ?""", conn, params=(city_id, date_key))
        sub_indices = {}
        for pollutant_id, g in hourly.groupby("pollutant_id"):
            code = code_by_id[pollutant_id]
            n = int(g["hour"].nunique())
            complete = quality.is_complete(n)
            conc = aqi.daily_concentration(code, g.set_index("hour")["value"])
            idx = aqi.sub_index(code, conc) if complete else None
            sub_indices[code] = idx
            conn.execute(
                """INSERT INTO fact_daily_pollutant (city_id, date_key, pollutant_id, hours_reported,
                       completeness, is_complete, daily_mean, aqi_concentration, sub_index, run_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(city_id, date_key, pollutant_id) DO UPDATE SET
                       hours_reported = excluded.hours_reported, completeness = excluded.completeness,
                       is_complete = excluded.is_complete, daily_mean = excluded.daily_mean,
                       aqi_concentration = excluded.aqi_concentration,
                       sub_index = excluded.sub_index, run_id = excluded.run_id""",
                (city_id, date_key, int(pollutant_id), n, quality.completeness(n), int(complete),
                 float(g["value"].mean()), float(conc), idx, run_id))
        value, cat, dominant = aqi.daily_aqi(sub_indices)
        if value is None:   # no pollutant met the completeness threshold: no AQI that day
            conn.execute("DELETE FROM fact_daily_aqi WHERE city_id = ? AND date_key = ?",
                         (city_id, date_key))
            continue
        conn.execute(
            """INSERT INTO fact_daily_aqi (city_id, date_key, aqi, category, dominant_pollutant_id,
                                           pollutants_used, run_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(city_id, date_key) DO UPDATE SET aqi = excluded.aqi,
                   category = excluded.category, dominant_pollutant_id = excluded.dominant_pollutant_id,
                   pollutants_used = excluded.pollutants_used, run_id = excluded.run_id""",
            (city_id, date_key, value, cat, id_by_code[dominant],
             sum(v is not None for v in sub_indices.values()), run_id))
        n_aqi += 1
    return n_aqi

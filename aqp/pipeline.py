"""Run the ETL pipeline.

    python -m aqp.pipeline                          # daily run: last 3 days (overlapping window)
    python -m aqp.pipeline --past-days 30           # bigger rolling window (max 92)
    python -m aqp.pipeline --start 2025-01-01 --end 2025-03-31   # backfill a date range

Exit code 0 = success (or partial: some cities failed), 1 = failed (nothing written).
"""
import argparse
import logging
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from . import config, extract, load, quality

log = logging.getLogger("aqp")


def phoenix_now() -> datetime:
    return datetime.now(ZoneInfo(config.TIMEZONE)).replace(tzinfo=None)


def date_chunks(start: str, end: str, days: int = 31):
    """Split a backfill window into API-friendly chunks."""
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    if e < s:
        raise ValueError("--end is before --start")
    while s <= e:
        chunk_end = min(s + timedelta(days=days - 1), e)
        yield s.isoformat(), chunk_end.isoformat()
        s = chunk_end + timedelta(days=1)


def run_pipeline(db_path=config.DB_PATH, past_days: int | None = None, start: str | None = None,
                 end: str | None = None, fetch=extract.fetch_city, now: datetime | None = None,
                 cities=None) -> dict:
    cities = cities or config.CITIES
    now = now or phoenix_now()
    backfill = bool(start and end)
    windows = list(date_chunks(start, end)) if backfill else [(None, None)]
    if backfill:
        window_start, window_end = start, end
    else:
        pdays = past_days or config.DEFAULT_PAST_DAYS
        window_start = (now.date() - timedelta(days=pdays)).isoformat()
        window_end = now.date().isoformat()

    conn = load.connect(db_path)
    load.init_db(conn)
    run_id = load.start_run(conn, "backfill" if backfill else "daily",
                            window_start, window_end, len(cities))
    log.info("run %d started (%s to %s, %d cities)", run_id, window_start, window_end, len(cities))

    counts = dict(rows_extracted=0, rows_loaded=0, rows_quarantined=0, daily_aqi_rows=0,
                  cities_succeeded=0)
    try:
        # ---------------- extract + transform (no database writes yet)
        frames, schema_failures, grid_points, failed = [], [], {}, []
        for city in cities:
            city_ok = True
            for w_start, w_end in windows:
                try:
                    payload = fetch(city, past_days=past_days, start=w_start, end=w_end)
                    frames.append(quality.to_long(city["city_name"], payload))
                    if "latitude" in payload and "longitude" in payload:
                        grid_points[city["city_name"]] = (payload["latitude"], payload["longitude"])
                except quality.SchemaError as e:
                    log.error("schema check failed for %s: %s", city["city_name"], e)
                    schema_failures.append(quality.schema_quarantine_row(city["city_name"], e))
                    city_ok = False
                except extract.ExtractError as e:
                    log.error("extract failed: %s", e)
                    failed.append(str(e))
                    city_ok = False
            counts["cities_succeeded"] += int(city_ok)

        if not frames and not schema_failures:
            raise extract.ExtractError("no city could be extracted: " + "; ".join(failed))

        raw = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=quality.LONG_COLUMNS)
        counts["rows_extracted"] = len(raw)
        clean, quarantine = quality.validate(raw, now_local=pd.Timestamp(now))
        if schema_failures:
            quarantine = pd.concat([quarantine, pd.DataFrame(schema_failures)], ignore_index=True)

        # ---------------- load: ONE atomic transaction
        with conn:
            load.upsert_dates(conn, clean["date_key"].unique() if not clean.empty else [])
            load.update_grid_points(conn, grid_points)
            counts["rows_loaded"] = load.upsert_hourly(conn, clean, run_id)
            counts["rows_quarantined"] = load.upsert_quarantine(conn, quarantine, run_id)
            city_ids, _ = load.id_maps(conn)
            pairs = {(city_ids[c], int(d)) for c, d in
                     clean[["city_name", "date_key"]].drop_duplicates().itertuples(index=False)}
            counts["daily_aqi_rows"] = load.recompute_daily(conn, pairs, run_id, today=now.date())

        status = "success" if counts["cities_succeeded"] == len(cities) else "partial"
        load.finish_run(conn, run_id, status, error="; ".join(failed) or None, **counts)
        log.info("run %d %s: %s", run_id, status, counts)
        return dict(run_id=run_id, status=status, **counts)
    except Exception as e:
        # the `with conn` block has already rolled back any partial writes
        load.finish_run(conn, run_id, "failed", error=f"{type(e).__name__}: {e}"[:1000], **counts)
        log.exception("run %d failed", run_id)
        raise
    finally:
        conn.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(config.DB_PATH), help="SQLite database path")
    ap.add_argument("--past-days", type=int, default=config.DEFAULT_PAST_DAYS,
                    help="rolling window size in days (1-92)")
    ap.add_argument("--start", help="backfill start date YYYY-MM-DD (data from Aug 2022)")
    ap.add_argument("--end", help="backfill end date YYYY-MM-DD")
    args = ap.parse_args(argv)
    if bool(args.start) != bool(args.end):
        ap.error("--start and --end must be used together")
    if not 1 <= args.past_days <= 92:
        ap.error("--past-days must be between 1 and 92")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        result = run_pipeline(args.db, past_days=args.past_days, start=args.start, end=args.end)
    except Exception:
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())

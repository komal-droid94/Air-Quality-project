"""End-to-end pipeline runs against a fake API: star schema, idempotency, atomicity, logging."""
import sqlite3

import pytest

from aqp import analysis, load, pipeline
from tests.conftest import fake_fetch_factory


def count(db, table):
    with sqlite3.connect(db) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_run_builds_star_schema_and_daily_aqi(db_path, now):
    result = pipeline.run_pipeline(db_path, fetch=fake_fetch_factory(), now=now)
    assert result["status"] == "success"
    assert count(db_path, "dim_city") == 6
    assert count(db_path, "dim_pollutant") == 6
    assert count(db_path, "dim_date") == 3
    # June 1-2: 24 h each; June 3 only up to 12:00 (later hours are forecasts and are dropped)
    assert count(db_path, "fact_air_quality_hourly") == 6 * 6 * (24 + 24 + 13)
    # only finished days get an AQI: 6 cities x 2 days
    assert count(db_path, "fact_daily_aqi") == 12
    with sqlite3.connect(db_path) as conn:
        cat, dom = conn.execute("SELECT category, dominant_pollutant FROM vw_daily_aqi LIMIT 1").fetchone()
    assert cat in {"Good", "Moderate"} and dom in {"ozone", "pm2_5", "pm10"}


def test_rerun_is_idempotent(db_path, now):
    fetch = fake_fetch_factory()
    pipeline.run_pipeline(db_path, fetch=fetch, now=now)
    before = {t: count(db_path, t) for t in
              ["fact_air_quality_hourly", "fact_daily_pollutant", "fact_daily_aqi", "dim_date"]}
    pipeline.run_pipeline(db_path, fetch=fetch, now=now)
    after = {t: count(db_path, t) for t in before}
    assert after == before                       # no duplicates from the overlapping window
    assert count(db_path, "etl_run_log") == 2


def test_failed_load_rolls_back_and_is_logged(db_path, now, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("simulated crash during load")
    monkeypatch.setattr(load, "recompute_daily", boom)   # fails AFTER hourly rows were inserted
    with pytest.raises(RuntimeError):
        pipeline.run_pipeline(db_path, fetch=fake_fetch_factory(), now=now)
    assert count(db_path, "fact_air_quality_hourly") == 0    # the whole transaction rolled back
    with sqlite3.connect(db_path) as conn:
        status, error = conn.execute("SELECT status, error_message FROM etl_run_log").fetchone()
    assert status == "failed" and "simulated crash" in error


def test_incomplete_days_and_bad_payloads_are_handled(db_path, now):
    def tweak(city, payload):
        if city["city_name"] == "Tempe":         # 8 missing hours on June 1 -> 16/24 = 67%
            for p in payload["hourly"]:
                if p != "time":
                    payload["hourly"][p][0:8] = [None] * 8
        if city["city_name"] == "Mesa":          # malformed response
            del payload["hourly"]["ozone"]
    result = pipeline.run_pipeline(db_path, fetch=fake_fetch_factory(tweak=tweak), now=now)
    assert result["status"] == "partial" and result["cities_succeeded"] == 5
    with sqlite3.connect(db_path) as conn:
        tempe_days = [r[0] for r in conn.execute(
            "SELECT full_date FROM vw_daily_aqi WHERE city_name = 'Tempe' ORDER BY full_date")]
        reasons = dict(conn.execute("SELECT reason, COUNT(*) FROM quarantine GROUP BY reason"))
        complete = conn.execute(
            """SELECT is_complete FROM fact_daily_pollutant f JOIN dim_city c USING (city_id)
               WHERE c.city_name = 'Tempe' AND f.date_key = 20250601 LIMIT 1""").fetchone()[0]
    assert tempe_days == ["2025-06-02"]          # June 1 failed the 75% completeness check
    assert complete == 0
    assert reasons["schema"] == 1 and reasons["null_value"] == 8 * 6


def test_analysis_queries_run_on_loaded_data(db_path, now):
    pipeline.run_pipeline(db_path, fetch=fake_fetch_factory(days=10),
                          now=now.replace(day=11))
    with sqlite3.connect(db_path) as conn:
        results = analysis.run_all(conn)
    assert set(results) >= {"city_rankings", "day_over_day_change", "rolling_7day_aqi",
                            "hourly_pattern", "data_quality_summary"}
    rankings = results["city_rankings"]
    assert len(rankings) == 6 and rankings["rank_cleanest"].min() == 1
    rolling = results["rolling_7day_aqi"]
    assert rolling["days_in_window"].max() == 7
    assert results["day_over_day_change"]["prev_day_aqi"].notna().any()
    hourly = results["hourly_pattern"]
    assert hourly.loc[hourly["avg_ozone"].idxmax(), "hour"] in range(11, 16)   # afternoon peak

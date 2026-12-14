-- Phoenix Air Quality star schema (SQLite)
--
--             dim_city        dim_date        dim_pollutant
--                 \               |               /
--          fact_air_quality_hourly  (grain: city x date x hour x pollutant)
--          fact_daily_pollutant     (grain: city x date x pollutant)  -> AQI sub-indices
--          fact_daily_aqi           (grain: city x date)              -> overall daily AQI
--
-- Operational tables: quarantine (rows that failed data-quality checks), etl_run_log.

PRAGMA foreign_keys = ON;

-- ------------------------------------------------------------------ dimensions
CREATE TABLE IF NOT EXISTS dim_city (
    city_id         INTEGER PRIMARY KEY,
    city_name       TEXT    NOT NULL UNIQUE,
    county          TEXT    NOT NULL,
    state           TEXT    NOT NULL,
    latitude        REAL    NOT NULL,
    longitude       REAL    NOT NULL,
    grid_latitude   REAL,               -- model grid cell the API actually used
    grid_longitude  REAL
);

CREATE TABLE IF NOT EXISTS dim_pollutant (
    pollutant_id    INTEGER PRIMARY KEY,
    code            TEXT    NOT NULL UNIQUE,   -- API variable name, e.g. pm2_5
    name            TEXT    NOT NULL,
    unit            TEXT    NOT NULL,          -- unit of stored hourly values
    aqi_averaging   TEXT    NOT NULL,
    aqi_unit        TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_date (
    date_key        INTEGER PRIMARY KEY,       -- YYYYMMDD
    full_date       TEXT    NOT NULL UNIQUE,   -- YYYY-MM-DD
    year            INTEGER NOT NULL,
    quarter         INTEGER NOT NULL,
    month           INTEGER NOT NULL,
    month_name      TEXT    NOT NULL,
    day             INTEGER NOT NULL,
    day_of_week     INTEGER NOT NULL,          -- 0 = Monday
    day_name        TEXT    NOT NULL,
    is_weekend      INTEGER NOT NULL CHECK (is_weekend IN (0, 1)),
    season          TEXT    NOT NULL
);

-- ------------------------------------------------------------------ facts
CREATE TABLE IF NOT EXISTS fact_air_quality_hourly (
    city_id         INTEGER NOT NULL REFERENCES dim_city(city_id),
    date_key        INTEGER NOT NULL REFERENCES dim_date(date_key),
    hour            INTEGER NOT NULL CHECK (hour BETWEEN 0 AND 23),
    pollutant_id    INTEGER NOT NULL REFERENCES dim_pollutant(pollutant_id),
    value           REAL    NOT NULL CHECK (value >= 0),   -- µg/m³
    run_id          INTEGER NOT NULL,
    loaded_at       TEXT    NOT NULL,
    PRIMARY KEY (city_id, date_key, hour, pollutant_id)
);

CREATE TABLE IF NOT EXISTS fact_daily_pollutant (
    city_id             INTEGER NOT NULL REFERENCES dim_city(city_id),
    date_key            INTEGER NOT NULL REFERENCES dim_date(date_key),
    pollutant_id        INTEGER NOT NULL REFERENCES dim_pollutant(pollutant_id),
    hours_reported      INTEGER NOT NULL,
    completeness        REAL    NOT NULL,
    is_complete         INTEGER NOT NULL CHECK (is_complete IN (0, 1)),
    daily_mean          REAL,          -- µg/m³
    aqi_concentration   REAL,          -- EPA averaging + units (see dim_pollutant)
    sub_index           INTEGER,       -- NULL when the day is incomplete
    run_id              INTEGER NOT NULL,
    PRIMARY KEY (city_id, date_key, pollutant_id)
);

CREATE TABLE IF NOT EXISTS fact_daily_aqi (
    city_id                 INTEGER NOT NULL REFERENCES dim_city(city_id),
    date_key                INTEGER NOT NULL REFERENCES dim_date(date_key),
    aqi                     INTEGER NOT NULL,
    category                TEXT    NOT NULL,
    dominant_pollutant_id   INTEGER NOT NULL REFERENCES dim_pollutant(pollutant_id),
    pollutants_used         INTEGER NOT NULL,
    run_id                  INTEGER NOT NULL,
    PRIMARY KEY (city_id, date_key)
);

-- ------------------------------------------------------------------ operations
CREATE TABLE IF NOT EXISTS quarantine (
    quarantine_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    city_name       TEXT    NOT NULL DEFAULT '',
    ts_local        TEXT    NOT NULL DEFAULT '',
    pollutant_code  TEXT    NOT NULL DEFAULT '',
    raw_value       TEXT,
    reason          TEXT    NOT NULL,   -- schema | null_value | out_of_range | duplicate | bad_timestamp
    detail          TEXT,
    first_run_id    INTEGER NOT NULL,
    last_run_id     INTEGER NOT NULL,
    times_seen      INTEGER NOT NULL DEFAULT 1,
    UNIQUE (city_name, ts_local, pollutant_code, reason)
);

CREATE TABLE IF NOT EXISTS etl_run_log (
    run_id              INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at          TEXT    NOT NULL,
    finished_at         TEXT,
    status              TEXT    NOT NULL CHECK (status IN ('running', 'success', 'partial', 'failed')),
    mode                TEXT    NOT NULL,
    window_start        TEXT,
    window_end          TEXT,
    cities_requested    INTEGER,
    cities_succeeded    INTEGER,
    rows_extracted      INTEGER DEFAULT 0,
    rows_loaded         INTEGER DEFAULT 0,
    rows_quarantined    INTEGER DEFAULT 0,
    daily_aqi_rows      INTEGER DEFAULT 0,
    error_message       TEXT
);

CREATE INDEX IF NOT EXISTS ix_hourly_date     ON fact_air_quality_hourly (date_key);
CREATE INDEX IF NOT EXISTS ix_daily_aqi_date  ON fact_daily_aqi (date_key);
CREATE INDEX IF NOT EXISTS ix_quarantine_run  ON quarantine (last_run_id);

-- Convenience view for analysis and dashboards
CREATE VIEW IF NOT EXISTS vw_daily_aqi AS
SELECT d.full_date, d.year, d.month, d.day_name, d.is_weekend, d.season,
       c.city_name, a.aqi, a.category, p.code AS dominant_pollutant, a.pollutants_used
FROM fact_daily_aqi a
JOIN dim_city c      ON c.city_id = a.city_id
JOIN dim_date d      ON d.date_key = a.date_key
JOIN dim_pollutant p ON p.pollutant_id = a.dominant_pollutant_id;

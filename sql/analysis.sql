-- Analysis queries. Each query starts with a "-- name:" line; aqp/analysis.py runs them all
-- and writes reports/<name>.csv plus reports/analysis.md.
-- Requires SQLite 3.25+ (window functions).

-- name: city_rankings
-- Average daily AQI per city over the most recent 30 days of data, ranked cleanest first.
WITH recent AS (
    SELECT * FROM vw_daily_aqi
    WHERE full_date > (SELECT date(MAX(full_date), '-30 days') FROM vw_daily_aqi)
)
SELECT city_name,
       ROUND(AVG(aqi), 1)                                   AS avg_aqi,
       MAX(aqi)                                             AS worst_aqi,
       SUM(aqi > 100)                                       AS days_over_100,
       COUNT(*)                                             AS days,
       RANK() OVER (ORDER BY AVG(aqi) ASC)                  AS rank_cleanest
FROM recent
GROUP BY city_name
ORDER BY rank_cleanest;

-- name: monthly_city_rankings
-- Rank cities within each month (1 = worst air that month).
SELECT strftime('%Y-%m', full_date)                          AS month,
       city_name,
       ROUND(AVG(aqi), 1)                                    AS avg_aqi,
       RANK() OVER (PARTITION BY strftime('%Y-%m', full_date)
                    ORDER BY AVG(aqi) DESC)                  AS rank_worst
FROM vw_daily_aqi
GROUP BY month, city_name
ORDER BY month, rank_worst;

-- name: day_over_day_change
-- Change in AQI from the previous day, per city (LAG), latest 14 days.
SELECT full_date, city_name, aqi,
       LAG(aqi) OVER (PARTITION BY city_name ORDER BY full_date)        AS prev_day_aqi,
       aqi - LAG(aqi) OVER (PARTITION BY city_name ORDER BY full_date)  AS change
FROM vw_daily_aqi
WHERE full_date > (SELECT date(MAX(full_date), '-15 days') FROM vw_daily_aqi)
ORDER BY city_name, full_date;

-- name: rolling_7day_aqi
-- 7-day rolling average AQI per city (window frame of 7 rows = 7 days).
SELECT full_date, city_name, aqi,
       ROUND(AVG(aqi) OVER (PARTITION BY city_name ORDER BY full_date
                            ROWS BETWEEN 6 PRECEDING AND CURRENT ROW), 1) AS rolling_7d_avg,
       COUNT(*)  OVER (PARTITION BY city_name ORDER BY full_date
                       ROWS BETWEEN 6 PRECEDING AND CURRENT ROW)          AS days_in_window
FROM vw_daily_aqi
ORDER BY city_name, full_date;

-- name: hourly_pattern
-- Time-of-day pattern: average PM2.5 and ozone by hour across all cities (µg/m³).
SELECT h.hour,
       ROUND(AVG(CASE WHEN p.code = 'pm2_5' THEN h.value END), 2) AS avg_pm2_5,
       ROUND(AVG(CASE WHEN p.code = 'ozone' THEN h.value END), 2) AS avg_ozone,
       ROUND(AVG(CASE WHEN p.code = 'nitrogen_dioxide' THEN h.value END), 2) AS avg_no2
FROM fact_air_quality_hourly h
JOIN dim_pollutant p ON p.pollutant_id = h.pollutant_id
GROUP BY h.hour
ORDER BY h.hour;

-- name: weekday_vs_weekend
SELECT CASE is_weekend WHEN 1 THEN 'Weekend' ELSE 'Weekday' END AS day_type,
       city_name,
       ROUND(AVG(aqi), 1) AS avg_aqi,
       COUNT(*)           AS days
FROM vw_daily_aqi
GROUP BY day_type, city_name
ORDER BY city_name, day_type;

-- name: dominant_pollutant
-- Which pollutant drives the AQI most often, per city.
SELECT city_name, dominant_pollutant,
       COUNT(*) AS days,
       ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (PARTITION BY city_name), 1) AS pct_of_days
FROM vw_daily_aqi
GROUP BY city_name, dominant_pollutant
ORDER BY city_name, days DESC;

-- name: category_distribution
SELECT category, COUNT(*) AS city_days,
       ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 1) AS pct
FROM vw_daily_aqi
GROUP BY category
ORDER BY MIN(aqi);

-- name: data_quality_summary
-- Rows quarantined by reason, and the last 10 pipeline runs.
SELECT 'quarantine' AS section, reason AS item, COUNT(*) AS n, MAX(last_run_id) AS last_run
FROM quarantine GROUP BY reason
UNION ALL
SELECT 'run', status || ' (' || mode || ') ' || started_at, rows_loaded, run_id
FROM (SELECT * FROM etl_run_log ORDER BY run_id DESC LIMIT 10);

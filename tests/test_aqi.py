"""EPA AQI calculation."""
import pandas as pd

from aqp import aqi


def test_pm25_sub_index_uses_2024_breakpoints():
    assert aqi.sub_index("pm2_5", 9.0) == 50        # top of "Good" since May 2024
    assert aqi.sub_index("pm2_5", 9.1) == 51
    assert aqi.sub_index("pm2_5", 35.4) == 100
    assert aqi.sub_index("pm2_5", 12.0) == 56        # was 50 under the old table
    assert aqi.sub_index("pm2_5", 55.45) == 150      # truncated to 55.4 before lookup


def test_ozone_converted_from_ugm3_to_ppm_8hour():
    # 0.070 ppm = 0.070 * 1000 * 48.00 / 24.45 ≈ 137.4 µg/m³ for 8+ hours -> AQI 100
    ug = 0.070 * 1000 * 48.00 / 24.45
    hourly = pd.Series([ug] * 24, index=range(24))
    conc = aqi.daily_concentration("ozone", hourly)
    assert abs(conc - 0.070) < 1e-9
    assert aqi.sub_index("ozone", conc) == 100


def test_category_boundaries():
    assert aqi.category(0) == "Good"
    assert aqi.category(50) == "Good"
    assert aqi.category(51) == "Moderate"
    assert aqi.category(101) == "Unhealthy for Sensitive Groups"
    assert aqi.category(151) == "Unhealthy"
    assert aqi.category(201) == "Very Unhealthy"
    assert aqi.category(301) == "Hazardous"


def test_daily_aqi_is_max_sub_index_and_names_dominant_pollutant():
    value, cat, dominant = aqi.daily_aqi({"pm2_5": 40, "ozone": 112, "pm10": None})
    assert (value, cat, dominant) == (112, "Unhealthy for Sensitive Groups", "ozone")
    assert aqi.daily_aqi({"pm2_5": None}) == (None, None, None)


def test_concentration_above_table_is_capped():
    assert aqi.sub_index("pm2_5", 900.0) == 500
    assert aqi.sub_index("ozone", 0.250) == 300      # 8-hour O3 table stops at 300
    assert aqi.sub_index("pm10", -5) == 0            # negatives never produce a negative AQI

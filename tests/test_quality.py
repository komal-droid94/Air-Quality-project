"""Schema, range, duplicate and completeness checks."""
import pandas as pd
import pytest

from aqp import quality


def test_schema_check_rejects_malformed_payloads(sample_response):
    quality.check_schema(sample_response)                      # valid payload passes
    with pytest.raises(quality.SchemaError, match="no 'hourly'"):
        quality.check_schema({"error": True, "reason": "Invalid coordinates"})
    broken = {"hourly": dict(sample_response["hourly"])}
    del broken["hourly"]["ozone"]
    with pytest.raises(quality.SchemaError, match="missing hourly fields: ozone"):
        quality.check_schema(broken)
    broken = {"hourly": dict(sample_response["hourly"])}
    broken["hourly"]["pm10"] = broken["hourly"]["pm10"][:-1]
    with pytest.raises(quality.SchemaError, match="different lengths"):
        quality.check_schema(broken)


def test_null_and_out_of_range_values_are_quarantined(sample_response):
    long = quality.to_long("Phoenix", sample_response)
    clean, quarantine = quality.validate(long)
    reasons = quarantine.set_index(["pollutant_code", "ts_local"])["reason"].to_dict()
    assert reasons[("pm2_5", "2025-06-01T05:00")] == "null_value"
    assert reasons[("pm10", "2025-06-01T06:00")] == "out_of_range"
    assert len(clean) + len(quarantine) == len(long)
    assert (clean["value"] >= 0).all()


def test_duplicates_are_quarantined_and_first_row_kept():
    df = pd.DataFrame({"city_name": ["Mesa"] * 3,
                       "ts_local": ["2025-06-01T10:00", "2025-06-01T10:00", "2025-06-01T11:00"],
                       "pollutant": ["pm2_5"] * 3, "value": [7.0, 99.0, 8.0]})
    clean, quarantine = quality.validate(df)
    assert list(clean["value"]) == [7.0, 8.0]
    assert list(quarantine["reason"]) == ["duplicate"]


def test_completeness_requires_75_percent_of_hours():
    assert quality.is_complete(18)          # 18 / 24 = 75%
    assert not quality.is_complete(17)      # 70.8%
    assert quality.completeness(12) == 0.5

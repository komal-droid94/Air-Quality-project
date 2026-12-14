"""Transform + data-quality checks.

Checks, in order:
  1. schema        - the payload has an `hourly` block with `time` and every pollutant,
                     all arrays the same length (whole city payload rejected otherwise)
  2. bad_timestamp - timestamps must parse as YYYY-MM-DDTHH:MM
  3. null_value    - the API returned no value for that hour
  4. out_of_range  - negative, or above a plausibility ceiling (config.POLLUTANTS max_valid)
  5. duplicate     - the same city / hour / pollutant appears more than once (first kept)
  6. completeness  - applied later, per day: a pollutant needs >= 75% of hours for an AQI

Rows failing 1-5 go to the `quarantine` table with the reason instead of being loaded.
"""
import pandas as pd

from . import config

LONG_COLUMNS = ["city_name", "ts_local", "pollutant", "value"]
QUARANTINE_COLUMNS = ["city_name", "ts_local", "pollutant_code", "raw_value", "reason", "detail"]


class SchemaError(ValueError):
    pass


def check_schema(payload: dict) -> None:
    if not isinstance(payload, dict) or not isinstance(payload.get("hourly"), dict):
        raise SchemaError("response has no 'hourly' object")
    hourly = payload["hourly"]
    missing = [k for k in ["time", *config.POLLUTANT_ORDER] if k not in hourly]
    if missing:
        raise SchemaError(f"missing hourly fields: {', '.join(missing)}")
    lengths = {k: len(hourly[k]) for k in ["time", *config.POLLUTANT_ORDER]}
    if len(set(lengths.values())) != 1:
        raise SchemaError(f"hourly arrays have different lengths: {lengths}")


def to_long(city_name: str, payload: dict) -> pd.DataFrame:
    """Wide API arrays -> one row per city / hour / pollutant."""
    check_schema(payload)
    hourly = payload["hourly"]
    wide = pd.DataFrame({"ts_local": hourly["time"],
                         **{p: hourly[p] for p in config.POLLUTANT_ORDER}})
    long = wide.melt(id_vars="ts_local", var_name="pollutant", value_name="value")
    long.insert(0, "city_name", city_name)
    return long[LONG_COLUMNS]


def schema_quarantine_row(city_name: str, error: Exception) -> dict:
    return dict(city_name=city_name, ts_local="", pollutant_code="", raw_value=None,
                reason="schema", detail=str(error)[:500])


def validate(df: pd.DataFrame, now_local: pd.Timestamp | None = None):
    """Returns (clean_df, quarantine_df). clean_df gains date_key, hour, ts columns."""
    df = df.copy()
    df["ts"] = pd.to_datetime(df["ts_local"], format="%Y-%m-%dT%H:%M", errors="coerce")
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    df["reason"] = None

    def flag(mask, reason):
        df.loc[mask & df["reason"].isna(), "reason"] = reason

    flag(df["ts"].isna(), "bad_timestamp")
    flag(df["value"].isna(), "null_value")
    ceiling = df["pollutant"].map(lambda p: config.POLLUTANTS[p]["max_valid"])
    flag((df["value"] < 0) | (df["value"] > ceiling), "out_of_range")
    dup = df.duplicated(subset=["city_name", "ts", "pollutant"], keep="first") & df["ts"].notna()
    flag(dup, "duplicate")

    # forecast hours (after the run time) are not observations: drop silently, don't quarantine
    if now_local is not None:
        future = df["ts"] > now_local
        df = df[~(future & df["reason"].isna())]

    bad = df[df["reason"].notna()]
    quarantine = pd.DataFrame({
        "city_name": bad["city_name"], "ts_local": bad["ts_local"].astype(str),
        "pollutant_code": bad["pollutant"], "raw_value": bad["value"].astype(str),
        "reason": bad["reason"], "detail": None,
    }, columns=QUARANTINE_COLUMNS)

    clean = df[df["reason"].isna()].drop(columns="reason").copy()
    clean["date_key"] = clean["ts"].dt.strftime("%Y%m%d").astype(int)
    clean["hour"] = clean["ts"].dt.hour.astype(int)
    return clean.reset_index(drop=True), quarantine.reset_index(drop=True)


def completeness(hours_reported: int) -> float:
    return hours_reported / config.HOURS_PER_DAY


def is_complete(hours_reported: int) -> bool:
    return completeness(hours_reported) >= config.COMPLETENESS_THRESHOLD

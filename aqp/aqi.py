"""U.S. EPA Air Quality Index (AQI).

Breakpoints follow 40 CFR Part 58 Appendix G and the May 2024 EPA Technical Assistance
Document, including the 2024 PM2.5 update (Good = 0.0-9.0 µg/m³; one Hazardous band
225.5+).

    AQI = (I_hi - I_lo) / (C_hi - C_lo) * (C - C_lo) + I_lo      (rounded to an integer)

Averaging used for a calendar day:
    PM2.5, PM10 : 24-hour mean
    O3, CO      : maximum 8-hour rolling mean within the day
    NO2, SO2    : maximum 1-hour value

Simplifications (documented in the README): 8-hour windows do not reach into the previous
day, and O3 above the 8-hour table (> 0.200 ppm) is capped at AQI 300 instead of switching
to the 1-hour ozone table.
"""
import math

import pandas as pd

from . import config

# Molar volume at 25 °C and 1 atm (L/mol): ppb = µg/m³ * 24.45 / molecular weight
MOLAR_VOLUME = 24.45

# (C_lo, C_hi, I_lo, I_hi) in the pollutant's AQI unit
BREAKPOINTS = {
    "pm2_5": [(0.0, 9.0, 0, 50), (9.1, 35.4, 51, 100), (35.5, 55.4, 101, 150),
              (55.5, 125.4, 151, 200), (125.5, 225.4, 201, 300), (225.5, 325.4, 301, 500)],
    "pm10": [(0, 54, 0, 50), (55, 154, 51, 100), (155, 254, 101, 150),
             (255, 354, 151, 200), (355, 424, 201, 300), (425, 604, 301, 500)],
    "ozone": [(0.000, 0.054, 0, 50), (0.055, 0.070, 51, 100), (0.071, 0.085, 101, 150),
              (0.086, 0.105, 151, 200), (0.106, 0.200, 201, 300)],
    "carbon_monoxide": [(0.0, 4.4, 0, 50), (4.5, 9.4, 51, 100), (9.5, 12.4, 101, 150),
                        (12.5, 15.4, 151, 200), (15.5, 30.4, 201, 300), (30.5, 50.4, 301, 500)],
    "sulphur_dioxide": [(0, 35, 0, 50), (36, 75, 51, 100), (76, 185, 101, 150),
                        (186, 304, 151, 200), (305, 604, 201, 300), (605, 1004, 301, 500)],
    "nitrogen_dioxide": [(0, 53, 0, 50), (54, 100, 51, 100), (101, 360, 101, 150),
                         (361, 649, 151, 200), (650, 1249, 201, 300), (1250, 2049, 301, 500)],
}

# EPA truncation rules (decimal places kept before looking up the breakpoint)
TRUNCATE_DECIMALS = {"pm2_5": 1, "pm10": 0, "ozone": 3, "carbon_monoxide": 1,
                     "sulphur_dioxide": 0, "nitrogen_dioxide": 0}

CATEGORIES = [(50, "Good"), (100, "Moderate"), (150, "Unhealthy for Sensitive Groups"),
              (200, "Unhealthy"), (300, "Very Unhealthy"), (10**9, "Hazardous")]


def to_aqi_units(pollutant: str, ug_m3: float) -> float:
    """Convert µg/m³ (API unit) to the unit used by the AQI table."""
    unit = config.POLLUTANTS[pollutant]["aqi_unit"]
    if unit == "µg/m³":
        return ug_m3
    ppb = ug_m3 * MOLAR_VOLUME / config.POLLUTANTS[pollutant]["mol_weight"]
    return ppb / 1000.0 if unit == "ppm" else ppb


def truncate(pollutant: str, value: float) -> float:
    factor = 10 ** TRUNCATE_DECIMALS[pollutant]
    return math.floor(value * factor + 1e-9) / factor


def sub_index(pollutant: str, concentration: float) -> int:
    """AQI sub-index for a concentration already in AQI units and averaging."""
    c = truncate(pollutant, max(concentration, 0.0))
    table = BREAKPOINTS[pollutant]
    for c_lo, c_hi, i_lo, i_hi in table:
        if c <= c_hi:
            c = max(c, c_lo)  # values between bands (e.g. 9.05 after truncation) map to the upper band
            return int(round((i_hi - i_lo) / (c_hi - c_lo) * (c - c_lo) + i_lo))
    return table[-1][3]       # above the table: cap at the top index


def category(aqi: int) -> str:
    for upper, name in CATEGORIES:
        if aqi <= upper:
            return name
    return "Hazardous"


def daily_concentration(pollutant: str, hourly_ug_m3: pd.Series) -> float:
    """Daily value in AQI units from one day's hourly µg/m³ values (indexed by hour)."""
    s = hourly_ug_m3.sort_index().astype(float)
    averaging = config.POLLUTANTS[pollutant]["aqi_averaging"]
    if averaging == "24-hour mean":
        ug = s.mean()
    elif averaging == "max 8-hour mean":
        # reindex to 0..23 so gaps count as missing; a window needs >= 6 of 8 hours (75%)
        full = s.reindex(range(config.HOURS_PER_DAY))
        ug = full.rolling(8, min_periods=6).mean().max()
        if pd.isna(ug):
            ug = s.mean()     # too sparse for any 8-hour window: fall back to the daily mean
    else:  # max 1-hour
        ug = s.max()
    return to_aqi_units(pollutant, float(ug))


def daily_aqi(sub_indices: dict) -> tuple:
    """Overall AQI = highest sub-index. Returns (aqi, category, dominant_pollutant)."""
    valid = {p: v for p, v in sub_indices.items() if v is not None}
    if not valid:
        return None, None, None
    dominant = max(valid, key=valid.get)
    aqi = valid[dominant]
    return aqi, category(aqi), dominant

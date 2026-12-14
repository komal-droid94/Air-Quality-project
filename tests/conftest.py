"""Shared test fixtures. Tests never call the real API: a fake fetch function returns
payloads shaped like Open-Meteo responses (see fixtures/sample_response.json)."""
import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from aqp import config

FIXTURES = Path(__file__).parent / "fixtures"


def make_payload(start="2025-06-01", days=3, base=None, city=None):
    """Synthetic Open-Meteo-style payload: `days` x 24 hourly values per pollutant."""
    base = base or {"pm2_5": 8.0, "pm10": 30.0, "nitrogen_dioxide": 20.0,
                    "carbon_monoxide": 250.0, "sulphur_dioxide": 3.0}
    d0 = date.fromisoformat(start)
    times, hourly = [], {p: [] for p in config.POLLUTANT_ORDER}
    for d in range(days):
        for h in range(24):
            times.append(f"{d0 + timedelta(days=d)}T{h:02d}:00")
            for p in config.POLLUTANT_ORDER:
                if p == "ozone":   # afternoon ozone peak, like real Phoenix days
                    hourly[p].append(round(60 + 50 * math.sin(math.pi * max(0, h - 6) / 14) * (6 <= h <= 20), 1))
                else:
                    hourly[p].append(base[p])
    lat = city["latitude"] if city else 33.4
    lon = city["longitude"] if city else -112.0
    return {"latitude": round(lat, 1), "longitude": round(lon, 1), "timezone": config.TIMEZONE,
            "hourly_units": {"time": "iso8601", **{p: "μg/m³" for p in config.POLLUTANT_ORDER}},
            "hourly": {"time": times, **hourly}}


def fake_fetch_factory(start="2025-06-01", days=3, tweak=None):
    """Returns a function with the same signature as aqp.extract.fetch_city."""
    def fetch(city, past_days=None, start_date=None, end=None, **kwargs):
        payload = make_payload(start, days, city=city)
        if tweak:
            tweak(city, payload)
        return payload

    def wrapper(city, past_days=None, start=None, end=None, **kwargs):
        return fetch(city, past_days, start, end)
    return wrapper


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "test.db"


@pytest.fixture
def now():
    # 2025-06-03 at noon: June 1 and 2 are complete days, June 3 is still in progress
    return datetime(2025, 6, 3, 12, 0)


@pytest.fixture
def sample_response():
    return json.loads((FIXTURES / "sample_response.json").read_text(encoding="utf-8"))

"""Extract: hourly pollutant data from the Open-Meteo Air Quality REST API."""
import logging
import time

import requests

from . import config

log = logging.getLogger(__name__)


class ExtractError(RuntimeError):
    pass


def build_params(city: dict, past_days: int | None = None, start: str | None = None,
                 end: str | None = None) -> dict:
    params = {
        "latitude": city["latitude"],
        "longitude": city["longitude"],
        "hourly": ",".join(config.POLLUTANT_ORDER),
        "timezone": config.TIMEZONE,
        "domains": "cams_global",
    }
    if start and end:                      # backfill a fixed window
        params.update(start_date=start, end_date=end)
    else:                                  # rolling window ending today
        params.update(past_days=past_days or config.DEFAULT_PAST_DAYS, forecast_days=1)
    return params


def fetch_city(city: dict, past_days: int | None = None, start: str | None = None,
               end: str | None = None, session: requests.Session | None = None) -> dict:
    """GET one city's data with retries and exponential backoff. Returns the parsed JSON."""
    session = session or requests.Session()
    params = build_params(city, past_days, start, end)
    last_error = None
    for attempt in range(1, config.MAX_RETRIES + 1):
        try:
            resp = session.get(config.API_URL, params=params, timeout=config.REQUEST_TIMEOUT)
            if resp.status_code == 200:
                return resp.json()
            # 4xx (bad request) won't fix itself; 429/5xx may
            last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
            if 400 <= resp.status_code < 500 and resp.status_code != 429:
                break
        except (requests.RequestException, ValueError) as e:
            last_error = f"{type(e).__name__}: {e}"
        if attempt < config.MAX_RETRIES:
            wait = 2 ** attempt
            log.warning("%s attempt %d failed (%s); retrying in %ds",
                        city["city_name"], attempt, last_error, wait)
            time.sleep(wait)
    raise ExtractError(f"{city['city_name']}: {last_error}")

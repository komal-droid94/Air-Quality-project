"""Pipeline configuration: cities, pollutants, API and data-quality settings."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "air_quality.db"
SCHEMA_SQL = ROOT / "sql" / "schema.sql"
ANALYSIS_SQL = ROOT / "sql" / "analysis.sql"
REPORTS_DIR = ROOT / "reports"

# Open-Meteo Air Quality API (CAMS model data). Free, no API key for non-commercial use.
API_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
TIMEZONE = "America/Phoenix"          # Arizona does not observe daylight saving time
REQUEST_TIMEOUT = 30                  # seconds
MAX_RETRIES = 3

# Six Phoenix-metro cities (Maricopa County).
CITIES = [
    {"city_name": "Phoenix",    "latitude": 33.4484, "longitude": -112.0740},
    {"city_name": "Mesa",       "latitude": 33.4152, "longitude": -111.8315},
    {"city_name": "Chandler",   "latitude": 33.3062, "longitude": -111.8413},
    {"city_name": "Scottsdale", "latitude": 33.4942, "longitude": -111.9261},
    {"city_name": "Tempe",      "latitude": 33.4255, "longitude": -111.9400},
    {"city_name": "Glendale",   "latitude": 33.5387, "longitude": -112.1860},
]
COUNTY, STATE = "Maricopa", "AZ"

# Pollutants: API variable name -> metadata. All API values arrive in µg/m³.
# max_valid is a plausibility ceiling for the range check (far above any real Phoenix value).
# aqi_* describe how the EPA AQI is computed for that pollutant.
POLLUTANTS = {
    "pm2_5":            {"name": "Fine particulate matter (PM2.5)", "max_valid": 1000,
                         "aqi_averaging": "24-hour mean",       "aqi_unit": "µg/m³", "mol_weight": None},
    "pm10":             {"name": "Coarse particulate matter (PM10)", "max_valid": 3000,
                         "aqi_averaging": "24-hour mean",       "aqi_unit": "µg/m³", "mol_weight": None},
    "ozone":            {"name": "Ozone (O3)",                 "max_valid": 1500,
                         "aqi_averaging": "max 8-hour mean",    "aqi_unit": "ppm",   "mol_weight": 48.00},
    "nitrogen_dioxide": {"name": "Nitrogen dioxide (NO2)",     "max_valid": 2000,
                         "aqi_averaging": "max 1-hour",         "aqi_unit": "ppb",   "mol_weight": 46.01},
    "carbon_monoxide":  {"name": "Carbon monoxide (CO)",       "max_valid": 60000,
                         "aqi_averaging": "max 8-hour mean",    "aqi_unit": "ppm",   "mol_weight": 28.01},
    "sulphur_dioxide":  {"name": "Sulfur dioxide (SO2)",       "max_valid": 3000,
                         "aqi_averaging": "max 1-hour",         "aqi_unit": "ppb",   "mol_weight": 64.07},
}
POLLUTANT_ORDER = list(POLLUTANTS)    # pollutant_id = position + 1

# Data quality
COMPLETENESS_THRESHOLD = 0.75         # a day needs >= 75% of hours (18 of 24) to get an AQI
HOURS_PER_DAY = 24
DEFAULT_PAST_DAYS = 3                 # overlap with earlier runs so late/corrected data is re-loaded

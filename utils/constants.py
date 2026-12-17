"""
utils/constants.py
==================
Single source of truth for project-wide constants.

Import these wherever you need them rather than redefining locally.
"""
import re as _re

# ---------------------------------------------------------------------------
# Battery column detection
# ---------------------------------------------------------------------------
# Matches any column name that relates to battery or voltage monitoring.
# Patterns covered:
#   batt*  → batt, BATT, Battery, BattA, Batt1, v_batt, …
#   bat\d  → Bat1, Bat2, Bat3, bat1, BAT1, …
#   bat_   → bat_a, bat_voltage, …
#   volt*  → Volt, voltage, VOLTAGE, …
_BATTERY_COL_RE = _re.compile(r'batt|bat\d|bat[_]|volt', _re.IGNORECASE)


def is_battery_column(col_name: str) -> bool:
    """Return True if *col_name* looks like a battery or voltage column."""
    return bool(_BATTERY_COL_RE.search(str(col_name)))

# ---------------------------------------------------------------------------
# Position (latitude / longitude) column detection
# ---------------------------------------------------------------------------
# Header names come from the email parser's header mapping (lookup JSON).
# Covered (any case, optional GPS_ prefix, optional _deg/_dd/_dec suffix, optional digit):
#   Lat, LAT, lat, Latitude, GPS_Lat, lat_deg, Lat1 ...
#   Lon, Long, Lng, Longitude, GPS_Lon, lon_dd, Lon1 ...
#   X / Y only as a last resort (and only when the values are degrees).
_LAT_COL_RE = _re.compile(r'^(gps[_ -]?)?lat(itude)?([_ -]?(deg|degrees|dd|dec|n))?\d?$', _re.IGNORECASE)
_LON_COL_RE = _re.compile(r'^(gps[_ -]?)?(lon|long|lng|longitude)([_ -]?(deg|degrees|dd|dec|e))?\d?$',
                          _re.IGNORECASE)


def is_lat_column(col_name: str) -> bool:
    return bool(_LAT_COL_RE.match(str(col_name).strip()))


def is_lon_column(col_name: str) -> bool:
    return bool(_LON_COL_RE.match(str(col_name).strip()))


def find_latlon_columns(cols) -> tuple | None:
    """(lat_col, lon_col) for a table's columns, or None. Prefers Lat/Lon names over X/Y."""
    cols = [str(c) for c in cols]
    lat = next((c for c in cols if is_lat_column(c)), None)
    lon = next((c for c in cols if is_lon_column(c)), None)
    if lat and lon:
        return lat, lon
    low = {c.strip().lower(): c for c in cols}
    if "y" in low and "x" in low:
        return low["y"], low["x"]
    return None

# ---------------------------------------------------------------------------
# Internal SQLite tables (not projects)
# ---------------------------------------------------------------------------
# Written by the email parser for de-duplication; never shown as a project.
INTERNAL_TABLES = frozenset({"_dedupe_index"})


def is_project_table(name: str) -> bool:
    """True for a table that holds buoy data (not SQLite's or the parser's own tables)."""
    return not str(name).startswith("sqlite_") and str(name) not in INTERNAL_TABLES

# ---------------------------------------------------------------------------
# Sentinel / bad-data values
# ---------------------------------------------------------------------------
# Instrument fill values that indicate missing or invalid readings.
SENTINEL_VALUES = {0, 0.0, 9999, 9999.0, -9999, -9999.0}

# ---------------------------------------------------------------------------
# Outlook / email
# ---------------------------------------------------------------------------
OUTLOOK_ACCOUNT_DISPLAY_NAME = "Metocean Configuration"

# ---------------------------------------------------------------------------
# Coordinate validity bounds
# ---------------------------------------------------------------------------
LAT_MIN, LAT_MAX = -90.0, 90.0
LON_MIN, LON_MAX = -180.0, 180.0

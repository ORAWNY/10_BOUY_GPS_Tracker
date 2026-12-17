"""
utils/geo_utils.py
==================
Geospatial helper functions — no GUI dependencies.

Previously haversine_m() and the lat/lon cleaning helpers were copy-pasted
into alerts.py, distance_alert.py, and several chart files.  They now live
here as the single authoritative implementation.
"""
from __future__ import annotations

import math
import re

import numpy as np
import pandas as pd

from utils.constants import SENTINEL_VALUES, LAT_MAX, LON_MAX


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return the great-circle distance in metres between two WGS-84 points."""
    R = 6_371_000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi    = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * R * math.atan2(math.sqrt(a), math.sqrt(1 - a))


_HEMI_RE = re.compile(r"^\s*([NSEW])?\s*([-+]?\d+(?:\.\d+)?)\s*([NSEW])?\s*$", re.IGNORECASE)


def _to_number(s: pd.Series) -> pd.Series:
    """Numbers, also from text such as '52.77N', 'W 3.8', '5246.1195,N'. S and W give negative values."""
    num = pd.to_numeric(s, errors="coerce")
    if num.notna().all() or s.dtype != object:
        return num.astype("float64")
    txt = s.astype(str).str.replace(",", " ", regex=False)
    m = txt.str.extract(_HEMI_RE)
    val = pd.to_numeric(m[1], errors="coerce")
    hemi = m[0].where(m[0].notna(), m[2]).astype("string").str.upper()
    val = val.where(~hemi.isin(["S", "W"]), -val.abs())
    return num.fillna(val).astype("float64")


def _nmea_to_degrees(v: pd.Series) -> pd.Series:
    """NMEA ddmm.mmmm / dddmm.mmmm -> decimal degrees (e.g. 5246.1195 -> 52.76866)."""
    a = v.abs()
    deg = np.floor(a / 100.0)
    minutes = a - deg * 100.0
    out = np.sign(v) * (deg + minutes / 60.0)
    return out.where(minutes < 60.0)


def _clean(s: pd.Series, limit: float, nmea: bool | None) -> pd.Series:
    s = _to_number(pd.Series(s))
    s = s.mask(s.isin(SENTINEL_VALUES))
    out_of_range = s.abs() > limit
    if nmea is None:  # decide per value
        s = s.where(~out_of_range, _nmea_to_degrees(s))
    elif nmea:
        s = _nmea_to_degrees(s)
    return s.where((s >= -limit) & (s <= limit))


def clean_latlon(lat: pd.Series, lon: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Clean a latitude/longitude PAIR of columns to decimal degrees.

    When most latitudes are above 90 the pair is NMEA (ddmm.mmmm / dddmm.mmmm), and the
    longitudes are converted too even when they are below 180 (e.g. 00349.50 = 3 deg 49.50').
    """
    lat_n = _to_number(pd.Series(lat))
    lat_n = lat_n.mask(lat_n.isin(SENTINEL_VALUES))
    valid = lat_n.dropna()
    nmea = bool(len(valid)) and float((valid.abs() > LAT_MAX).mean()) > 0.5
    if nmea:
        return _clean(lat, LAT_MAX, True), _clean(lon, LON_MAX, True)
    return _clean(lat, LAT_MAX, False), _clean(lon, LON_MAX, False)

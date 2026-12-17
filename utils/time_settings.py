# utils/time_settings.py
from __future__ import annotations
from dataclasses import dataclass
from typing import Optional
import pandas as pd
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# ---- global config ----
@dataclass
class TimeConfig:
    tz_name: str = "Europe/Dublin"  # Irish time with DST
    dayfirst: bool = True           # dd/mm/yyyy → True
    assume_naive_is_local: bool = True  # treat naive datetimes as Irish time

_cfg = TimeConfig()

def get_config() -> TimeConfig:
    return _cfg

def set_config(tz_name: Optional[str] = None,
               dayfirst: Optional[bool] = None,
               assume_naive_is_local: Optional[bool] = None):
    global _cfg
    if tz_name:  _cfg.tz_name = tz_name
    if dayfirst is not None: _cfg.dayfirst = bool(dayfirst)
    if assume_naive_is_local is not None: _cfg.assume_naive_is_local = bool(assume_naive_is_local)

def local_zone() -> ZoneInfo:
    try:
        return ZoneInfo(_cfg.tz_name)
    except Exception:
        return ZoneInfo("Europe/Dublin")

def offset_label() -> str:
    z = local_zone()
    off = datetime.now(z).utcoffset() or timedelta(0)
    total = int(off.total_seconds())
    sign = '+' if total >= 0 else '-'
    total = abs(total)
    hh, rem = divmod(total, 3600)
    mm = rem // 60
    return f"UTC{sign}{hh:02d}:{mm:02d}"


# ---- parsing helpers ----
# utils/time_settings.py
def _parse_mixed(s: pd.Series) -> pd.Series:
    try:
        return pd.to_datetime(s, errors="coerce", utc=False, dayfirst=_cfg.dayfirst, format="mixed")
    except TypeError:
        # pandas < 2.0 doesn't support format="mixed"
        return pd.to_datetime(s, errors="coerce", utc=False, dayfirst=_cfg.dayfirst)


def parse_series_to_local_naive(s: pd.Series) -> pd.Series:
    """Parse to tz-naive local datetimes.

    Fast path: the parser stores ``received_time`` as ISO text (YYYY-MM-DD HH:MM:SS), which
    is parsed vectorised in one call. Only values that are not ISO fall back to the slow
    per-value "mixed" parse (dd/mm/yyyy etc.), so ``dayfirst`` can never swap the day and
    month of an ISO date.
    """
    tz = local_zone()
    s = pd.Series(s)
    dt = None
    if s.dtype == object or pd.api.types.is_string_dtype(s):
        try:
            iso = pd.to_datetime(s, errors="coerce", format="ISO8601")
            todo = iso.isna() & s.notna() & (s.astype(str).str.strip() != "")
            if not todo.any():
                dt = iso
            elif getattr(iso.dt, "tz", None) is None and todo.sum() < len(s):
                rest = _parse_mixed(s[todo])
                if getattr(rest.dt, "tz", None) is None:
                    iso = iso.copy()
                    iso[todo] = rest
                    dt = iso
        except (ValueError, TypeError):
            dt = None
    if dt is None:
        dt = _parse_mixed(s)

    # If dtype is tz-aware, convert whole series to local and drop tzinfo.
    try:
        if getattr(dt.dt, "tz", None) is not None:
            try:
                dt = dt.dt.tz_convert(tz).dt.tz_localize(None)
            except Exception:
                dt = dt.dt.tz_localize(None)
    except Exception:
        # If dt isn't datetime-like, just return it
        pass
    return dt


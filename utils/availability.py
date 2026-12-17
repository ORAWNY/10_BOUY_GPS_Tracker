"""
utils/availability.py
=====================
Data availability: how much of the expected data actually arrived.

    availability % = readings received / readings expected

- **Expected interval**: the user's setting for the table (project_context), else
  auto-detected as the median gap between readings, snapped to a round value
  (1, 2, 5, 10, 15, 20, 30 min, 1, 2, 3, 4, 6, 12, 24 h).
- **Window**: from the first reading ("since parsing began") or the chosen start,
  whichever is later, up to now or the chosen end, whichever is earlier. Time before
  the first reading never counts as missing.
- **Received**: readings in the window, counting at most one per expected interval
  (a reading closer than half an interval to the previous counted one is a duplicate
  / re-send and does not count twice). Email arrival jitter therefore does not push
  the figure above 100 %.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np
import pandas as pd

from utils import project_context

NICE_MINUTES = [1, 2, 5, 10, 15, 20, 30, 60, 120, 180, 240, 360, 720, 1440]


@dataclass
class Availability:
    pct: float
    received: int
    expected: int
    interval_s: float
    interval_source: str      # "auto" | "set"
    start: pd.Timestamp
    end: pd.Timestamp
    ignored: int = 0                    # stray readings before the deployment start (not counted)
    ignored_until: Optional[pd.Timestamp] = None

    def text(self) -> str:
        return f"{self.pct:.0f}%"

    def tooltip(self) -> str:
        src = "set by user" if self.interval_source == "set" else "auto-detected"
        tip = (f"{self.received:,} of {self.expected:,} expected readings "
               f"(one every {fmt_interval(self.interval_s)}, {src})\n"
               f"{self.start:%Y-%m-%d %H:%M} → {self.end:%Y-%m-%d %H:%M}")
        if self.ignored:
            tip += (f"\nIgnoring {self.ignored} stray early reading{'s' if self.ignored != 1 else ''} "
                    f"(last {self.ignored_until:%Y-%m-%d}) separated from the data by "
                    f"{STRAY_GAP_DAYS:.0f}+ days")
        return tip


def fmt_interval(seconds: Optional[float]) -> str:
    if not seconds:
        return "—"
    m = float(seconds) / 60.0
    if m < 1:
        return f"{seconds:.0f} s"
    if m < 60:
        return f"{m:.0f} min" if abs(m - round(m)) < 0.05 else f"{m:.1f} min"
    h = m / 60.0
    return f"{h:.0f} h" if abs(h - round(h)) < 0.05 else f"{h:.1f} h"


# Traffic light for availability (used everywhere availability is shown)
GREEN_MIN_PCT = 85.0
AMBER_MIN_PCT = 75.0


def level_for_pct(pct: Optional[float]) -> str:
    """'green' >= 85 %, 'amber' >= 75 %, else 'red' ('unknown' without data)."""
    if pct is None:
        return "unknown"
    if pct >= GREEN_MIN_PCT:
        return "green"
    if pct >= AMBER_MIN_PCT:
        return "amber"
    return "red"


LEVEL_FILL = {"green": "#2f9e44", "amber": "#f59f00", "red": "#e03131", "unknown": "#868e96"}
LEVEL_TEXT = {"green": "#ffffff", "amber": "#111827", "red": "#ffffff", "unknown": "#ffffff"}


def _sorted_times(ts) -> np.ndarray:
    if isinstance(ts, np.ndarray) and ts.dtype == np.dtype("datetime64[ns]"):
        t = ts[~np.isnat(ts)]
        return t if t.size < 2 or bool((t[1:] >= t[:-1]).all()) else np.sort(t)
    s = pd.to_datetime(pd.Series(ts), errors="coerce").dropna()
    if s.empty:
        return np.array([], dtype="datetime64[ns]")
    try:
        if getattr(s.dt, "tz", None) is not None:
            s = s.dt.tz_localize(None)
    except Exception:
        pass
    return np.sort(s.to_numpy(dtype="datetime64[ns]"))


def infer_interval_s(ts) -> Optional[float]:
    """Median gap between readings (ignoring re-sends < 5 s apart), snapped to a round value."""
    t = _sorted_times(ts)
    if t.size < 3:
        return None
    gaps = np.diff(t).astype("timedelta64[ms]").astype(np.float64) / 1000.0
    gaps = gaps[gaps >= 5.0]
    if gaps.size < 2:
        return None
    med_min = float(np.median(gaps)) / 60.0
    best = min(NICE_MINUTES, key=lambda n: abs(np.log(med_min / n)))
    if abs(np.log(med_min / best)) <= np.log(1.25):
        return best * 60.0
    return max(60.0, round(med_min) * 60.0)


def interval_for(table: str, ts) -> tuple[Optional[float], str]:
    """(seconds, 'set'|'auto') for a table: the user's setting, else auto-detected."""
    ov = project_context.interval_override_min(table)
    if ov:
        return ov * 60.0, "set"
    return infer_interval_s(ts), "auto"


# A tiny cluster of readings at the very start, cut off from the rest by a long gap (e.g. one old test
# email from months before the deployment), is not part of the deployment: availability starts after it.
STRAY_GAP_DAYS = 30.0
STRAY_MAX_FRACTION = 0.01     # at most 1 % of the readings …
STRAY_MIN_ALLOWED = 3         # … but always allow a few


def deployment_start(ts) -> Tuple[int, Optional[pd.Timestamp]]:
    """(index of the first reading that counts, timestamp of the last ignored reading or None).

    Repeatedly drops a leading cluster when the gap after it is >= STRAY_GAP_DAYS and it holds at most
    max(STRAY_MIN_ALLOWED, 1 %) of the readings. Gaps later in the data are never skipped (they are outages)."""
    t = _sorted_times(ts)
    n = int(t.size)
    if n < 2:
        return 0, None
    limit = max(STRAY_MIN_ALLOWED, int(n * STRAY_MAX_FRACTION))
    gap_ns = np.int64(STRAY_GAP_DAYS * 86400 * 1e9)
    big = np.flatnonzero(np.diff(t.astype("datetime64[ns]").astype(np.int64)) >= gap_ns) + 1
    first = 0
    for i in big:                       # i = index of the first reading after a long gap
        if i > limit:
            break
        first = int(i)
    return first, (pd.Timestamp(t[first - 1]) if first else None)


def _count_distinct_slots(t: np.ndarray, interval_s: float) -> int:
    """Greedy count: a reading counts when >= half an interval after the last counted one."""
    if t.size == 0:
        return 0
    half = int(interval_s * 5e8)                       # half an interval in ns
    vals = t.astype("datetime64[ns]").astype(np.int64)
    # Fast path: no two readings closer than half an interval -> every reading counts
    if vals.size < 2 or int(np.diff(vals).min()) >= half:
        return int(vals.size)
    n = 1
    last = vals[0]
    for x in vals[1:].tolist():
        if x - last >= half:
            n += 1
            last = x
    return n


def compute(ts, *, start=None, end=None, interval_s: Optional[float] = None,
            interval_source: str = "auto", now=None) -> Optional[Availability]:
    """Availability of the readings *ts* (local naive datetimes) between start and end."""
    t = _sorted_times(ts)
    if t.size == 0:
        return None
    if not interval_s:
        interval_s = infer_interval_s(t)
        interval_source = "auto"
    if not interval_s:
        return None

    k, stray_last = deployment_start(t)
    first = pd.Timestamp(t[k])
    now = pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz=_local_zone()).tz_localize(None)
    s = max(pd.Timestamp(start), first) if start is not None else first
    # the stray readings only matter (and are reported) when the window reaches back to them
    ignored = k if (k and (start is None or pd.Timestamp(start) <= stray_last)) else 0
    e = min(pd.Timestamp(end), now) if end is not None else now
    if e < s:
        return Availability(0.0, 0, 0, interval_s, interval_source, s, e, ignored, stray_last if ignored else None)

    win = t[(t >= np.datetime64(s)) & (t <= np.datetime64(e))]
    received = _count_distinct_slots(win, interval_s)
    expected = int((e - s).total_seconds() // interval_s) + 1
    received = min(received, expected)
    pct = 100.0 * received / expected if expected else 0.0
    return Availability(pct, received, expected, float(interval_s), interval_source, s, e,
                        ignored, stray_last if ignored else None)


def daily_detail(ts, *, start=None, end=None, interval_s: Optional[float] = None, now=None) -> pd.DataFrame:
    """Per calendar day (index = day): received, expected and pct; partial first/last days pro-rated."""
    cols = ["received", "expected", "pct"]
    t = _sorted_times(ts)
    if t.size == 0:
        return pd.DataFrame(columns=cols, dtype=float)
    interval_s = interval_s or infer_interval_s(t)
    if not interval_s:
        return pd.DataFrame(columns=cols, dtype=float)
    now = pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz=_local_zone()).tz_localize(None)
    first = pd.Timestamp(t[deployment_start(t)[0]])
    s = max(pd.Timestamp(start), first) if start is not None else first
    e = min(pd.Timestamp(end), now) if end is not None else now
    if e < s:
        return pd.DataFrame(columns=cols, dtype=float)
    rows = {}
    day = s.normalize()
    while day <= e:
        ds = max(day, s)
        de = min(day + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1), e)
        lo = int(np.searchsorted(t, np.datetime64(ds), side="left"))     # t is sorted
        hi = int(np.searchsorted(t, np.datetime64(de), side="right"))
        exp = int((de - ds).total_seconds() // interval_s) + 1
        rec = min(_count_distinct_slots(t[lo:hi], interval_s), exp)
        rows[day] = (rec, exp, 100.0 * rec / exp if exp else np.nan)
        day += pd.Timedelta(days=1)
    return pd.DataFrame.from_dict(rows, orient="index", columns=cols)


def daily(ts, *, start=None, end=None, interval_s: Optional[float] = None, now=None) -> pd.Series:
    """Availability % per calendar day (index = day), partial first/last days pro-rated."""
    d = daily_detail(ts, start=start, end=end, interval_s=interval_s, now=now)
    return d["pct"].astype(float) if not d.empty else pd.Series(dtype=float)


def _local_zone():
    try:
        from utils.time_settings import local_zone
        return local_zone()
    except Exception:
        return None

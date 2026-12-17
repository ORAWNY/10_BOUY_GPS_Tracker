"""Availability ignores a tiny cluster of stray readings at the very start (e.g. one old test email
months before the deployment), but still counts real outages.
Usage (repo root):  dev_tools/test_availability_stray.py [<db copy> [<pre-change availability.py>]]"""
import os, sys, sqlite3, importlib.util
sys.path.insert(0, os.getcwd())
import numpy as np, pandas as pd
from utils import availability as av

fails = []
def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else "")); cond or fails.append(name)

def regular(start, days, iv_min=15, keep=1.0, seed=0):
    t = pd.date_range(start, pd.Timestamp(start) + pd.Timedelta(days=days), freq=f"{iv_min}min")
    rng = np.random.default_rng(seed)
    return t[rng.random(len(t)) < keep]

now = pd.Timestamp("2026-12-17 09:00")
deploy = regular("2026-11-19 18:45", 27.5, keep=0.98)

# 1. one stray reading 4 months earlier (the SEAI_L8 case)
ts = pd.DatetimeIndex([pd.Timestamp("2026-07-17 22:34")]).append(deploy)
a = av.compute(ts, interval_s=900, now=now)
check("single stray ignored: ~98 % not ~18 %", 96 <= a.pct <= 100 and a.ignored == 1 and a.start == deploy[0], f"{a.pct:.1f}%")
check("tooltip says what was ignored", "Ignoring 1 stray early reading" in a.tooltip() and "2026-07-17" in a.tooltip())
d = av.daily_detail(ts, interval_s=900, now=now)
check("daily chart 'All' starts at the deployment", d.index[0] == deploy[0].normalize() and len(d) == 29, (d.index[0], len(d)))

# 2. two separate stray clusters
ts2 = pd.DatetimeIndex(["2026-03-01", "2026-03-01 00:15", "2026-06-10"]).append(deploy)
a2 = av.compute(ts2, interval_s=900, now=now)
check("two stray clusters ignored", a2.ignored == 3 and a2.start == deploy[0], a2.ignored)

# 3. a big early block (an earlier deployment, > 1 %) is NOT skipped
early = regular("2026-08-01", 10, keep=1.0)
ts3 = early.append(deploy)
a3 = av.compute(ts3, interval_s=900, now=now)
check("earlier deployment kept (gap counts)", a3.ignored == 0 and a3.start == early[0] and a3.pct < 50, f"{a3.pct:.1f}%")

# 4. long outage in the middle of the data still counts
mid = regular("2026-09-01", 20).append(regular("2026-11-01", 46))
a4 = av.compute(mid, interval_s=900, now=now)
check("mid-deployment outage still counted", a4.ignored == 0 and a4.pct < 80, f"{a4.pct:.1f}%")

# 5. explicit window starting after the stray: nothing to report
a5 = av.compute(ts, start=pd.Timestamp("2026-12-01"), interval_s=900, now=now)
check("window after the stray: not reported", a5.ignored == 0 and "stray" not in a5.tooltip())
a6 = av.compute(ts, start=pd.Timestamp("2026-01-01"), interval_s=900, now=now)
check("window reaching back: stray reported and skipped", a6.ignored == 1 and a6.start == deploy[0])

# 6. few readings: no false positives
small = pd.DatetimeIndex(["2026-01-01", "2026-03-01", "2026-05-01"])
check("sparse data (every gap long) keeps its start", av.deployment_start(small)[0] in (0, 1, 2) and
      av.compute(small, interval_s=86400, now=now) is not None)
check("empty / one reading safe", av.deployment_start([])[0] == 0 and av.deployment_start([now])[0] == 0)

# 7. real data
if len(sys.argv) > 1:
    from utils.summary_page import _choose_dt_col
    from utils.time_settings import parse_series_to_local_naive
    con = sqlite3.connect(sys.argv[1])
    tables = [r[0] for r in con.execute("select name from sqlite_master where type='table' and name like 'Inbox%' order by name")]
    old = None
    if len(sys.argv) > 2:
        spec = importlib.util.spec_from_file_location("av_old", sys.argv[2]); old = importlib.util.module_from_spec(spec)
        sys.modules["av_old"] = old; spec.loader.exec_module(old)
    real_now = None; same = 0; changed = []
    for t in tables:
        dt = _choose_dt_col(con, t)
        ts_r = parse_series_to_local_naive(pd.Series([r[0] for r in con.execute(f'select "{dt}" from "{t}"')])).dropna()
        iv = av.infer_interval_s(ts_r)
        real_now = real_now or pd.Timestamp("2026-12-17 09:00")
        new_a = av.compute(ts_r, interval_s=iv, now=real_now)
        if t.endswith("SEAI_L8"):
            check("SEAI_L8: stray July email ignored -> ~83 %", new_a.ignored == 1 and 80 <= new_a.pct <= 86,
                  f"{new_a.pct:.1f}% from {new_a.start}")
        if old is not None:
            o = old.compute(ts_r, interval_s=iv, now=real_now)
            if o is not None and new_a is not None and abs(o.pct - new_a.pct) < 1e-9 and o.expected == new_a.expected:
                same += 1
            else:
                changed.append((t, round(o.pct, 1) if o else None, round(new_a.pct, 1) if new_a else None))
    if old is not None:
        check("every other project unchanged", [c[0] for c in changed] == ["Inbox_Logger_Data_SEAI_L8"],
              f"{same} identical, changed: {changed}")

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)

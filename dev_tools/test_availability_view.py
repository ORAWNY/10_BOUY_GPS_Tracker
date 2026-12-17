"""Daily availability viewer (Summary > Availability click).
Usage (repo root, offscreen):  dev_tools/test_availability_view.py <scratch dir> [<db copy>]
Part 1: synthetic data with known gaps. Part 2 (with a DB copy): click every Availability cell + screenshots."""
import os, sys, csv
sys.path.insert(0, os.getcwd())
import numpy as np, pandas as pd
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox
app = QApplication.instance() or QApplication(sys.argv)
import matplotlib.dates as mdates
from utils import availability as av
from utils.availability_view import AvailabilityViewDialog

scratch = os.path.abspath(sys.argv[1]); os.makedirs(scratch, exist_ok=True)
fails = []
def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else "")); cond or fails.append(name)

# ---- Part 1: 40 days, one reading every 10 min; day k keeps (100 - 2k) % of its slots (first slots of the day)
now = pd.Timestamp("2026-12-17 12:00")
first_day = now.normalize() - pd.Timedelta(days=39)
ts = []
for k in range(40):
    day = first_day + pd.Timedelta(days=k)
    slots = pd.date_range(day, day + pd.Timedelta(hours=23, minutes=50), freq="10min")
    slots = slots[slots <= now]
    keep = int(round(len(slots) * (100 - 2 * (39 - k)) / 100.0))   # today 100 %, oldest 22 %
    ts.extend(slots[:keep])
ts = np.sort(pd.DatetimeIndex(ts).to_numpy(dtype="datetime64[ns]"))
edited = []
dlg = AvailabilityViewDialog("SYNTH", lambda: (ts, 600.0, "auto"), on_edit_interval=lambda: edited.append(1), now=now)
d = dlg.daily_df
check("default range 30 d -> 30 bars", dlg.range_combo.currentText() == "30 d" and len(d) == 30, len(d))
check("bars drawn = days", len(dlg.ax.patches) - 0 >= 30)
yesterday = d.loc[now.normalize() - pd.Timedelta(days=1)]
check("yesterday 98 % (141/144)", int(yesterday["received"]) == 141 and int(yesterday["expected"]) == 144
      and abs(yesterday["pct"] - 97.9) < 0.1, dict(yesterday))
today = d.loc[now.normalize()]
check("today partial, expected only up to now (73 slots)", bool(today["partial"]) and int(today["expected"]) == 73, dict(today))
check("colours follow levels", list(d["level"].iloc[-3:]) == ["green"] * 3 and d["level"].iloc[0] == "red", list(d["level"].iloc[[0, -1]]))
for rng, n in [("7 d", 7), ("14 d", 14), ("90 d", 40), ("All", 40)]:
    dlg.range_combo.setCurrentText(rng)          # signal alone must redraw
    lo, hi = dlg.ax.get_xlim()
    want = n if rng != "90 d" else 90
    check(f"{rng}: {n} days, axis spans {want} d", len(dlg.daily_df) == n and abs((hi - lo) - want) < 0.01,
          f"{len(dlg.daily_df)} days, span {hi - lo:.2f}")
dlg.range_combo.setCurrentText("7 d")
full = dlg.daily_df[~dlg.daily_df["partial"]]["pct"]
check("stats use complete days", f"{full.mean():.1f}%" in dlg.stats_label.text() and "6/6 days" in dlg.stats_label.text(),
      dlg.stats_label.text()[:140])
check("table newest first", dlg.table.item(0, 0).text().startswith(f"{now:%Y-%m-%d}") and "(partial)" in dlg.table.item(0, 0).text())
dlg.interval_btn.click(); check("interval button calls back + redraws", edited == [1])
dlg._quiet_export = True; out = os.path.join(scratch, "synth.csv"); dlg._export_report(out)
rows = [r for r in csv.reader(open(out, encoding="utf-8")) if r and not r[0].startswith("#")]
check("CSV export: header + 7 days", rows[0][:4] == ["day", "received", "expected", "pct"] and len(rows) == 8, rows[:2])
dlg.grab().save(os.path.join(scratch, "synth_7d.png"))
dlg.range_combo.setCurrentText("All"); dlg.grab().save(os.path.join(scratch, "synth_all.png"))
empty = AvailabilityViewDialog("EMPTY", lambda: (None, None, "auto"), now=now)
check("no data -> message, no crash", empty.daily_df.empty and empty.table.rowCount() == 0)

# ---- Part 2: real Summary page on a DB copy
if len(sys.argv) > 2:
    from utils.summary_page import SummaryPage
    opened = []
    orig_exec = QDialog.exec
    def fake_exec(self):
        if isinstance(self, AvailabilityViewDialog):
            opened.append((self.table_name, len(self.daily_df)))
            if len(opened) <= 3:
                self.resize(1200, 760); self.grab().save(os.path.join(scratch, f"real_{len(opened)}_{self.table_name}.png"))
        return 0
    QDialog.exec = fake_exec
    QMessageBox.critical = QMessageBox.warning = lambda *a, **k: opened.append(("MSG", a[1:3]))
    page = SummaryPage(sys.argv[2]); page._state.columns = ["Project", "Since last", "Availability"]; page._render_from_cache()
    hdr = page._header_names(); ac = hdr.index("Availability"); n_rows = page.table.rowCount()
    for r in range(n_rows):
        page._on_cell_clicked(r, ac)
    msgs = [o for o in opened if o[0] == "MSG"]
    check("every Availability click opened the chart", len(opened) == n_rows and not msgs, f"{len(opened)}/{n_rows} {msgs[:2]}")
    check("real projects have daily data", sum(1 for o in opened if o[1]) >= max(1, n_rows - 3),
          [o for o in opened if not o[1]][:5])
    print("projects:", opened)
    QDialog.exec = orig_exec

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)

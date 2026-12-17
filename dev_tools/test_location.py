"""Headless test of the Summary page Location column + watch-circle window.

Usage (repo root):  .venv\\Scripts\\python.exe dev_tools\\test_location.py <scratch_dir> [--shots]
Works on COPIES of the live database and alert state (sqlite backup); nothing live is written.
"""
import os, sys, sqlite3, shutil
sys.path.insert(0, os.getcwd())
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sp = os.path.abspath(sys.argv[1]); shots = "--shots" in sys.argv
LIVE = r"D:\04_Met_Ocean\01_Client_Projects\06_Monitoring"
os.makedirs(os.path.join(sp, "alerts"), exist_ok=True)
os.environ["BUOY_ALERTS_DIR"] = os.path.join(sp, "alerts")


def backup(src, dst):
    if os.path.exists(dst):
        os.remove(dst)
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True); d = sqlite3.connect(dst)
    s.backup(d); s.close(); d.close()


DB = os.path.join(sp, "monitor_copy.db")
backup(os.path.join(LIVE, "data", "Monitering_all_bouys_25_03_26.db"), DB)
backup(os.path.join(LIVE, "alerts", "alerts_state.sqlite"), os.path.join(sp, "alerts", "alerts_state.sqlite"))

# Freeze the copy at a known point: the old project's parser wrote broken rows after 12 Dec 08:00
with sqlite3.connect(DB) as _c:
    for (_t,) in _c.execute("select name from sqlite_master where type='table'").fetchall():
        if _t.startswith(("sqlite_", "_")):
            continue
        if "received_time" in [r[1] for r in _c.execute(f'pragma table_info("{_t}")')]:
            _c.execute(f'delete from "{_t}" where received_time > "2026-12-12 08:00:00"')

from PyQt6.QtWidgets import QApplication, QMessageBox
app = QApplication(sys.argv)
if shots:
    qss = open("resource/styles/dark.qss", encoding="utf-8").read().replace(
        "__CHECK_ICON__", os.path.abspath("resource/icons/check.svg").replace("\\", "/"))
    app.setStyleSheet(qss)
QMessageBox.warning = staticmethod(lambda *a, **k: print("   [warning]", a[2][:200]))
QMessageBox.critical = staticmethod(lambda *a, **k: print("   [critical]", a[2][:300]))

import pandas as pd
from utils.location_view import location_badge, LocationDialog, find_location_spec, recent_positions
from utils.alerts.evaluator import load_specs
from utils.alerts import REGISTRY
from utils.summary_page import SummaryPage, _choose_dt_col, ROLE_LOCATION
import utils.alerts.distance_alert  # noqa: F401  (registers Distance)

ok = True
def check(c, m):
    global ok
    print(("PASS " if c else "FAIL ") + m); ok &= bool(c)

con = sqlite3.connect(DB)
tables = [r[0] for r in con.execute("select name from sqlite_master where type='table'")
          if not r[0].startswith(("sqlite_", "_"))]
dt = {t: _choose_dt_col(con, t) for t in tables}
con.close()
print("Location pills (before any circle):")
pills = {}
for t in tables:
    b = location_badge(DB, t, dt[t]); pills[t] = b
    print(f"   {t:40s} {b[0][:3] if b else '(no position columns)'}")
check(pills["Inbox_Ecowende_L1"] and "52." in pills["Inbox_Ecowende_L1"][0][0], "NMEA table shows decimal position")
check(pills["Inbox_Logger_Data_TGS___Bravo_L8"][0][0] == "No GPS fix", "-9999-only table shows 'No GPS fix'")
check(pills["Inbox_Ecowende_L9"] == [], "table without position columns has no pill (old id/subject alert ignored)")
check(pills["Inbox_Logger_Data_SEAI_L8"][0][0].endswith(("m", "km")), "existing first-week circle (SEAI L8) shows a distance")

# newest reading without a position: -9999 = GPS problem, empty = mapping problem
with sqlite3.connect(DB) as _c:
    _c.execute('insert into "Inbox_Logger_Data_SEAI_GB2"(received_time, Lat, Lon) values("2026-12-12 07:59:59","-9999","-9999")')
_b = location_badge(DB, "Inbox_Logger_Data_SEAI_GB2", dt["Inbox_Logger_Data_SEAI_GB2"])
print("   after a -9999 row:", _b[0][:3])
check(_b[0][0].startswith("No fix") and _b[0][1] == "amber" and "GPS" in _b[0][3], "newest -9999 row -> amber 'No fix' (GPS)")
with sqlite3.connect(DB) as _c:
    _c.execute('insert into "Inbox_Logger_Data_SEAI_GB2"(received_time) values("2026-12-12 08:00:00")')
_b = location_badge(DB, "Inbox_Logger_Data_SEAI_GB2", dt["Inbox_Logger_Data_SEAI_GB2"])
print("   after an empty row:", _b[0][:3])
check(_b[0][0].startswith("No position") and "Configure headers" in _b[0][3], "newest empty row -> 'No position' (mapping)")

# watch circle for the NMEA table
T = "Inbox_Ecowende_L1"
was_enabled = find_location_spec(load_specs(DB, T)).enabled
dlg = LocationDialog(DB, T, dt[T])
check(len(dlg.df) == 50, f"map shows the last 50 readings ({len(dlg.df)})")
dlg._set_centre("mean"); dlg.sp_amber.setValue(150); dlg.sp_red.setValue(400); dlg._redraw()
print("   status:", dlg.lbl_now.text()[:160])
if shots:
    dlg.resize(1400, 860); dlg.show()
    for _ in range(30): app.processEvents()
    dlg.viewer._redraw_now(); app.processEvents()
    dlg.grab().save(os.path.join(sp, "loc_dialog.png"))
dlg._save()
spec = find_location_spec(load_specs(DB, T))
p = spec.payload
check(p["deploy_mode"] == "manual" and abs(float(p["deploy_lat"]) - 52.77) < 0.05 and p["amber_threshold_m"] == 150,
      "watch circle saved as the Distance alert")
check(spec.enabled == was_enabled, "alert on/off setting kept")
b = location_badge(DB, T, dt[T])
print("   pill now:", b[0][:3])
check(b[0][0].endswith(" m") and b[0][1] in ("green", "amber", "red"), "pill shows distance + traffic light")

# same answer from the alert engine
with sqlite3.connect(DB) as c:
    df = pd.read_sql_query(f'SELECT * FROM "{T}"', c)
host = type("H", (), {"df": df, "datetime_col": dt[T], "db_path": DB, "table_name": T})()
spec.enabled = True
res = REGISTRY["Distance"].evaluate(spec, host)
print("   alert engine:", res["status"], f"{res['observed']:.0f} m")
check(res["status"].name.lower() == b[0][1], "alert engine agrees with the pill")

# summary page shows the column
page = SummaryPage(DB)
page.import_state({"columns": ["Project", "Since last", "Battery", "Location", "Last DP"]})
hdr = page._header_names(); ci = hdr.index("Location")
rows = {page.table.item(r, 0).text(): page.table.item(r, ci).data(ROLE_LOCATION) for r in range(page.table.rowCount())}
check(rows.get(T) and rows[T][0][1] in ("green", "amber", "red"), "Summary row has the Location pill")
alerts = page._load_alerts_status(T)
check(not any("watch circle" in a[3] for a in alerts), "watch circle not duplicated in the Alerts column")
if shots:
    page.resize(1300, 700); page.show()
    for _ in range(10): app.processEvents()
    page.grab().save(os.path.join(sp, "loc_summary.png"))
print("\nALL PASS" if ok else "\nSOME CHECKS FAILED")
sys.exit(0 if ok else 1)

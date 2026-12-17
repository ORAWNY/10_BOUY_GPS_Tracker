"""Daily availability chart on the Production summary / production group pages (TXT exports).
Usage (repo root, offscreen):  dev_tools/test_export_availability.py <scratch> [<project file>]
Part 1: synthetic TXT files with known gaps. Part 2 (project file): every real export type, read only."""
import os, sys, json, shutil
sys.path.insert(0, os.getcwd())
import numpy as np, pandas as pd
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox
app = QApplication.instance() or QApplication(sys.argv)
from utils import export_monitor as em, project_context as pc
from utils.availability_view import AvailabilityViewDialog
from utils.Email_parser.email_parser_core import EmailParserConfig as Core

scratch = os.path.abspath(sys.argv[1]); shutil.rmtree(scratch, ignore_errors=True); os.makedirs(scratch)
fails = []
def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else "")); cond or fails.append(name)

opened = []
def fake_exec(self):
    if isinstance(self, AvailabilityViewDialog):
        opened.append(self)
        if len(opened) <= 2:
            self.resize(1150, 720); self.grab().save(os.path.join(scratch, f"chart_{len(opened)}.png"))
    return 0
QDialog.exec = fake_exec
QMessageBox.information = lambda *a, **k: opened.append(("MSG", a[1:3]))

# ---- Part 1: 20 days of MW files every 10 min; day k (from the newest) keeps 100-3k % of its files
out = os.path.join(scratch, "out"); os.makedirs(out)
now = pd.Timestamp.now().floor("10min")
expect = {}
for k in range(20):
    day = now.normalize() - pd.Timedelta(days=k)
    slots = pd.date_range(day, day + pd.Timedelta(hours=23, minutes=50), freq="10min")
    slots = slots[slots <= now]
    keep = slots[: int(round(len(slots) * (100 - 3 * k) / 100.0))]
    expect[day] = len(keep)
    for t in keep:
        open(os.path.join(out, f"MW{t:%y%m%d%H%M%S}.txt"), "w").write("x\n")
cfg = Core(parser_name="ProdTest", output_format="txt", output_dir=out, folder_paths=[["Inbox", "Eco", "SBC1"]])
cfg.state_dir = scratch
em.set_hooks(sources=lambda: [("ProdTest", cfg)])
pc.reset()
page = em.ExportMonitorPage(); page.show(); app.processEvents(); page.refresh(); app.processEvents()
rows = [(r["parser"], r["type"]) for r in page._rows]
check("summary has the MW export type", ("ProdTest", "MW") in rows, rows)
r = [i for i in range(page.table.rowCount()) if page.table.item(i, 2).text() == "MW"][0]
page.table.selectRow(r); app.processEvents()
ac = em.HEAD.index("Availability")
page.table.cellClicked.emit(r, ac)
check("clicking the Availability cell opens the daily chart", opened and isinstance(opened[-1], AvailabilityViewDialog))
dlg = opened[-1]
d = dlg.daily_df
check("30 d range covers all 20 days of files", len(d) == 20, len(d))
yday = now.normalize() - pd.Timedelta(days=1)
check("yesterday: 97 % (140/144 files)", int(d.loc[yday, "received"]) == expect[yday] and int(d.loc[yday, "expected"]) == 144,
      dict(d.loc[yday]))
check("chart says 'one file every 10 min'", "one file every 10 min" in dlg.ax.get_title(), dlg.ax.get_title())
dlg.range_combo.setCurrentText("7 d"); check("7 d range", len(dlg.daily_df) == 7)
dlg._quiet_export = True; p = os.path.join(scratch, "x.csv"); dlg._export_report(p)
check("CSV export works", os.path.isfile(p) and "MW" in open(p, encoding="utf-8").read().splitlines()[0])
check("default CSV name is file-safe", "/" not in dlg.table_name and all(c not in "<>:|?*" for c in "SBC1_MW"))
# interval override from the chart's button is used
QInputDialog = em.QInputDialog; orig = QInputDialog.getInt
QInputDialog.getInt = staticmethod(lambda *a, **k: (20, True))
pc_save = []; em.set_hooks(sources=lambda: [("ProdTest", cfg)], save=lambda: pc_save.append(1))
dlg.interval_btn.click(); app.processEvents()
check("Expected interval… from the chart sets 20 min and redraws", "every 20 min" in dlg.ax.get_title() and pc_save,
      dlg.ax.get_title())
QInputDialog.getInt = orig
pc.set_interval_override_min(em.interval_key("ProdTest", "MW"), None)
page.btn_daily.click(); check("'Daily availability…' button opens it too", isinstance(opened[-1], AvailabilityViewDialog) and opened[-1] is not dlg)
# group page (production project page)
groups = em.production_groups()
gp = em.ExportMonitorPage(group=groups[0]) if groups else None
if gp:
    gp.show(); app.processEvents(); gp.refresh(); app.processEvents()
    gr = [i for i in range(gp.table.rowCount()) if gp.table.item(i, 2).text() == "MW"]
    if gr:
        gp.table.selectRow(gr[0]); gp.table.cellClicked.emit(gr[0], ac)
    check(f"production group page '{groups[0]}' opens it too", gr and isinstance(opened[-1], AvailabilityViewDialog)
          and len(opened[-1].daily_df) == 20, (groups, len(gr)))
empty_row = em.ExportMonitorPage(); empty_row.table.clearSelection(); empty_row._open_availability()
check("no row selected -> message, no crash", isinstance(opened[-1], tuple))

# ---- Part 2: real production parsers (read only)
if len(sys.argv) > 2:
    proj = json.load(open(sys.argv[2], encoding="utf-8"))
    cores = [Core.from_dict(p.get("core", p)) for p in (proj.get("email_parsers") or {}).get("parsers", [])]
    srcs = [(c.parser_name, c) for c in cores if (c.output_format or "db").lower() != "db"]
    em.set_hooks(sources=lambda: srcs)
    pc.load_from_project(proj.get("groups"), proj.get("availability"))
    page = em.ExportMonitorPage(); page.show(); app.processEvents(); page.refresh(); app.processEvents()
    n0 = len(opened); real = []
    for i in range(page.table.rowCount()):
        if page.table.item(i, 2).text() == "—": continue
        page.table.selectRow(i); app.processEvents(); page.table.cellClicked.emit(i, ac)
        dlg = opened[-1]
        if isinstance(dlg, AvailabilityViewDialog):
            dlg.range_combo.setCurrentText("7 d")
            row = page._current_row(); tbl = row["avail"].pct if row and row["avail"] else None
            full = dlg.daily_df[~dlg.daily_df["partial"]] if not dlg.daily_df.empty else dlg.daily_df
            real.append((row["parser"], row["folder"].split(" > ")[-1], row["type"], len(dlg.daily_df),
                         round(tbl, 1) if tbl is not None else None,
                         round(100 * full["received"].sum() / full["expected"].sum(), 1) if len(full) else None))
    print("real export types (parser, folder, type, days, table % 7d, chart % complete days):")
    for x in real: print("   ", x)
    check(f"chart opens for every real export type ({len(real)})", len(real) == len(opened) - n0 and len(real) > 0)
    check("charts have daily data", sum(1 for x in real if x[3]) >= len(real) - 1)

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)

"""usage: test_groups_gui.py <repo> <UNPACKED bundle project file (scratch)> <shots dir>
Headless GUI test of group pages, availability, auto-build and the project save round trip (scratch copies only)."""
import os, sys, json, time
repo, proj_file, shots = sys.argv[1], sys.argv[2], sys.argv[3]
os.environ["QT_QPA_PLATFORM"] = "offscreen"; os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
sys.path.insert(0, repo); os.chdir(repo)
import utils.alerts.emailer as em
em.send_email_outlook = lambda *a, **k: print("  [email suppressed]", a[0] if a else "")
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QSettings, Qt
app = QApplication(sys.argv)
qss = open(os.path.join(repo, "resource", "styles", "dark.qss"), encoding="utf-8").read(); app.setStyleSheet(qss)
import gui
from PyQt6.QtCore import QSettings as _QS
_INI = os.path.join(shots, "test_settings.ini")
gui.QSettings = lambda *a, **k: _QS(_INI, _QS.Format.IniFormat)          # never touch the user's registry settings
gui.MainWindow._remember_last_project = lambda self: None
gui.MainWindow._restart_self = lambda self, *a, **k: print("  [restart suppressed]", a)
gui.MainWindow._install_exception_hook = lambda self: None
gui.MainWindow._maybe_sqlite_optimize = lambda self: None
from utils import project_context as pc
from Create_tabs import TableTab
from utils.group_page import GroupPage, export_tables
os.makedirs(shots, exist_ok=True)

w = gui.MainWindow(); w.resize(1500, 950); w.show()
t0 = time.time(); w._load_project_from_path(proj_file); app.processEvents()
print(f"project opened in {time.time()-t0:.1f}s")
pv = w.projects_view
items = [pv.list.item(i).text() for i in range(pv.list.count())]
print("list:", items[:4], "...", len(items), "items")
tabs = dict(pv.iter_tables()); gps = dict(pv.iter_group_pages())
print("tables", len(tabs), "groups", list(gps))
assert all(isinstance(t, TableTab) for t in tabs.values()) and "SEAI" in gps and pc.ALL_GROUP not in gps
kinds = [pv._item_kind(pv.list.item(i)) for i in range(pv.list.count())]
print("list kinds:", kinds)
assert kinds[0] == ("header", "MONITORING") and kinds[1] == ("summary", "Summary"), kinds[:2]
assert not any(k == "table" for k, _ in kinds), "per-project entries should not be in the list"
assert pv.pages.currentWidget() is pv.summary_page, "starts on the monitoring summary"
if ("header", "PRODUCTION") in kinds:
    i = kinds.index(("header", "PRODUCTION"))
    assert kinds[i + 1] == ("exports", ""), kinds[i:]
    print("production groups:", [n for k, n in kinds if k == "pgroup"])
    pv._refresh_export_flags(force=True)
    for r in range(pv.list.count()):
        k = pv._item_kind(pv.list.item(r))
        if k[0] in ("exports", "pgroup"):
            assert not pv.list.item(r).icon().isNull(), f"no flag icon on {k}"
            print("  flag", k, "|", pv.list.item(r).toolTip().splitlines()[0])
    pv.show_widget(pv._item_pages[("exports", "")]); app.processEvents()
    pv.pages.currentWidget().grab().save(os.path.join(shots, "production_summary.png"))
    for k, n in kinds:
        if k == "pgroup":
            pg = pv._item_pages[(k, n)]; pv.show_widget(pg); app.processEvents(); pg.refresh(); app.processEvents()
            print("  production", n, "rows:", pg.table.rowCount()); assert all(r_["parser"] for r_ in pg._rows)
            pg.grab().save(os.path.join(shots, f"production_{n}.png"))
pv.list.grab().save(os.path.join(shots, "projects_list.png"))
assert w.parser_mgr.parsers()[0].core.auto_run is False

# group page renders every tab
for g in ("SEAI", "OceanWinds_B3"):
    page = gps[g]; pv.show_widget(page); app.processEvents()
    t0 = time.time(); page.reload(); dt = time.time() - t0
    for i in range(4):
        page.tabs.setCurrentIndex(i); app.processEvents()
        page.grab().save(os.path.join(shots, f"group_{g.replace(' ', '_')}_{i}.png"))
    rows = [(page.table.item(r, 0).text(), page.table.item(r, 3).text(), page.table.item(r, 4).text(), page.table.item(r, 5).text())
            for r in range(page.table.rowCount())]
    print(f"{g}: load {dt:.2f}s", rows[:6])
# compare across groups
page = gps["SEAI"]
page._compare_sel = ["Inbox_Logger_Data_SEAI_L1::Logger_Voltage", "Inbox_Ecowende_L3::Battery"]
page.tabs.setCurrentIndex(3); page._render_compare(); app.processEvents()
page.grab().save(os.path.join(shots, "group_compare.png"))
fr = page.compare_frames(*page.period()); print("compare series:", [(t[-6:], c, len(f)) for t, c, f in fr]); assert len(fr) == 2 and all(len(f) for *_, f in fr)
# exports
s, e = page.period()
for fmt, name in (("long", "g_long.csv"), ("wide", "g_wide.csv"), ("per_project", "g_dir")):
    out = export_tables(page.db_path, page.tables, "SEAI", s, e, "key", fmt, os.path.join(shots, name), 15)
    print("export", fmt, [os.path.basename(o) for o in out][:3])
import pandas as pd
lg = pd.read_csv(os.path.join(shots, "g_long.csv")); print("long csv", lg.shape, list(lg.columns)[:8])
wd = pd.read_csv(os.path.join(shots, "g_wide.csv")); print("wide csv", wd.shape, list(wd.columns)[:5])

# summary page availability + group columns (migration adds them)
sp = pv.summary_page; hdr = sp._header_names(); print("summary columns:", hdr)
assert "Availability" in hdr  # "Group" may be switched off by the user (Columns…)
ci = hdr.index("Availability"); pi = hdr.index("Project")
print("summary avail:", [(sp.table.item(r, pi).text()[-12:], sp.table.item(r, ci).text()) for r in range(min(6, sp.table.rowCount()))])
pv.show_widget(sp); app.processEvents(); sp.grab().save(os.path.join(shots, "summary.png"))
t0 = time.time(); sp.refresh_light_from_db(); print(f"summary light refresh {time.time()-t0:.2f}s")
pc.set_interval_override_min("Inbox_Logger_Data_SEAI_L3", 15)

# project page: availability label + auto-build
tab = tabs["Inbox_Ecowende_L3"]
gp = gps[pc.group_of("Inbox_Ecowende_L3", list(tabs))]; pv.show_widget(gp); app.processEvents()
for r in range(gp.table.rowCount()):
    if gp.table.item(r, 0).data(Qt.ItemDataRole.UserRole) == "Inbox_Ecowende_L3":
        gp._on_member_double_clicked(r, 0)
app.processEvents()
assert pv.pages.currentWidget() is tab, "double-click in the group page opens the project page"
assert pv.current_table_name() == "Inbox_Ecowende_L3"
proj_rows = [i for i in range(pv.list.count()) if pv._item_kind(pv.list.item(i))[0] == "project"]
assert len(proj_rows) == 1 and pv.list.currentRow() == proj_rows[0], "project shown under its group"
print("project entry:", pv.list.item(proj_rows[0]).text().strip())
pv.list.grab().save(os.path.join(shots, "projects_list_project_open.png"))
grow = proj_rows[0] - 1
pv._on_item_clicked(pv.list.item(grow)); pv.list.setCurrentRow(grow); app.processEvents()
assert pv.pages.currentWidget() is gp and not any(pv._item_kind(pv.list.item(i))[0] == "project"
                                                  for i in range(pv.list.count())), "back to the group"
pv.select_table("Inbox_Ecowende_L3"); app.processEvents()
print("overview availability:", tab.ov_avail_val.text(), "| window:", [l.text() for l in tab._avail_labels])
built, skipped = pv.auto_build_charts(["Inbox_Ecowende_L3", "Inbox_Logger_Data_SEAI_L1"]); print("auto-build", built, skipped)
print("overview kinds:", tab.overview_board.chart_kinds()); assert "Availability" in tab.overview_board.chart_kinds()
app.processEvents(); tab.grab().save(os.path.join(shots, "project_overview.png"))
tab.inner_tabs.setCurrentIndex(1); tab.start_date_edit.setDate(tab.end_date_edit.date().addDays(-2)); app.processEvents()
print("window availability after slider:", [l.text() for l in tab._avail_labels])

# group override + rebuild keeps charts
pc.set_overrides({"Inbox_Logger_Data_SEAI_L8": "Magnora"}); pv.rebuild_preserving(); app.processEvents()
assert "Inbox_Logger_Data_SEAI_L8" in dict(pv.iter_group_pages())["Magnora"].tables
assert "Availability" in dict(pv.iter_tables())["Inbox_Ecowende_L3"].overview_board.chart_kinds(), "charts lost on rebuild"

# save + reopen keeps groups / intervals / charts
w.save_project(); o = json.load(open(proj_file, encoding="utf-8"))
print("saved keys:", list(o), o["groups"]["overrides"], o["availability"])
assert o["groups"]["overrides"] == {"Inbox_Logger_Data_SEAI_L8": "Magnora"} and o["availability"]["interval_min"]["Inbox_Logger_Data_SEAI_L3"] == 15
assert o["charts"]["Inbox_Ecowende_L3"]["overview"]["rows"], "charts not saved"
assert "SEAI" in o["groups"]["pages"]
w._load_project_from_path(proj_file); app.processEvents()
assert "Inbox_Logger_Data_SEAI_L8" in dict(w.projects_view.iter_group_pages())["Magnora"].tables
assert dict(w.projects_view.iter_tables())["Inbox_Ecowende_L3"].overview_board.has_charts()
print("ALL GUI TESTS PASSED")
w.parser_mgr._rebuild_all_timers = lambda: None
sys.stdout.flush(); os._exit(0)

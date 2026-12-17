"""Simplified Email / Webhook Parsers panel + Summary short project names.
Usage (repo root, offscreen):  dev_tools/test_parser_panel.py <scratch dir> [<db copy> <project file>]
Never runs a parser; state DBs are scratch files."""
import os, sys, json, copy, sqlite3, shutil
sys.path.insert(0, os.getcwd())
from PyQt6.QtWidgets import QApplication, QLineEdit, QPushButton, QToolButton, QCheckBox, QMessageBox
app = QApplication.instance() or QApplication(sys.argv)
from utils.Email_parser.email_parser_core import EmailParserConfig as Core, state_db_path
from utils.Email_parser import email_parsers_dock as dockmod
from utils.Email_parser.email_parsers_dock import EmailParserManager, EmailParsersDock

scratch = os.path.abspath(sys.argv[1]); shutil.rmtree(scratch, ignore_errors=True); os.makedirs(scratch)
fails = []
def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else "")); cond or fails.append(name)

def mk(name, auto=True, iv=5):
    return Core(parser_name=name, db_path=os.path.join(scratch, f"{name}.db"), folder_paths=[["Inbox", "Eco", name]],
                auto_run=auto, auto_run_interval_min=iv, state_dir=scratch)

mgr = EmailParserManager()
for n, iv in (("Alpha", 5), ("Bravo", 30)):
    mgr.add_parser(mk(n, iv=iv), name=n)
saved = []; mgr.settings_changed.connect(lambda: saved.append(1))
dock = EmailParsersDock(mgr); dock.resize(380, 400); dock.show(); app.processEvents()

# 1. layout: settings cog menu, compact rows
acts = [a.text() for a in dock.settings_menu.actions() if a.text()]
check("cog menu: add / export / import / remove", any("Add parser" in a for a in acts) and any("Export" in a for a in acts)
      and any("Import" in a for a in acts) and any("Remove parser" in a for a in acts), acts)
check("no Add/Export/Import buttons in the open", not any(isinstance(w, QPushButton) and any(k in w.text() for k in ("Add", "Export", "Import"))
      for w in dock.findChildren(QPushButton)))
check("no name box / rename / remove on the rows", not dock.findChildren(QLineEdit)
      and not any("Remove" in w.text() or "Rename" in w.text() for w in dock.findChildren(QPushButton)))
row = dock._cards[0]
btns = [w.text() for w in row.findChildren(QPushButton)] + ["gear" if not w.icon().isNull() else w.text() for w in row.findChildren(QToolButton)]
check("row = name, status, Auto, Run now, ⚙", row._name_lbl.toolTip() == "Alpha" and row._status_pill.text() == "idle"
      and btns == ["▶ Run now", "gear"], btns)
check("rows show own interval", [c._auto_chk.text() for c in dock._cards] == ["Auto · 5 min", "Auto · 30 min"])
sig = []; dock.export_requested.connect(lambda: sig.append("e")); dock.import_requested.connect(lambda: sig.append("i"))
dock.act_export.trigger(); dock.act_import.trigger()
check("menu export / import emit the same signals as before", sig == ["e", "i"])
dock._fill_remove_menu()
check("remove submenu lists every parser", [a.text() for a in dock.remove_menu.actions()] == ["Alpha", "Bravo"])

# 2. Configure: rename moves the state DB (keeps the checkpoint), refresh option, interval
old_state = state_db_path(mgr.parsers()[0].core)
os.makedirs(os.path.dirname(old_state), exist_ok=True)
c = sqlite3.connect(old_state); c.execute("create table cp(v text)"); c.execute("insert into cp values('checkpoint-1')"); c.commit(); c.close()

class FakeDialog:
    """Stands in for EmailParserDialog: returns the initial config with edits, as OK would."""
    edits = {}
    DialogCode = type("DC", (), {"Accepted": 1})
    def __init__(self, parent=None, initial=None, **kw):
        self.cfg = copy.deepcopy(initial); self.seen_refresh = initial.refresh_tabs
        for k, v in FakeDialog.edits.items(): setattr(self.cfg, k, v)
    def exec(self): return 1
    def get_config(self, validate=True): return self.cfg
orig_dialog = dockmod.EmailParserDialog; dockmod.EmailParserDialog = FakeDialog
FakeDialog.edits = {"parser_name": "Alpha Renamed", "refresh_tabs": True, "auto_run_interval_min": 12}
saved.clear(); dock._edit_one(0)
mp = mgr.parsers()[0]; new_state = state_db_path(mp.core)
check("rename in Configure: name updated everywhere", mp.name == "Alpha Renamed" and mp.core.parser_name == "Alpha Renamed"
      and dock._cards[0]._name_lbl.toolTip() in ("", "Alpha Renamed") , mp.name)
check("rename in Configure moves the state DB (checkpoint kept)", not os.path.exists(old_state) and os.path.exists(new_state)
      and sqlite3.connect(new_state).execute("select v from cp").fetchone()[0] == "checkpoint-1", (old_state, new_state))
check("refresh option from Configure", mp.refresh_tabs is True and mgr.to_json()["parsers"][0]["refresh_tabs"] is True)
check("interval from Configure re-times the parser", mp.timer and mp.timer.interval() == 12 * 60000)
check("project saved after Configure", bool(saved))
FakeDialog.edits = {}
dock._edit_one(0)
check("Configure without changes keeps name + state", mgr.parsers()[0].name == "Alpha Renamed" and os.path.exists(new_state))
dockmod.EmailParserDialog = orig_dialog

# 3. real Configure dialog has the refresh option
from utils.Email_parser.email_parser_dialog import EmailParserDialog
d = EmailParserDialog(None, initial=mgr.parsers()[0].core)
check("Configure dialog shows 'Refresh the project pages'", d.refresh_tabs_check.isChecked())
d.refresh_tabs_check.setChecked(False); check("…and returns it", d.get_config(validate=False).refresh_tabs is False)

# 4. remove (via the cog menu) keeps files, saves the project
QMessageBox.question = lambda *a, **k: QMessageBox.StandardButton.Yes
saved.clear(); dock._fill_remove_menu(); dock.remove_menu.actions()[1].trigger()
check("remove from cog menu", [p.name for p in mgr.parsers()] == ["Alpha Renamed"] and len(dock._cards) == 1 and saved)
check("removing keeps the state DB on disk", os.path.exists(new_state))
dock.resize(380, 260); dock.grab().save(os.path.join(scratch, "panel.png"))
for p in mgr.parsers():
    if p.timer: p.timer.stop()

# 5. Summary page: short project names, lookups still use the table name
if len(sys.argv) > 3:
    from utils import project_context as pc
    proj = json.load(open(sys.argv[3], encoding="utf-8"))
    pc.set_parser_folder_paths(pc.folder_paths_from_parsers_payload(proj.get("email_parsers")))
    from utils.summary_page import SummaryPage
    page = SummaryPage(sys.argv[2]); page._state.columns = ["Project", "Since last", "Availability"]; page._render_from_cache()
    hdr = page._header_names(); pcol = hdr.index("Project")
    shown = [page.table.item(r, pcol).text() for r in range(page.table.rowCount())]
    real = [page._table_name_from_row(r) for r in range(page.table.rowCount())]
    check("Project column shows group_folder names", "Ecowende_L1" in shown and "SEAI_L8" in shown
          and not any(s.startswith("Inbox") for s in shown), shown[:4])
    check("row lookups still give the real table", all(t.startswith("Inbox") for t in real) and len(set(real)) == len(real), real[:2])
    check("full table name in the tooltip", page.table.item(0, pcol).toolTip() == real[0])
    page.table.resizeColumnsToContents()
    check("Project column narrower", page.table.columnWidth(pcol) < page.fontMetrics().horizontalAdvance("Inbox_Logger_Data_OceanWinds_B3_L1"),
          page.table.columnWidth(pcol))
    page.resize(900, 600); page.show(); app.processEvents(); page.grab().save(os.path.join(scratch, "summary.png"))

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)

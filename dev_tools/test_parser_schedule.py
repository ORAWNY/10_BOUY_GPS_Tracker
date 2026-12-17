"""Per-parser auto-run interval (2.0): no global interval; each parser's Configure sets its own.
Usage (repo root, offscreen):  dev_tools/test_parser_schedule.py [<project .bouyproj.json to read parsers from>]
Never runs a parser (timers are only inspected; Outlook is not touched)."""
import os, sys, json, copy
sys.path.insert(0, os.getcwd())
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication(sys.argv)
from utils.Email_parser.email_parser_core import EmailParserConfig as Core
from utils.Email_parser.email_parsers_dock import EmailParserManager, EmailParsersDock
from utils.Email_parser.email_parser_dialog import EmailParserDialog

fails = []
def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else "")); cond or fails.append(name)

def mins(mp):
    return None if mp.timer is None else mp.timer.interval() // 60000

def core(name, auto, iv=None):
    d = Core(parser_name=name, db_path=f"C:/x/{name}.db", folder_paths=[["Inbox", name]], auto_run=auto).to_dict()
    d.pop("auto_run_interval_min")
    if iv is not None:
        d["auto_run_interval_min"] = iv
    return d

# 1. old project (one global interval, no per-parser value) -> each parser inherits it
mgr = EmailParserManager()
mgr.from_json({"global_interval_min": 7, "parsers": [{"name": "A", "core": core("A", True)},
                                                      {"name": "B", "core": core("B", False)}]})
a, b = mgr.parsers()
check("legacy global 7 min given to every parser", a.core.auto_run_interval_min == 7 and b.core.auto_run_interval_min == 7)
check("auto parser timer 7 min, manual parser no timer", mins(a) == 7 and mins(b) is None, (mins(a), mins(b)))
out = mgr.to_json()
check("saved project has no global interval", "global_interval_min" not in out, list(out))
check("saved per-parser interval", [p["core"]["auto_run_interval_min"] for p in out["parsers"]] == [7, 7])

# 2. per-parser values win over a leftover global value; independent timers
mgr2 = EmailParserManager()
mgr2.from_json({"global_interval_min": 30, "parsers": [{"name": "F", "core": core("F", True, 5)},
                                                       {"name": "S", "core": core("S", True, 60)},
                                                       {"name": "N", "core": core("N", True)}]})
f, s, n = mgr2.parsers()
check("each parser runs on its own interval", (mins(f), mins(s), mins(n)) == (5, 60, 30), (mins(f), mins(s), mins(n)))
mgr3 = EmailParserManager(); mgr3.from_json(json.loads(json.dumps(mgr2.to_json())))
check("save -> reload keeps intervals", [mins(p) for p in mgr3.parsers()] == [5, 60, 30])

# 3. Configure changes only that parser; toggling Auto keeps the interval
newc = copy.deepcopy(f.core); newc.auto_run_interval_min = 12
mgr2.update_parser(0, newc)
check("update_parser re-times only that parser", (mins(mgr2.parsers()[0]), mins(s)) == (12, 60))
mgr2.set_auto_update(1, False); check("Auto off -> no timer", mins(mgr2.parsers()[1]) is None)
mgr2.set_auto_update(1, True);  check("Auto on again -> its own 60 min", mins(mgr2.parsers()[1]) == 60)
bad = Core.from_dict({"auto_run_interval_min": 0}); check("0 / missing interval -> safe minimum", bad.auto_run_interval_min >= 1)

# 4. Configure dialog
dlg = EmailParserDialog(None, initial=f.core)
check("dialog shows the parser's interval", dlg.auto_run_spin.value() == 12 and dlg.auto_run_check.isChecked())
dlg.auto_run_spin.setValue(45)
cfg = dlg.get_config(validate=False)
check("dialog returns the edited interval", cfg.auto_run_interval_min == 45 and cfg.auto_run is True)
dlg.auto_run_check.setChecked(False)
check("interval box disabled when Auto-run is off", not dlg.auto_run_spin.isEnabled())

# 5. Parsers panel: no global spin box; cards show their own interval
dock = EmailParsersDock(mgr2)
check("global 'Auto-run every' box removed", not hasattr(dock, "spin_global"))
texts = [c._auto_chk.text() for c in dock._cards]
check("cards show own intervals", texts == ["Auto · 12 min", "Auto · 60 min", "Auto · 30 min"], texts)

# 6. Real project parsers (read only)
if len(sys.argv) > 1:
    proj = json.load(open(sys.argv[1], encoding="utf-8"))
    ep = proj.get("email_parsers") or {}
    m = EmailParserManager(); m.from_json(copy.deepcopy(ep))
    legacy = ep.get("global_interval_min")
    autos = [p for p in m.parsers() if p.core.auto_run]
    # pre-2.0 file: every auto parser takes the old global interval; 2.0 file: each keeps its own
    want = {p.name: (legacy if (legacy and "auto_run_interval_min" not in (raw.get("core") or raw)) else
                     int((raw.get("core") or raw).get("auto_run_interval_min", 15)))
            for p, raw in zip(m.parsers(), ep.get("parsers", []))}
    check(f"real project: {len(m.parsers())} parsers load with their schedule"
          + (f" (migrated from {legacy} min)" if legacy else " (per-parser)"),
          all(mins(p) == want[p.name] for p in autos) and all(p.timer is None for p in m.parsers() if not p.core.auto_run),
          [(p.name, mins(p)) for p in m.parsers()])
    for p in m.parsers():
        if p.timer: p.timer.stop()

for mm in (mgr, mgr2, mgr3):
    for p in mm.parsers():
        if p.timer: p.timer.stop()
print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)

"""Production parsers first: queue priority, a monitoring run gives way between folders and carries on
afterwards, and the parser cards show waiting / running / ok (kept when the cards are rebuilt).
Fake parser runs only (never touches Outlook).  Usage (repo root, offscreen):  dev_tools/test_parser_priority.py"""
import os, sys, time, threading
sys.path.insert(0, os.getcwd())
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication(sys.argv)
from utils.Email_parser.email_parser_core import EmailParserConfig as Core
from utils.Email_parser import email_parsers_dock as dockmod
from utils.Email_parser.email_parsers_dock import EmailParserManager, EmailParsersDock

fails = []
def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else "")); cond or fails.append(name)

events = []                         # (parser, folder) in the order they were read
gates = {}                          # (parser, folder index) -> Event: blocks that folder until set
def fake_run(cfg, logger=None, on_state_reset=None, should_yield=None, start_folder=0):
    folders = [p[-1] for p in cfg.folder_paths]
    for i, f in enumerate(folders):
        if i < start_folder: continue
        if i > start_folder and should_yield is not None and should_yield():
            if logger: logger(f"Pausing for a waiting parser; {len(folders) - i} folder(s) continue on the next run.")
            return {"__paused__": {"remaining": len(folders) - i, "next": i}}
        events.append((cfg.parser_name, f))
        g = gates.get((cfg.parser_name, i))
        if g is not None and not g.wait(10): raise RuntimeError("test timeout")
    return {}
dockmod.core_run_parser = fake_run

def pump(cond, secs=6.0):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond(): return True
        time.sleep(0.02)
    return cond()

def mk(name, fmt, folders):
    return Core(parser_name=name, output_format=fmt, db_path=os.path.join(os.getcwd(), "x.db"),
                output_dir=os.getcwd(), folder_paths=[["Inbox", name, f] for f in folders])

mgr = EmailParserManager(); mgr._housekeeping = lambda: None
logs = []; mgr.log.connect(logs.append)
mgr.add_parser(mk("Mon", "db", ["A", "B", "C", "D"]), name="Mon")
mgr.add_parser(mk("Mon2", "db", ["X"]), name="Mon2")
mgr.add_parser(mk("Prod", "txt", ["P"]), name="Prod")
for p in mgr.parsers():
    if p.timer: p.timer.stop()
mon, mon2, prod = mgr.parsers()
check("production = file export, monitoring = database", mgr.is_production(prod) and not mgr.is_production(mon))
dock = EmailParsersDock(mgr); dock.show()
pill = lambda i: dock._cards[i]._status_pill.text()
check("cards start idle", [pill(i) for i in range(3)] == ["idle"] * 3)

# 1. monitoring run is busy in folder B; a monitoring and then a production parser queue up
gates[("Mon", 1)] = threading.Event()
mgr.run_now(0)
check("monitoring run reaches folder B", pump(lambda: ("Mon", "B") in events))
check("card shows running", pump(lambda: pill(0).startswith("running")), pill(0))
mgr.run_now(1); mgr.run_now(2)
check("waiting parsers show 'waiting'", pump(lambda: pill(1) == "waiting" and pill(2) == "waiting"), (pill(1), pill(2)))
dock.reload()                                   # e.g. Configure OK rebuilds the cards
check("status kept when the cards are rebuilt", pill(0).startswith("running") and pill(2) == "waiting", (pill(0), pill(2)))

# 2. folder B finishes -> Mon gives way before folder C; Prod runs before Mon2 and before Mon continues
gates[("Mon", 1)].set()
check("monitoring run pauses between folders", pump(lambda: any("Pausing for a waiting parser" in m for m in logs)))
check("production runs next", pump(lambda: ("Prod", "P") in events))
pump(lambda: not mgr._pending, 8)
order = [e for e in events]
i_prod = order.index(("Prod", "P"))
check("production ran before the other monitoring parser", ("Mon2", "X") in order and order.index(("Mon2", "X")) > i_prod, order)
check("monitoring run carried on afterwards (C and D read)", order.index(("Mon", "C")) > i_prod and ("Mon", "D") in order, order)
check("resumed run carries on from folder C (A, B read once)", [e for e in order if e[0] == "Mon"] == [("Mon", f) for f in "ABCD"], order)
check("all finished: cards show ok", pump(lambda: [pill(i) for i in range(3)] == ["✓ ok"] * 3), [pill(i) for i in range(3)])
check("ok tooltip has last run time", "Last run" in dock._cards[2]._status_pill.toolTip())

# 3. no production waiting -> monitoring runs straight through
events.clear(); mgr.run_now(0); pump(lambda: not mgr._pending)
check("without production waiting: no pause", [e[1] for e in events] == ["A", "B", "C", "D"] and
      sum("Pausing" in m for m in logs) == 1, events)

for p in mgr.parsers():
    if p.timer: p.timer.stop()
print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)

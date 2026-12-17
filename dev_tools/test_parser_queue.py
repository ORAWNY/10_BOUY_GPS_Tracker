"""Run queue: one entry per parser (no pile-up during a long run) and the one-shot 'reload all emails'
saved as off as soon as it starts. Uses a fake parser run (never touches Outlook).
Usage (repo root, offscreen):  dev_tools/test_parser_queue.py"""
import os, sys, time, threading
sys.path.insert(0, os.getcwd())
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication(sys.argv)
from utils.Email_parser.email_parser_core import EmailParserConfig as Core
from utils.Email_parser import email_parsers_dock as dockmod
from utils.Email_parser.email_parsers_dock import EmailParserManager

fails = []
def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else "")); cond or fails.append(name)

release = {}                     # parser name -> threading.Event (run blocks until set)
started = []
def fake_run(cfg, logger=None, on_state_reset=None, should_yield=None, start_folder=0):
    started.append(cfg.parser_name)
    if cfg.reset_state_before_run:          # what the core does on a 'reload all emails' run
        cfg.reset_state_before_run = False
        if on_state_reset: on_state_reset()
    ev = release.setdefault(cfg.parser_name, threading.Event())
    if not ev.wait(10): raise RuntimeError("test timeout")
    if cfg.parser_name == "Boom": raise ValueError("parser failed")
dockmod.core_run_parser = fake_run

def pump(cond, secs=5.0):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond(): return True
        time.sleep(0.02)
    return cond()

mgr = EmailParserManager()
logs, saves = [], []
mgr.log.connect(logs.append); mgr.settings_changed.connect(lambda: saves.append(time.time()))
for n in ("Slow", "Fast", "Boom"):
    mgr.add_parser(Core(parser_name=n, db_path=os.path.join(os.getcwd(), "x.db"), folder_paths=[["Inbox", n]]), name=n)
for p in mgr.parsers():
    if p.timer: p.timer.stop()
mgr._housekeeping = lambda: None

# 1. a long run: repeated ticks for the same parser are skipped, not queued
mgr.parsers()[0].core.reset_state_before_run = True
check("first run queued", mgr.run_now(0) is True)
check("long run started", pump(lambda: "Slow" in started))
check("reload switched off and SAVED while the run is still going", pump(lambda: bool(saves)) and
      mgr.parsers()[0].core.reset_state_before_run is False and not release["Slow"].is_set())
again = [mgr.run_now(0, force_refresh=False) for _ in range(5)]
check("5 timer ticks during the run are skipped", again == [False] * 5)
check("skip is logged clearly", sum("Still running or waiting" in m for m in logs) == 5)
check("other parser can still queue (once)", mgr.run_now(1) is True and mgr.run_now(1) is False)
check("…but waits behind the running one", "Fast" not in started)

# 2. when the long run ends the waiting one runs, then both can be queued again
release["Slow"].set()
check("queued parser runs after the long one", pump(lambda: "Fast" in started))
release["Fast"].set()
check("nothing pending afterwards", pump(lambda: not mgr._pending))
check("runs again on the next tick", mgr.run_now(0) is True)
check("only one copy of each ran", pump(lambda: started.count("Slow") == 2) and started.count("Fast") == 1, started)
release["Slow"].set(); pump(lambda: not mgr._pending)

# 3. a failing run frees its queue slot
release["Boom"] = threading.Event(); release["Boom"].set()
mgr.run_now(2); check("failed run frees its slot", pump(lambda: not mgr._pending) and mgr.run_now(2) is True)
pump(lambda: not mgr._pending)
check("error logged", any("[Boom] ERROR" in m for m in logs))

# 4. removing a parser while another waits does not run the wrong one
release["Slow"] = threading.Event(); release["Fast"] = threading.Event()
mgr.run_now(0); pump(lambda: started.count("Slow") == 3); mgr.run_now(1)
mgr.remove_parser(0)                          # 'Fast' is now at index 0
release["Slow"].set(); release["Fast"].set()
check("queued parser still runs as itself after a removal", pump(lambda: started.count("Fast") == 2), started[-3:])
pump(lambda: not mgr._pending)

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)

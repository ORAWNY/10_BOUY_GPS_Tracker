"""Checks for the long-running health features (scratch copies only; no Outlook).

Run:  set QT_QPA_PLATFORM=offscreen
      .venv/Scripts/python.exe dev_tools/test_long_run.py <db copy> <scratch dir>

1. Parser state DB: old DBs get a 'seen' column; keys / processed ids older than STATE_KEEP_DAYS and
   export-log rows older than EXPORT_LOG_KEEP_DAYS are pruned; recent ones are kept.
2. Project page memory window: only the last N days are in memory, availability and "first data"
   still use the full history, picking an older start date loads older rows, new rows arrive
   incrementally, a full reload slides the window.
3. Memory safety net: restarts above the limit only when no parser runs, never twice in 6 h.
4. Nightly tidy-up runs ANALYZE / optimize / checkpoint on the database.
"""
import os, shutil, sqlite3, sys, time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
src_db, scratch = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
shutil.rmtree(scratch, ignore_errors=True)
os.makedirs(scratch)
fails = 0


def check(ok, name, extra=""):
    global fails
    fails += 0 if ok else 1
    print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" else ""), flush=True)


# ---------------------------------------------------------------- 1. state DB pruning
from utils.Email_parser import email_parser_core as core
sd = os.path.join(scratch, "state")
os.makedirs(sd)
old = os.path.join(sd, ".email_parser_state_p.db")
with sqlite3.connect(old) as c:   # a state DB from before this version
    c.execute("CREATE TABLE exports (folder_tag TEXT NOT NULL, key TEXT NOT NULL, PRIMARY KEY(folder_tag, key))")
    c.execute("CREATE TABLE processed_messages (folder_tag TEXT NOT NULL, entry_id TEXT NOT NULL, "
              "PRIMARY KEY(folder_tag, entry_id))")
    c.executemany("INSERT INTO exports VALUES(?,?)", [("F", f"k{i}") for i in range(50)])
    c.executemany("INSERT INTO processed_messages VALUES(?,?)", [("F", f"e{i}") for i in range(50)])
conn = core._open_state_db(sd, "p")
cols = [r[1] for r in conn.execute("PRAGMA table_info(exports)")]
check("seen" in cols and conn.execute("SELECT COUNT(*) FROM exports WHERE seen IS NULL").fetchone()[0] == 0,
      "old state DB migrated (seen column filled)")
old_s = "2025-01-01 00:00:00"
conn.execute("UPDATE exports SET seen=? WHERE key IN ('k1','k2','k3')", (old_s,))
conn.execute("UPDATE processed_messages SET seen=? WHERE entry_id IN ('e1','e2')", (old_s,))
conn.execute("INSERT INTO export_log(written, folder_tag, file_name) VALUES (?, 'F', 'old.txt')", (old_s,))
conn.execute("INSERT INTO export_log(written, folder_tag, file_name) VALUES (datetime('now'), 'F', 'new.txt')")
conn.commit()
core._index_mark(conn, "F", "fresh")
core._mark_processed_id(conn, "F", "fresh")
conn.commit()
res = core._prune_state_db(conn, os.path.join(sd, ".email_parser_state_p.db"), force=True)
check(res == {"exports": 3, "processed_messages": 2, "export_log": 1}, "old rows pruned, recent kept", res)
check(conn.execute("SELECT COUNT(*) FROM exports").fetchone()[0] == 48 and
      conn.execute("SELECT seen FROM exports WHERE key='fresh'").fetchone()[0] is not None,
      "new keys carry a date")
again = core._prune_state_db(conn, os.path.join(sd, ".email_parser_state_p.db"))
check(again == {}, "pruning runs at most once a day")
conn.close()

# ---------------------------------------------------------------- 2. memory window
db = os.path.join(scratch, "copy.db")
s_ = sqlite3.connect(f"file:{src_db}?mode=ro&immutable=1", uri=True)
d_ = sqlite3.connect(db)
s_.backup(d_)
s_.close(); d_.close()
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication(sys.argv)
import pandas as pd
import Create_tabs as CT
CT.memory_days = lambda: 30
T = "Inbox_Ecowende_L3"
with sqlite3.connect(db) as c:
    n_all = c.execute(f'SELECT COUNT(*) FROM "{T}"').fetchone()[0]
    first = c.execute(f'SELECT MIN(received_time) FROM "{T}"').fetchone()[0]
t0 = time.perf_counter()
tab = CT.TableTab(db, T)
print(f"  page built in {time.perf_counter() - t0:.1f}s, {len(tab.df)} of {n_all} rows in memory")
dmin = tab.df[tab.datetime_col].min()
check(tab._windowed and len(tab.df) < n_all and dmin >= pd.Timestamp.now().normalize() - pd.Timedelta(days=31),
      "only the last 30 days in memory", f"{len(tab.df)}/{n_all}, oldest {dmin}")
check(len(tab._history_times()) == n_all, "full history timestamps kept for availability", len(tab._history_times()))
a = tab.availability()
check(a is not None and a.start <= pd.Timestamp(first) + pd.Timedelta(minutes=1),
      "availability 'since start' covers the whole history", a and a.start)
tab._refresh_overview()
check(tab.ov_start_val.text().startswith(first[:10]), "'Start date' is the first reading ever",
      tab.ov_start_val.text())
# a new row arrives -> incremental
cols = [r[1] for r in sqlite3.connect(db).execute(f'PRAGMA table_info("{T}")')]
new_t = (pd.Timestamp.now() + pd.Timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S")
with sqlite3.connect(db) as c:
    c.execute(f'INSERT INTO "{T}" (subject, sender, received_time) VALUES (?,?,?)', ("t", "t", new_t))
n_before = len(tab.df)
reloads = []
orig_reload = tab.reload_df_light
tab.reload_df_light = lambda: (reloads.append(1), orig_reload())
tab.refresh_incremental()
check(len(tab.df) == n_before + 1 and not reloads, "new row added without a full reload", len(tab.df) - n_before)
check(len(tab._history_times()) == n_all + 1, "history updated with the new row")
# older start date -> load on demand
tab.start_date_edit.setDate(tab.start_date_edit.date().addDays(-60))
app.processEvents()
tab.on_date_time_changed()
check(tab._user_extended and len(tab.df) > n_before + 1, "older start date loads the older rows", len(tab.df))
# full reload every few hours slides the window (and keeps a user's extension)
n_r = len(reloads)
tab._last_full_reload -= CT.FULL_RELOAD_EVERY_S + 1
tab.refresh_incremental()
check(len(reloads) == n_r + 1 and tab._user_extended, "full reload after the interval, extension kept")
tab.reload_df_light = orig_reload

# ---------------------------------------------------------------- 3. memory safety net + 4. tidy-up
import gui
from PyQt6.QtCore import QSettings as _QS
ini = os.path.join(scratch, "settings.ini")
gui.QSettings = lambda *a, **k: _QS(ini, _QS.Format.IniFormat)
logs, restarts = [], []
busy = [True]
fake = SimpleNamespace(
    guard=SimpleNamespace(restart_on_high_memory=True, memory_limit_mb=1, nightly_maintenance=True),
    parser_mgr=SimpleNamespace(is_busy=lambda: busy[0]), activity=SimpleNamespace(log=logs.append),
    project_path="", db_path=db, _maint_result=None, _mem_wait_logged=False, _restarting=False,
    _save_project_to_path=lambda p: None, _process_memory_mb=gui.MainWindow._process_memory_mb,
    _start_db_maintenance=lambda p: None)
fake._restart_self = lambda reason, throttle_sec=10: (restarts.append(reason), setattr(fake, "_restarting", False))
mb = gui.MainWindow._process_memory_mb()
check(mb > 50, "process memory measured", f"{mb:.0f} MB")
gui.MainWindow._health_tick(fake)
check(not restarts and any("after the current parser run" in l for l in logs), "no restart while a parser runs")
busy[0] = False
gui.MainWindow._health_tick(fake)
check(restarts == ["high_memory"], "restart once the parser is idle", restarts)
s = _QS(ini, _QS.Format.IniFormat)
s.setValue("guard/last_restart_reason", "high_memory")
s.setValue("guard/last_restart_ts", __import__("PyQt6.QtCore", fromlist=["QDateTime"]).QDateTime.currentDateTime()
           .toString("yyyy-MM-dd HH:mm:ss"))
fake._mem_wait_logged = False
gui.MainWindow._health_tick(fake)
check(restarts == ["high_memory"] and any("not restarting again" in l for l in logs), "never twice within 6 h")
# tidy-up (run the worker directly)
fake2 = SimpleNamespace(activity=SimpleNamespace(log=logs.append), _maint_result=None)
gui.MainWindow._start_db_maintenance(fake2, db)
for _ in range(600):
    if fake2._maint_result:
        break
    time.sleep(0.1)
check(bool(fake2._maint_result) and "done" in fake2._maint_result, "nightly tidy-up runs", fake2._maint_result)
with sqlite3.connect(db) as c:
    check(c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='sqlite_stat1'").fetchone()[0] == 1,
          "ANALYZE statistics written")

print("\nALL PASS" if not fails else f"\n{fails} FAILED")
sys.stdout.flush()
os._exit(1 if fails else 0)

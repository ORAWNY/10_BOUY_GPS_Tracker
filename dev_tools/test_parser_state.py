"""Offline checks for parser state handling (no Outlook needed).

1. Pointing a parser at a NEW database back-fills each folder (old checkpoint ignored).
2. Header names that differ only by case ('COL5' vs 'col5') reuse the same SQLite column.
3. An email that fails to write holds the checkpoint so it is retried next run.

Run:  .venv/Scripts/python.exe dev_tools/test_parser_state.py
"""
import json, os, sqlite3, sys, tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from utils.Email_parser import email_parser_core as core

tmp = tempfile.mkdtemp(prefix="parser_state_")
SENDER = "logger@example.com"
FOLDER = ["Inbox", "Logger Data", "SEAI", "L1"]
TABLE = core._table_name_from_path(FOLDER)
fails = 0


def check(name, ok, extra=""):
    global fails
    fails += 0 if ok else 1
    print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra else ""))


def lookup(cols):
    p = os.path.join(tmp, "lookup.json")
    json.dump({"senders": {SENDER: {"formats": {"S": {"columns": cols}}}}}, open(p, "w"))
    return p


def msgs(n):
    """n emails, 10 minutes apart, newest first (like Outlook)."""
    out = []
    for i in range(n):
        mm = 10 * i
        t = f"2026-12-14 {10 + mm // 60:02d}:{mm % 60:02d}:00"
        out.append(SimpleNamespace(subject=f"m{i}", sender=SENDER, received_time=t, entry_id=f"id{i}",
                                   body=f"#S,{i},1,{i * 2},52.7{i},3.8{i}\n"))
    return sorted(out, key=lambda m: m.received_time, reverse=True)


MAIL = []
core._webhook_iter_messages = lambda cfg, tag, cutoff, logger: [
    m for m in MAIL if cutoff is None or m.received_time >= f"{cutoff:%Y-%m-%d %H:%M:%S}"]


def run(db, look, **kw):
    cfg = core.EmailParserConfig.from_dict(dict(
        parser_name="state_test", output_format="db", db_path=db, folder_paths=[FOLDER],
        lookup_path=look, state_dir=tmp, webhook_enabled=True, webhook_url="http://x",
        lookback_hours=0, quiet=False, **kw))
    log = []
    core.run_parser(cfg, logger=log.append)
    return log


def rows(db, col="*"):
    with sqlite3.connect(db) as c:
        return c.execute(f'SELECT {col} FROM "{TABLE}" ORDER BY received_time').fetchall()


look = lookup(["Log_no", "C_S", "COL5", "Lat", "Lon"])
# --- 1. new database is back-filled
MAIL[:] = msgs(6)
dbA, dbB = os.path.join(tmp, "A.db"), os.path.join(tmp, "B.db")
run(dbA, look)
check("first run fills A", len(rows(dbA)) == 6, len(rows(dbA)))
MAIL[:] = msgs(8)
log = run(dbB, look)
check("new DB B back-filled (all 8, not just 2 new)", len(rows(dbB)) == 8, len(rows(dbB)))
check("back-fill is logged", any("New output for" in s for s in log))
run(dbA, look)
check("switching back to A adds only the 2 missing rows (no duplicates)", len(rows(dbA)) == 8, len(rows(dbA)))
log = run(dbA, look)
check("normal next run on A reads nothing new", len(rows(dbA)) == 8 and not any("New output" in s for s in log))

# --- 2. case-only header rename reuses the column
look2 = lookup(["Log_no", "C_S", "col5", "Lat", "Lon"])
MAIL[:] = msgs(9)
log = run(dbA, look2)
with sqlite3.connect(dbA) as c:
    cols = [r[1] for r in c.execute(f'PRAGMA table_info("{TABLE}")')]
check("'col5' written into existing 'COL5' column", len(rows(dbA)) == 9 and
      [x.lower() for x in cols].count("col5") == 1, cols)
check("no write errors", not any("write_error" in s for s in log), [s for s in log if "write" in s])
check("_uniquify is case-insensitive", core._uniquify(["COL5", "col5"]) == ["COL5", "col5_2"],
      core._uniquify(["COL5", "col5"]))

# --- 3. a failed write holds the checkpoint
MAIL[:] = msgs(12)
orig = core._ensure_table_with_columns
calls = {"n": 0}


def flaky(cur, table, cols):
    calls["n"] += 1
    if calls["n"] == 2:  # second email of the run (newest first) fails
        raise sqlite3.OperationalError("simulated failure")
    return orig(cur, table, cols)


core._ensure_table_with_columns = flaky
log = run(dbA, look2)
core._ensure_table_with_columns = orig
held = [s for s in log if "Checkpoint held" in s]
check("checkpoint held after a failed write", bool(held), held)
run(dbA, look2)
check("failed email retried on the next run (12 rows)", len(rows(dbA)) == 12, len(rows(dbA)))


# --- 4. one-shot reload: no duplicates, option unticks itself
cfg = core.EmailParserConfig.from_dict(dict(
    parser_name="state_test", output_format="db", db_path=dbA, folder_paths=[FOLDER], lookup_path=look2,
    state_dir=tmp, webhook_enabled=True, webhook_url="http://x", lookback_hours=0, quiet=False,
    reset_state_before_run=True))
core.run_parser(cfg)
check("reload-all run adds no duplicate rows", len(rows(dbA)) == 12, len(rows(dbA)))
check("reload-all option unticks itself", cfg.reset_state_before_run is False)

with sqlite3.connect(os.path.join(tmp, ".email_parser_state_state_test.db")) as _s:
    _n = _s.execute("select count(*) from processed_messages where folder_tag=?", (TABLE,)).fetchone()[0]
check("already-stored emails are marked read (not re-read every run)", _n == 12, _n)

print("\nALL PASS" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)

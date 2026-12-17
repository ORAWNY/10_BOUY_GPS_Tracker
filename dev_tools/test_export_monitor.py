"""Offline checks for the TXT export log + the "TXT exports" monitor page (no Outlook needed).

Run:  set QT_QPA_PLATFORM=offscreen
      .venv/Scripts/python.exe dev_tools/test_export_monitor.py <scratch dir> [--shots]

1. A TXT run writes one export_log row per file: email folder, export type (file prefix,
   SBC1 -> MA and MW), data time from the line, lines, empty emails, FTP result.
2. state_db_path(cfg) finds the same state DB the run used.
3. export_monitor.load/summarize: per folder + type rows, availability, files on disk that
   pre-date the log get their folder from the log, folders with no exports are listed.
4. The page builds, selects a row and draws the chart (screenshot with --shots).
"""
import json, os, shutil, sqlite3, sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
import pandas as pd
from utils.Email_parser import email_parser_core as core

scratch = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(ROOT, "_scratch_export_test")
shots = "--shots" in sys.argv
shutil.rmtree(scratch, ignore_errors=True)
os.makedirs(scratch)
for k in ("BUOY_STATE_DIR", "BUOY_PROJECT_DIR"):
    os.environ.pop(k, None)
fails = 0


def check(ok, name, extra=""):
    global fails
    fails += 0 if ok else 1
    print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" else ""))


SENDER = "sbc@example.com"
LOOK = os.path.join(scratch, "lookup.json")
json.dump({"senders": {SENDER: {"formats": {"D": {"label_map": {}}}}}}, open(LOOK, "w"))
SBC1 = ["Inbox", "Ecowende", "SBC1"]
L1 = ["Inbox", "Ecowende", "L1"]
QUIET = ["Inbox", "Ecowende", "L2"]
now = pd.Timestamp.now().floor("10min")


def d_line(kind, t):
    return f"#D,1599,##,EW1,SBC1W,K1,K1,{kind},{kind},{t:%y%m%d%H%M%S},Battery,12.0,W2,1.8,**"


def mails_for(tag):
    out = []
    for i in range(1, 37):                              # 6 hours, every 10 min
        t = now - pd.Timedelta(minutes=10 * i)
        rec = (t + pd.Timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S")
        if tag == core._table_name_from_path(SBC1):
            if i == 5:
                continue                                # one MW missing
            out.append(SimpleNamespace(subject="s", sender=SENDER, received_time=rec, entry_id=f"w{i}",
                                       body=d_line("MW", t) + "\n"))
            if i % 2 == 0:                              # MA every 20 min
                out.append(SimpleNamespace(subject="s", sender=SENDER, received_time=rec, entry_id=f"a{i}",
                                           body=d_line("MA", t) + "\n"))
        elif tag == core._table_name_from_path(L1):
            body = "" if i == 3 else d_line("L1", t) + "\n"     # one empty email
            out.append(SimpleNamespace(subject="s", sender=SENDER, received_time=rec, entry_id=f"l{i}", body=body))
    return sorted(out, key=lambda m: m.received_time, reverse=True)


core._webhook_iter_messages = lambda cfg, tag, cutoff, logger: mails_for(tag)


class FakeFTP:
    def __init__(self, cfg, logger=None): pass
    def test_connection(self): return True, ""
    def upload(self, local, remote):
        if remote.startswith("MA") and int(remote[8:10]) % 3 == 0:
            raise OSError("550 denied")
    def close(self): pass


core.FTPSession = FakeFTP
OUT = os.path.join(scratch, "exports", "Ecowende_Testing")
os.makedirs(OUT)
# a file written before the export log existed (older software): known on disk only
old_t = now - pd.Timedelta(minutes=370)
open(os.path.join(OUT, f"MW{old_t:%y%m%d%H%M%S}.txt"), "w").write(d_line("MW", old_t) + "\n")

cfg = core.EmailParserConfig.from_dict(dict(
    parser_name="Ecowende_Production", output_format="txt", output_dir=OUT, use_local_output=True,
    use_ftp_output=True, folder_paths=[SBC1, L1, QUIET], lookup_path=LOOK, webhook_enabled=True,
    webhook_url="http://x", lookback_hours=0, filename_pattern="(M2)(payload_datetime)", file_granularity="email"))
log = []
core.run_parser(cfg, logger=log.append)

# 1-2. export log
db = core.state_db_path(cfg)
check(os.path.isfile(db), "state_db_path() finds the state DB the run wrote", db)
with sqlite3.connect(db) as c:
    rows = c.execute("SELECT folder, file_type, file_name, data_time, lines, empty, ftp FROM export_log").fetchall()
types = sorted({(r[0], r[1]) for r in rows})
print("types:", types)
check({t for t in types if t[1] in ("MW", "MA", "L1")} == {("Inbox > Ecowende > SBC1", "MW"),
                                                          ("Inbox > Ecowende > SBC1", "MA"),
                                                          ("Inbox > Ecowende > L1", "L1")},
      "export types per folder (SBC1 -> MA + MW, L1 -> L1)")
n_files = len([f for f in os.listdir(OUT) if f.endswith(".txt")])
check(len(rows) == n_files - 1, "one log row per file written (old file not logged)", f"{len(rows)} rows, {n_files} files")
mw = [r for r in rows if r[1] == "MW"]
check(mw and all(r[3] == core.ts12_to_iso(r[2][2:14]) for r in mw), "data time taken from the line", mw[:1])
check(sum(r[5] for r in rows) == 1, "empty email logged", [r for r in rows if r[5]])
check({r[6] for r in rows} == {"ok", "failed"} and all(r[1] == "MA" for r in rows if r[6] == "failed"),
      "FTP result logged (ok / failed)", sorted({(r[1], r[6]) for r in rows}))

# 3. monitor data
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication(sys.argv)
from utils import export_monitor as em
em.set_hooks(sources=lambda: [("Ecowende_Production", cfg)], save=lambda: None)
df, folders = em.load(em.file_sources(), now - pd.Timedelta(days=2))
summ = em.summarize(df, folders, now - pd.Timedelta(days=1), pd.Timestamp.now())
by = {(r["folder"], r["type"]): r for r in summ}
print("rows:", [(k, r["files"], r["avail"].text() if r["avail"] else None, r["level"]) for k, r in by.items()])
mwr = by.get(("Inbox > Ecowende > SBC1", "MW"))
mar = by.get(("Inbox > Ecowende > SBC1", "MA"))
check(mwr is not None and mar is not None, "summary has SBC1 MW and MA rows")
check(("Inbox > Ecowende > L1", "L1") in by and ("Inbox > Ecowende > L1", "(no prefix)") in by,
      "L1 type + the empty email's unprefixed file shown separately")
check(mwr and mwr["last_file"] == f"MW{now - pd.Timedelta(minutes=10):%y%m%d%H%M%S}.txt", "last file is the newest",
      (mwr or {}).get("last_file"))
check(bool(mwr and mwr["interval_s"] == 600 and mar and mar["interval_s"] == 1200),
      "intervals auto-detected (10 / 20 min)", ((mwr or {}).get("interval_s"), (mar or {}).get("interval_s")))
check(bool(mwr and mwr["files"] == 36), "MW files incl. the pre-log file on disk", (mwr or {}).get("files"))
check(bool(mwr and 90 < mwr["avail"].pct < 100), "MW availability shows the missing file", mwr and mwr["avail"].text())
check(bool(mar and mar["ftp_failed"] > 0), "FTP failures counted", (mar or {}).get("ftp_failed"))
check(bool(mwr and mwr["delay_s"] is not None), "export delay measured", (mwr or {}).get("delay_s"))
check(not any(r["folder"] == "" for r in summ), "disk-only file gets its folder from the log")
quiet = by.get(("Inbox > Ecowende > L2", "—"))
check(quiet is not None and quiet["level"] == "none", "folder with no exports is listed")

# 4. page
page = em.ExportMonitorPage()
qss = os.path.join(ROOT, "resource", "styles", "dark.qss")
if os.path.isfile(qss):
    app.setStyleSheet(open(qss, encoding="utf-8").read())
page.resize(1500, 800)
page.show()
app.processEvents()
page.refresh()
app.processEvents()
check(page.table.rowCount() == len(summ), "page lists every row", page.table.rowCount())
for r in range(page.table.rowCount()):
    if page.table.item(r, 2).text() == "MW":
        page.table.selectRow(r)
app.processEvents()
check(page.files.rowCount() > 30, "recent files listed for the selected type", page.files.rowCount())
check(len(page.fig.axes) == 1 and len(page.fig.axes[0].patches) >= 1, "availability chart drawn")
if shots:
    page.grab().save(os.path.join(scratch, "export_monitor.png"))
    print("shot:", os.path.join(scratch, "export_monitor.png"))
page.cmb_period.setCurrentIndex(0)
app.processEvents()
check(page.table.rowCount() == len(summ), "period change refreshes")

print("\nALL PASS" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)

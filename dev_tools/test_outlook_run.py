import json, os, sys, threading, time, subprocess, glob, shutil
sys.path.insert(0, os.getcwd())
sp = sys.argv[1]
from utils.Email_parser import email_parser_core as core
d = json.load(open(r"D:\04_Met_Ocean\01_Client_Projects\06_Monitoring\Monitoring_all_buoy_Project.bouyproj.json", encoding="utf-8"))
c = dict(d["email_parsers"]["parsers"][0]["core"])
test_db = os.path.join(sp, "outlook_run_test.db"); shutil.copy(sys.argv[2], test_db)
state = os.path.join(sp, "outlook_run_state"); shutil.rmtree(state, ignore_errors=True); os.makedirs(state)
c.update(db_path=test_db, state_dir=state, folder_paths=c["folder_paths"][:3], manual_from="2026-10-13 00:00:00",
         auto_run=False, quiet=False, parser_name="test_run")
cfg = core.EmailParserConfig.from_dict(c)
logdir = os.path.join(os.environ["TEMP"], "Outlook Logging")
def etls(): return set(glob.glob(os.path.join(logdir, "OUTLOOK_*.etl")))
def pids():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq OUTLOOK.EXE", "/NH", "/FO", "CSV"], capture_output=True, text=True).stdout
    return [l.split(",")[1].strip('"') for l in out.splitlines() if "OUTLOOK" in l.upper()]
before = etls(); print("Outlook PIDs before:", pids())
for run in (1, 2, 3):
    res = {}
    def work():
        t0 = time.time()
        try:
            r = core.run_parser(cfg, logger=lambda s: print("   ", s[:150].encode("ascii","replace").decode()) if run == 1 else None)
            res["r"] = {k: v for k, v in r.items()}
        except Exception as e:
            res["err"] = repr(e)
        res["t"] = time.time() - t0
    th = threading.Thread(target=work); th.start(); th.join()   # new thread each run, like QThreadPool
    print(f"run {run}: {res.get('t',0):.1f}s", res.get("err") or res.get("r"), "| Outlook PIDs:", pids())
    time.sleep(5)
print("new Outlook log files during test:", len(etls() - before))

import os, sys, time, tempfile
sys.path.insert(0, os.getcwd())
from utils.Email_parser import email_parser_core as core, email_parser_outlook as ol
root = tempfile.mkdtemp(dir=sys.argv[1])
out = os.path.join(root, "out"); os.makedirs(out); os.makedirs(os.path.join(out, "sub"))
old = time.time() - 10 * 86400
def mk(path, age=None):
    open(path, "w").write("x")
    if age: os.utime(path, (age, age))
for n in ["a.txt", "b.csv", "c.vrf", "keep.db", "keep.json"]: mk(os.path.join(out, n), old)
mk(os.path.join(out, "new.txt")); mk(os.path.join(out, "sub", "deep.txt"), old)
logs = []
cfg = core.EmailParserConfig(output_format="txt", output_dir=out, use_local_output=True, local_retention_days=7, folder_paths=[])
core._cleanup_local_output(cfg, logs.append)
print("left:", sorted(os.listdir(out)), "| sub:", os.listdir(os.path.join(out, "sub")))
print("log:", logs)
# throttle: second call within the hour does nothing
mk(os.path.join(out, "a.txt"), old); core._cleanup_local_output(cfg, logs.append); print("throttled, a.txt kept:", os.path.exists(os.path.join(out, "a.txt")))
# guard: output folder that is a BDC source folder is never cleaned
core._LAST_OUTPUT_CLEANUP.clear()
cfg2 = core.EmailParserConfig(output_format="txt", output_dir=out, use_local_output=True, local_retention_days=7, bdc_backup_folder=out)
core._cleanup_local_output(cfg2); print("source-folder guard, a.txt kept:", os.path.exists(os.path.join(out, "a.txt")))
# 0 = never
cfg3 = core.EmailParserConfig(output_format="txt", output_dir=out, use_local_output=True, local_retention_days=0)
core._cleanup_local_output(cfg3); print("days=0, a.txt kept:", os.path.exists(os.path.join(out, "a.txt")))
# config round trip
print("roundtrip:", core.EmailParserConfig.from_dict(cfg.to_dict()).local_retention_days, core.EmailParserConfig.from_dict({}).local_retention_days)
# Outlook Logging cleanup with a fake TEMP
t = os.path.join(root, "temp"); lg = os.path.join(t, "Outlook Logging"); os.makedirs(lg)
mk(os.path.join(lg, "OUTLOOK_old.etl"), old); mk(os.path.join(lg, "OUTLOOK_new.etl")); mk(os.path.join(lg, "other.txt"), old)
locked = open(os.path.join(lg, "OUTLOOK_locked.etl"), "w"); locked.write("x"); locked.flush(); os.utime(locked.name, (old, old))
os.environ["TEMP"] = t
print("etl cleanup:", ol.cleanup_outlook_logging(2.0), sorted(os.listdir(lg)))
print("throttled:", ol.cleanup_outlook_logging(2.0))

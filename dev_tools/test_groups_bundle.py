"""usage: test_groups_bundle.py <repo> <live project folder> <scratch dir>
Offline test of groups + parser packages + project bundles on scratch copies (never touches the live project)."""
import json, os, sys, shutil, sqlite3, zipfile
repo, live, scratch = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, repo)
from utils import project_context as pc, project_bundle as pb

def imm_copy(src, dst):
    s = sqlite3.connect(f"file:{src}?mode=ro&immutable=1", uri=True); d = sqlite3.connect(dst); s.backup(d); d.close(); s.close()

# --- fake project on scratch (copies of the live files)
proj = os.path.join(scratch, "srcproj"); shutil.rmtree(proj, ignore_errors=True); os.makedirs(os.path.join(proj, "alerts"))
obj = json.load(open(os.path.join(live, "All_Buoy_Monitoring_2026.bouyproj.json"), encoding="utf-8"))
dbname = "Monitoring all buoys 14122026.db"
imm_copy(os.path.join(live, dbname), os.path.join(proj, dbname))   # read-only (immutable) copy of the live DB
imm_copy(os.path.join(live, ".email_parser_state_monitoring_all_buoys_11122026.db"), os.path.join(proj, ".email_parser_state_monitoring_all_buoys_11122026.db"))
imm_copy(os.path.join(live, "alerts", "alerts_state.sqlite"), os.path.join(proj, "alerts", "alerts_state.sqlite"))
shutil.copy(os.path.join(live, "alerts", "alerts.json"), os.path.join(proj, "alerts", "alerts.json"))
dbp = os.path.join(proj, dbname)
for p in obj["email_parsers"]["parsers"]:
    p["core"]["db_path"] = dbp.replace("\\", "/"); p["core"]["state_dir"] = proj.replace("\\", "/")
    p["core"]["ftp_password"] = "SECRET"
obj["db_path"] = dbname
pfile = os.path.join(proj, "All_Buoy_Monitoring_2026.bouyproj.json"); json.dump(obj, open(pfile, "w"), indent=2)

# --- groups
pc.set_parser_folder_paths(pc.folder_paths_from_parsers_payload(obj["email_parsers"]))
c = sqlite3.connect(dbp); tables = [r[0] for r in c.execute("select name from sqlite_master where type='table' and name like 'Inbox%'")]; c.close()
groups = pc.table_groups(tables)
for g, ts in groups.items(): print("GROUP", g, [t.split("_")[-1] for t in ts])
assert set(groups) >= {"SEAI", "Magnora", "OceanWinds_B3", "OceanWinds_B4", "Ecowende"}, groups
pc.set_overrides({"Inbox_Logger_Data_SEAI_L8": "Magnora"}); assert "Inbox_Logger_Data_SEAI_L8" in pc.table_groups(tables)["Magnora"]; pc.set_overrides({})

# --- parser package round trip
pk = os.path.join(scratch, "p.hpparsers")
notes = pb.export_parsers(pk, obj["email_parsers"]); print("export notes:", notes)
z = zipfile.ZipFile(pk); print("package:", z.namelist())
data = json.loads(z.read("parsers.json")); core = data["parsers"][0]["core"]
assert core["ftp_password"] == "" and core["lookup_path"].startswith("{PROJECT}/lookups/") and core["db_path"] == ""
tgt = os.path.join(scratch, "otherpc"); shutil.rmtree(tgt, ignore_errors=True); os.makedirs(tgt)
new, n2 = pb.import_parsers(pk, lookups_dir=os.path.join(tgt, "lookups"), db_path=os.path.join(tgt, "x.db"),
                            existing_names=[obj["email_parsers"]["parsers"][0]["name"]])
c0 = new[0]["core"]; print("imported:", new[0]["name"], c0["lookup_path"], c0["db_path"], c0["auto_run"])
assert os.path.isfile(c0["lookup_path"]) and new[0]["name"].endswith("(2)") and c0["auto_run"] is False
assert len(c0["folder_paths"]) == len(obj["email_parsers"]["parsers"][0]["core"]["folder_paths"])
# re-import same lookup -> reused, not duplicated
new2, _ = pb.import_parsers(pk, lookups_dir=os.path.join(tgt, "lookups"), db_path="", existing_names=[])
assert new2[0]["core"]["lookup_path"] == c0["lookup_path"], (new2[0]["core"]["lookup_path"], c0["lookup_path"])

# --- project bundle round trip
bz = os.path.join(scratch, "b.hpproject")
notes = pb.export_project_bundle(bz, project_obj=obj, project_file_name=os.path.basename(pfile), project_dir=proj,
                                 db_path=dbp, progress=lambda m: print("  ..", m))
print("bundle notes:", notes); print("bundle:", [(i.filename, i.file_size) for i in zipfile.ZipFile(bz).infolist()])
dest = os.path.join(scratch, "unpacked"); shutil.rmtree(dest, ignore_errors=True)
pf, notes = pb.import_project_bundle(bz, dest); print("import notes:", notes)
o2 = json.load(open(pf)); core = o2["email_parsers"]["parsers"][0]["core"]
print("db_path", o2["db_path"], "| parser db", core["db_path"], "| lookup", core["lookup_path"], "| state", core["state_dir"])
assert o2["db_path"] == f"data/{dbname}" and os.path.isfile(core["db_path"]) and os.path.isfile(core["lookup_path"])
assert os.path.isfile(os.path.join(core["state_dir"], pb.state_db_name(core["parser_name"]))) and core["auto_run"] is False
a = sqlite3.connect(dbp); b = sqlite3.connect(core["db_path"])
for t in tables[:5]:
    q = f'select count(*) from "{t}"'; assert a.execute(q).fetchone() == b.execute(q).fetchone()
assert os.path.isfile(os.path.join(dest, "alerts", "alerts_state.sqlite"))
try:
    pb.import_project_bundle(bz, dest); raise SystemExit("non-empty dest accepted")
except ValueError: pass
# relink: a project copied by hand whose parser paths point at the other PC
o3 = json.load(open(pfile)); o3["email_parsers"]["parsers"][0]["core"]["lookup_path"] = "Z:/nowhere/OW_Lookup_10082026.json"
o3["email_parsers"]["parsers"][0]["core"]["db_path"] = "Z:/nowhere/" + dbname
shutil.copy(c0["lookup_path"], os.path.join(proj, "OW_Lookup_10082026.json"))
pl, rn = pb.relink_parsers(o3["email_parsers"], proj, dbp); print("relink:", rn)
assert pl["parsers"][0]["core"]["lookup_path"].endswith("srcproj/OW_Lookup_10082026.json")
print("ALL BUNDLE TESTS PASSED")

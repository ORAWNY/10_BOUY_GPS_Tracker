"""Benchmark the GUI-thread refresh cycle (ProjectsView + summary) on a DB copy. Usage: bench.py <repo> <db>"""
import sys, time, warnings, os
warnings.simplefilter("ignore")
repo, db = sys.argv[1], sys.argv[2]
sys.path.insert(0, repo); os.chdir(repo)
from PyQt6.QtWidgets import QApplication
app = QApplication(sys.argv)
from utils.time_settings import set_config
set_config(dayfirst=True)
import Create_tabs as CT
t0 = time.perf_counter(); pv = CT.ProjectsView(db); app.processEvents()
print(f"ProjectsView build      {time.perf_counter()-t0:6.2f}s  ({sum(1 for _ in pv.iter_tables())} tables)")
t0 = time.perf_counter(); pv.refresh_data_light(); print(f"refresh_data_light      {time.perf_counter()-t0:6.2f}s")
t0 = time.perf_counter()
for _n, page in pv.iter_tables():
    at = getattr(page, "alerts_tab", None)
    if at and hasattr(at, "evaluate_all"):
        try: at.evaluate_all(load_history=False)
        except TypeError: at.evaluate_all()
print(f"alerts evaluate_all     {time.perf_counter()-t0:6.2f}s")
sp = getattr(pv, "summary_page", None)
t0 = time.perf_counter(); sp.refresh_light_from_db(); print(f"summary light refresh   {time.perf_counter()-t0:6.2f}s")
t0 = time.perf_counter(); sp.refresh_from_db(); print(f"summary full refresh    {time.perf_counter()-t0:6.2f}s")
# what the summary shows
for t, row in sorted(sp._stats_cache.items())[:30]:
    print(f"   {t[:36]:36s} last={row.get('last_time_str')}  count={row.get('count')}")

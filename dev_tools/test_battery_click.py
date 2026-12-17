import sys, os
sys.path.insert(0, os.getcwd())
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox
app = QApplication([])
import utils.alerts.threshold_alert, utils.alerts.stale_alert  # register handlers
from utils.summary_page import SummaryPage, ROLE_BATTERY
opened = []
def fake_exec(self):
    opened.append((type(self).__name__, self.windowTitle(),
                   getattr(getattr(self, "range_combo", None), "currentText", lambda: "")(),
                   len(getattr(getattr(self, "host", None), "df", []) )))
    if hasattr(self, "_on_edit"):
        # also exercise the edit-thresholds path
        orig = QDialog.exec
    return 0
QDialog.exec = fake_exec
QMessageBox.warning = QMessageBox.critical = lambda *a, **k: opened.append(("MSG", a[1:3]))
page = SummaryPage(sys.argv[1]); page._state.columns = ["Project","Count","Since last","Alerts","Battery","Last DP"]; page._render_from_cache()
hdr = page._header_names(); bc = hdr.index("Battery")
n = 0
for r in range(page.table.rowCount()):
    it = page.table.item(r, bc)
    b = it.data(ROLE_BATTERY) if it else None
    if b:
        before = len(opened)
        page._on_cell_clicked(r, bc)
        print(page._table_name_from_row(r), [x[0] for x in b], "->", opened[before:])
        n += 1
print("rows with battery:", n)
from PyQt6 import QtGui
from PyQt6.QtCore import QPoint
from utils.summary_page import _BATT_HPAD, _BATT_GAP
page.table.resize(2000, 900); page.show()
for r in range(page.table.rowCount()):
    if page._table_name_from_row(r) != "Inbox_Logger_Data_SEAI_L8": continue
    b = page.table.item(r, bc).data(ROLE_BATTERY)
    rect = page.table.visualRect(page.table.model().index(r, bc))
    fm = page.table.fontMetrics(); x = rect.left() + 4
    for v, *_ in b:
        w = fm.horizontalAdvance(v) + 2*_BATT_HPAD
        gp = page.table.viewport().mapToGlobal(QPoint(x + w//2, rect.center().y()))
        QtGui.QCursor.pos = staticmethod(lambda gp=gp: gp)
        before = len(opened); page._on_cell_clicked(r, bc)
        print(v, "->", opened[before:][0][1].encode("ascii","replace"))
        x += w + _BATT_GAP
# edit-thresholds path
from utils.alerts.evaluator import load_specs
spec = [s for s in load_specs(page.db_path, "Inbox_Logger_Data_SEAI_L8") if s.kind == "Threshold"][0]
before = len(opened); page.configure_spec(spec); print("edit ->", opened[before:])

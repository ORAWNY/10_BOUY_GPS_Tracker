import sys, os
sys.path.insert(0, os.getcwd())
from PyQt6.QtWidgets import QApplication, QDialog
app = QApplication([])
import utils.alerts.threshold_alert, utils.alerts.stale_alert
from utils.summary_page import SummaryPage, ROLE_BATTERY
log = []
def fake_exec(self):
    log.append((type(self).__name__, len(self.host.df.columns) if hasattr(self, "host") else None,
                getattr(getattr(self, "host", None), "table_name", None)))
    if type(self).__name__ == "_ThresholdViewer":
        self._on_edit()
    return 0
QDialog.exec = fake_exec
page = SummaryPage(sys.argv[1]); page._state.columns = ["Project","Battery"]; page._render_from_cache()
for r in range(page.table.rowCount()):
    if page._table_name_from_row(r) == "Inbox_Logger_Data_SEAI_L8":
        page._on_cell_clicked(r, 1)
print(log)

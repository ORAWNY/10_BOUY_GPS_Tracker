"""Headless test of the Configure dialog + Configure headers window.

Usage (from the repo root):  set QT_QPA_PLATFORM=offscreen
    .venv\\Scripts\\python.exe dev_tools\\test_header_mapping.py <scratch_dir>

Works on a COPY of utils/Email_parser/email_header_lookup.json in <scratch_dir>.
Uses built-in sample emails (captured 2026-12-14); nothing reads Outlook.
"""
import json, os, shutil, sys
sys.path.insert(0, os.getcwd())
from PyQt6.QtWidgets import QApplication, QMessageBox, QFileDialog
from PyQt6.QtCore import Qt

app = QApplication.instance() or QApplication(sys.argv)
sp = sys.argv[1]
os.makedirs(sp, exist_ok=True)
LK = os.path.join(sp, "lookup_test.json")
shutil.copy("utils/Email_parser/email_header_lookup.json", LK)
orig = json.load(open(LK, encoding="utf-8"))

# auto-answer confirmations
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
QMessageBox.warning = staticmethod(lambda *a, **k: print("   [warning]", a[2][:200]))
QMessageBox.information = staticmethod(lambda *a, **k: print("   [info]", a[2][:200]))

from utils.Email_parser.email_parser_core import EmailParserConfig, _load_lookup_bundle, preview_message_output
from utils.Email_parser.email_parser_dialog import EmailParserDialog
from utils.Email_parser import header_mapping_dialog as hmd

S_SENDER = "300534068527890@rockblock.rock7.com"
D_SENDER = "300534064799870@rockblock.rock7.com"
S_MSG = {"subject": "Message 43228 from RockBLOCK 300534068527890", "sender": S_SENDER,
         "received_time": "2026-12-14 11:04:19", "folder_path": ["Inbox", "Ecowende", "L9"],
         "body": "IMEI: 300534068527890\nMOMSN: 43228\nTransmit Time: 2026-12-14T11:04:09Z UTC\n"
                 "Data: 5b3037395d\n\n[079]#S,44928,S9D,Logger9,2612141300,13.99,0.01,**\n"}
D_MSG = {"subject": "Message 43516 from RockBLOCK 300534064799870", "sender": D_SENDER,
         "received_time": "2026-12-14 11:14:05", "folder_path": ["Inbox", "Ecowende", "MOS2_SBC1"],
         "body": "IMEI: 300534064799870\nTransmit Time: 2026-12-14T11:13:45Z UTC\n\n"
                 "#D,159362,##,EW1,SBC1W,K1,K1,MW,MW,261214111000,Battery,12.0,W2,1.687,W3,2.57,W4,4.519,"
                 "W5,5.556,W7,44.754,W6,48.617,W8,50.803,**\n"}
ok = True
def check(cond, msg):
    global ok
    print(("PASS " if cond else "FAIL ") + msg)
    ok &= bool(cond)

# ---- 1. main dialog round-trip
init = EmailParserConfig(parser_name="L9_testing", output_format="txt", lookup_path=LK,
                         filename_pattern="L9(transmit_last5)", file_granularity="email",
                         folder_paths=[["Inbox", "Ecowende", "L9"]], output_dir=sp, lookback_hours=5,
                         source_type="outlook", imap_host="keep.me")
dlg = EmailParserDialog(None, initial=init)
cfg = dlg.get_config()
check(cfg.filename_pattern == "L9(transmit_last5)" and cfg.output_format == "txt" and cfg.file_granularity == "email",
      "main dialog keeps format / pattern / granularity")
check(cfg.lookback_hours == 5 and cfg.imap_host == "keep.me", "main dialog keeps look-back hours and hidden fields")
check(cfg.folder_paths == [["Inbox", "Ecowende", "L9"]], "main dialog keeps folders")
check("L9" in dlg.lbl_name_example.text() and ".txt" in dlg.lbl_name_example.text(), "example name shown: " + dlg.lbl_name_example.text()[:80])
check("15 sender" in dlg.lbl_lookup_info.text() or "sender(s) mapped" in dlg.lbl_lookup_info.text(), "lookup info: " + dlg.lbl_lookup_info.text())
check(not [t for t in [g.title() for g in dlg.findChildren(type(dlg.grp_ftp))] if "Advanced" in t], "no Advanced section")
dlg.chk_upload_ftp.setChecked(False)
_select = hmd._set_combo_value
_select(dlg.format_combo, "db")
dlg._refresh_visibility()
check(dlg.out_form.isRowVisible(dlg.db_row) and not dlg.out_form.isRowVisible(dlg.pattern_row), "db hides file rows")
check(dlg._problems() == ["Choose the database file (section 4)."], f"validation: {dlg._problems()}")
_select(dlg.format_combo, "txt")

# ---- 2. mapping window, existing #S sender
def col(m, key): return [k for k, _t in m._columns()].index(key)
def find(m, key, text):
    c = col(m, key)
    return next(r for r in range(m.table.rowCount()) if m.table.item(r, c).text() == text)

m = hmd.HeaderMappingDialog(None, dlg.get_config(validate=False), auto_find=False)
check(m.folder_combo.count() == 1 and not m.folder_combo.isEnabled() and m.folder_combo.currentText().startswith("Ecowende_L9"),
      "single folder shown with parents and locked: " + m.folder_combo.currentText())
m._set_sender(S_SENDER); m._fill_sender_combo()
m._msgs = [dict(S_MSG)]
m._show_message(); m._update_preview()
check(not m._is_new_sender, "S sender recognised as mapped")
check(m._columns()[0][0] == "write" and m.line_box.isVisible() is not None, "one table with Write column (txt)")
names = [m.table.item(r, col(m, "name")).text() for r in range(m.table.rowCount())]
vals = [m.table.item(r, col(m, "value")).text() for r in range(m.table.rowCount())]
print("   S headers:", list(zip(names, vals)))
check(m.lbl_out_name.text() == "L9261214110000.txt", "file name " + m.lbl_out_name.text())
real = preview_message_output(m._preview_cfg(), subject=S_MSG["subject"], sender=S_SENDER,
                              received_time=S_MSG["received_time"], body=S_MSG["body"],
                              lookup=_load_lookup_bundle(LK, S_SENDER, None), folder_path=S_MSG["folder_path"])
check(m.txt_out.toPlainText() == real["content"], "dialog preview == parser output: " + real["content"])
check(not m.btn_save.isEnabled(), "Save disabled while nothing changed")

r = find(m, "value", "13.99"); old = names[r]
m.table.item(r, col(m, "name")).setText("Battery_V"); app.processEvents(); m._update_preview()
emit = m._entry["formats"]["S"]["emit_d"]
check("Battery_V" in emit["param_order"] and old not in emit["param_order"], f"rename {old}->Battery_V carried into the #D line")
check(m._dirty() and m.btn_save.isEnabled(), "dirty + Save enabled after edit")
r2 = find(m, "value", "0.01")
m.table.item(r2, col(m, "write")).setCheckState(Qt.CheckState.Unchecked); m._update_preview()
check("0.01" not in m.txt_out.toPlainText(), "untick removes value from #D line: " + m.txt_out.toPlainText())

_select(m.fmt_combo, "csv"); app.processEvents()
m.pattern_edit.setText("(C_S)_(transmit_time)"); m._output_changed()
m.table.item(find(m, "name", "Log_no"), col(m, "write")).setCheckState(Qt.CheckState.Unchecked)
m._update_preview()
print("   CSV:", m.lbl_out_name.text(), "\n" + m.txt_out.toPlainText())
check(m.lbl_out_name.text() == "S9D_261214110409.csv", "csv name from header token")
check("Log_no" not in m.txt_out.toPlainText().splitlines()[0], "unticked column not written")
check(m._save(), "save")
saved = json.load(open(LK, encoding="utf-8"))
check(os.path.isfile(LK + ".bak"), ".bak written")
check(all(saved["senders"][k] == v for k, v in orig["senders"].items() if k != S_SENDER) and saved.get("_meta") == orig.get("_meta"),
      "other senders and _meta untouched")
check("Log_no" not in saved["senders"][S_SENDER]["formats"]["S"]["output_columns"], "output_columns saved")
check(not m._dirty() and not m.btn_save.isEnabled(), "clean after save")
real = preview_message_output(m._preview_cfg(), subject=S_MSG["subject"], sender=S_SENDER,
                              received_time=S_MSG["received_time"], body=S_MSG["body"],
                              lookup=_load_lookup_bundle(LK, S_SENDER, None), folder_path=S_MSG["folder_path"])
check(m.txt_out.toPlainText() == real["content"], "saved file gives the same output in the parser")

# ---- 3. #D sender, database
_select(m.fmt_combo, "db"); app.processEvents()
m._set_sender(D_SENDER); m._msgs = [dict(D_MSG)]; m._show_message()
m.table.item(find(m, "label_in", "W2"), col(m, "name")).setText("Wind_2m"); app.processEvents()
m._update_preview()
check("Wind_2m" in m.txt_out.toPlainText() and "W2 " not in m.txt_out.toPlainText(), "#D label rename shows in DB preview")
check(m.lbl_out_name.text() == "Table Inbox_Ecowende_MOS2_SBC1", m.lbl_out_name.text())
m._entry = json.loads(m._saved_json)  # discard

# ---- 4. new sender from a pasted sample
NEW = "999999999999999@rockblock.rock7.com"
_select(m.fmt_combo, "txt"); app.processEvents()
m._set_sender(NEW)
check(m._is_new_sender, "unknown sender flagged as new")
m._msgs = [dict(S_MSG, sender=NEW)]; m._show_message()
check(m.start_from.isVisibleTo(m), "'Start from' offered for a new sender")
_items = [m.start_from.itemText(i) for i in range(1, m.start_from.count())]
_snd = [m.sender_combo.itemText(i) for i in range(m.sender_combo.count())]
print('   start-from:', _items[:3], '| senders:', [t[:70] for t in _snd])
check(bool(_items) and all('_' in t.split('@')[0] or 'not in this parser' in t for t in _items),
      "'Start from' senders named FOLDER_SUB_sender")
check(all('_' in t.split('@')[0] for t in _snd), 'sender list named FOLDER_SUB_sender')
cols = [m.table.item(r, col(m, "name")).text() for r in range(m.table.rowCount())]
check(cols[:2] == ["col1", "col2"], f"new sender starts with col1.. ({cols})")
for i, n in enumerate(["Log_no", "Site", "Logger", "date", "Volt", "Current"]):
    m.table.item(i, col(m, "name")).setText(n); app.processEvents()
m._update_preview()
check("no XYZ or TAG" in m.lbl_warn.text(), "warns about empty XYZ/TAG")
m.f_xyz.set_value("", "Site"); m.f_tag.set_value("", "Logger"); m._line_changed(); m._update_preview()
print("   new sender TXT:", m.txt_out.toPlainText())
check(m.txt_out.toPlainText().startswith("#D,100,##,S9D,Logger9,"), "XYZ/TAG from headers")
check(m._save(), "save new sender")
saved = json.load(open(LK, encoding="utf-8"))
check(saved["senders"][NEW]["formats"]["S"]["columns"] == ["Log_no", "Site", "Logger", "date", "Volt", "Current"], "new sender columns saved")
m.close()

print("\nALL PASS" if ok else "\nSOME CHECKS FAILED")
sys.exit(0 if ok else 1)

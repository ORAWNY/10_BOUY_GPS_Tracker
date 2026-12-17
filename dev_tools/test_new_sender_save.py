"""Headless test: new parser / new sender in Configure headers (2026-12-15 fixes).

Usage (from the repo root):  set QT_QPA_PLATFORM=offscreen
    .venv\\Scripts\\python.exe dev_tools\\test_new_sender_save.py <scratch_dir>

Works on a COPY of utils/Email_parser/email_header_lookup.json; nothing reads Outlook.
Checks: a new parser starts on the shared lookup file; changing folder picks that folder's
sender; a new sender can be saved without renaming anything; with no lookup file, Save
offers the shared one.
"""
import json, os, shutil, sys
sys.path.insert(0, os.getcwd())
from PyQt6.QtWidgets import QApplication, QMessageBox

app = QApplication.instance() or QApplication(sys.argv)
sp = sys.argv[1]
os.makedirs(sp, exist_ok=True)
LK = os.path.join(sp, "shared_lookup.json")
shutil.copy("utils/Email_parser/email_header_lookup.json", LK)
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
QMessageBox.information = staticmethod(lambda *a, **k: print("   [info]", a[2][:200]))

from utils.Email_parser.email_parser_core import EmailParserConfig
from utils.Email_parser.email_parser_dialog import EmailParserDialog
from utils.Email_parser import header_mapping_dialog as hmd
from utils.Email_parser import lookup_store

NEW_D = "999990000000001@rockblock.rock7.com"
NEW_S = "999990000000002@rockblock.rock7.com"
MSGS = {
    NEW_D: {"subject": "Message 1", "sender": NEW_D, "received_time": "2026-12-15 11:14:05",
            "folder_path": ["Inbox", "Test", "A"],
            "body": "Transmit Time: 2026-12-15T11:13:45Z UTC\n\n#D,159362,##,EW1,SBC1W,K1,K1,MW,MW,261215111000,"
                    "Battery,12.0,W2,1.687,**\n"},
    NEW_S: {"subject": "Message 2", "sender": NEW_S, "received_time": "2026-12-15 11:04:19",
            "folder_path": ["Inbox", "Test", "B"],
            "body": "Transmit Time: 2026-12-15T11:04:09Z UTC\n\n[079]#S,44928,S9D,Logger9,2612151300,13.99,0.01,**\n"},
}
hmd.fetch_recent_messages = lambda cfg, sender, max_results=10: [dict(MSGS[sender])] if sender in MSGS else []
ok = True


def check(cond, msg):
    global ok
    print(("PASS " if cond else "FAIL ") + msg)
    ok &= bool(cond)


# 1. a new parser starts on the shared lookup file; an existing one keeps its own (even empty)
d = EmailParserDialog(None, shared_lookups=[LK])
check(d.lookup_edit.text() == LK, "new parser starts on the shared lookup file")
d2 = EmailParserDialog(None, initial=EmailParserConfig(parser_name="x", lookup_path=""), shared_lookups=[LK])
check(d2.lookup_edit.text() == "", "editing an existing parser does not change its lookup")

# 1b. section 4 no longer edits the file name: it shows it and points to Configure headers
d3 = EmailParserDialog(None, initial=EmailParserConfig(parser_name="x", output_format="txt", lookup_path=LK,
                                                      filename_pattern="L9(transmit_last5)", file_granularity="email",
                                                      output_dir=sp))
d3._apply_visibility() if hasattr(d3, "_apply_visibility") else None
f = d3.out_form
check(not f.isRowVisible(d3.pattern_row) and not f.isRowVisible(d3.gran_combo), "pattern / one-file-for rows hidden")
check(f.isRowVisible(d3.name_row) and "L9" in d3.lbl_name_example.text() and "each email" in d3.lbl_name_example.text(),
      "file name shown read-only: " + d3.lbl_name_example.text()[:90])
c3 = d3.get_config(validate=False)
check(c3.filename_pattern == "L9(transmit_last5)" and c3.file_granularity == "email", "pattern / granularity kept")

# 2. folder change picks that folder's sender
cfg = EmailParserConfig(parser_name="t", output_format="txt", file_granularity="email", lookup_path=LK,
                        folder_paths=[["Inbox", "Test", "A"], ["Inbox", "Test", "B"]], output_dir=sp)
dlg = hmd.HeaderMappingDialog(None, cfg, auto_find=False, shared_lookups=[LK])
fa, fb = dlg._folders
dlg._by_folder = {fa: [{"sender": NEW_D, "count": 1, "latest": "2026-12-15 11:14:05"}],
                  fb: [{"sender": NEW_S, "count": 1, "latest": "2026-12-15 11:04:19"}]}
dlg._fill_folder_combo()
dlg.folder_combo.setCurrentIndex(0)
dlg._folder_changed(force=True)
check(dlg._sender == NEW_D, f"folder A -> sender {dlg._sender}")
dlg.folder_combo.setCurrentIndex(1)          # fires _folder_changed like a click
check(dlg._sender == NEW_S, f"folder B -> sender switches to {dlg._sender}")
check(dlg.sender_combo.count() == 1, "sender list shows only folder B's sender")
dlg.folder_combo.setCurrentIndex(0)
check(dlg._sender == NEW_D, "back to folder A -> sender switches back")

# 3. new #D sender, nothing renamed: Save is enabled and writes to the shared file
dlg._rebuild(); dlg._update_preview()
check(dlg._is_new_sender and dlg.btn_save.isEnabled(), "Save enabled for a new #D sender without renaming")
check(dlg._save(), "Save succeeds")
check(lookup_store.get_sender_entry(LK, NEW_D) is not None, "new #D sender is in the shared lookup file")
check(not dlg._is_new_sender and "Saved" in dlg.lbl_dirty.text(), "status shows Saved")

# 4. same for a #S sender
dlg.folder_combo.setCurrentIndex(1)
dlg._rebuild(); dlg._update_preview()
check(dlg.btn_save.isEnabled(), "Save enabled for a new #S sender")
check(dlg._save() and lookup_store.get_sender_entry(LK, NEW_S) is not None, "new #S sender saved")
others = json.load(open("utils/Email_parser/email_header_lookup.json", encoding="utf-8")).get("senders", {})
now = json.load(open(LK, encoding="utf-8")).get("senders", {})
check(all(now.get(k) == v for k, v in others.items()), "other senders unchanged")

# 5. no lookup file yet -> Save offers the shared one
asked = []
cfg2 = EmailParserConfig(parser_name="t2", output_format="txt", lookup_path="",
                         folder_paths=[["Inbox", "Test", "A"]], output_dir=sp)
dlg2 = hmd.HeaderMappingDialog(None, cfg2, auto_find=False, shared_lookups=[LK])
dlg2._ask_lookup_file = lambda: (asked.append(1), LK)[1]
dlg2._by_folder = {dlg2._folders[0]: [{"sender": NEW_D, "count": 1, "latest": "x"}]}
dlg2._fill_folder_combo(); dlg2._folder_changed(force=True)
dlg2._rebuild(); dlg2._update_preview()
check(dlg2._save() and asked and dlg2.lookup_path == LK, "no lookup: Save asks, then uses the shared file")

# 6. each folder has its own file name; Save stores it and calls back to the parser
cfg6 = EmailParserConfig(parser_name="t6", output_format="txt", file_granularity="day", lookup_path=LK,
                         filename_pattern="(payload_datetime)",
                         folder_paths=[["Inbox", "Test", "A"], ["Inbox", "Test", "B"]], output_dir=sp)
d6 = hmd.HeaderMappingDialog(None, cfg6, auto_find=False)
calls = []
d6.on_saved = lambda: calls.append(1)
fa, fb = d6._folders
d6._by_folder = {fa: [{"sender": NEW_D, "count": 1, "latest": "x"}], fb: [{"sender": NEW_S, "count": 1, "latest": "x"}]}
d6._fill_folder_combo(); d6.folder_combo.setCurrentIndex(0); d6._folder_changed(force=True)
check(not d6.btn_save.isEnabled(), "mapped sender, nothing changed: Save off")
d6.pattern_edit.setText("(M2)(payload_datetime)"); d6._output_changed()
check(d6.btn_save.isEnabled() and "Not saved" in d6.lbl_dirty.text(), "changing the file name enables Save")
d6._update_preview()
check(d6.lbl_out_name.text().startswith("MW"), "preview for folder A uses (M2)...: " + d6.lbl_out_name.text())
d6.folder_combo.setCurrentIndex(1)
check(d6.pattern_edit.text() == "(payload_datetime)", "folder B still shows the default")
d6.pattern_edit.setText("(prefix)(transmit_ts12)"); _hm = hmd._set_combo_value(d6.gran_combo, "email"); d6._output_changed()
d6.folder_combo.setCurrentIndex(0)
check(d6.pattern_edit.text() == "(M2)(payload_datetime)", "back to A: A's own name kept")
check(d6._save() and calls and not d6.btn_save.isEnabled(), "Save stores outputs and calls the parser back")
fo = d6.folder_outputs
check(fo.get(fa, {}).get("filename_pattern") == "(M2)(payload_datetime)" and
      fo.get(fb, {}).get("filename_pattern") == "(prefix)(transmit_ts12)" and
      fo.get(fb, {}).get("file_granularity") == "email", f"folder_outputs: {fo}")

# 7. the parser uses each folder's name (same code path as a real run)
from utils.Email_parser.email_parser_core import preview_message_output, folder_output, lookup_bundle_from_entry
cfg7 = EmailParserConfig.from_dict(dict(cfg6.to_dict(), folder_outputs=fo))
names = {}
for snd, fk_path in ((NEW_D, ["Inbox", "Test", "A"]), (NEW_S, ["Inbox", "Test", "B"])):
    m = MSGS[snd]
    pv = preview_message_output(cfg7, subject=m["subject"], sender=snd, received_time=m["received_time"],
                                body=m["body"], lookup=lookup_bundle_from_entry(lookup_store.get_sender_entry(LK, snd)),
                                folder_path=fk_path)
    names[fk_path[-1]] = pv.get("file_name")
print("   names:", names)
check(names["A"].startswith("MW") and names["B"].endswith("261215110409.txt"), "real naming differs per folder")
check(folder_output(cfg7, ["Inbox", "Test", "C"]) == ("(payload_datetime)", "day"), "other folders use the default")

# 8. parser editor keeps folder_outputs and passes them to on_apply
applied = []
d8 = EmailParserDialog(None, initial=cfg7, on_apply=lambda c: applied.append(c))
c8 = d8.get_config(validate=False)
check(c8.folder_outputs == fo, "parser editor keeps per-folder names")
check("M2" in d8.lbl_name_example.text() and "B:" in d8.lbl_name_example.text(), "section 4 lists per-folder names: " + d8.lbl_name_example.text()[:160])
check(EmailParserConfig.from_dict(c8.to_dict()).folder_outputs == fo, "saved in the project JSON and read back")

print("ALL PASSED" if ok else "SOME FAILED")
sys.stdout.flush()
os._exit(0 if ok else 1)

"""
utils/Email_parser/header_mapping_dialog.py
===========================================
"Configure headers" window for an email/webhook parser.

  1 Folder  - one of the parser's own folders (shown with its parent folders).
  2 Sender  - the senders found in the newest emails of THAT folder.
  3 Headers - ONE table: the value from the latest email, its header name, and
              whether it is written to the output file.
  4 Output  - format, one file per…, file name.
  Preview   - the exact file name + content the parser would write, made by the
              parser's own code (email_parser_core.preview_message_output).

The lookup JSON stays the parser's source of truth: Save writes the edited
sender entry back to it (other senders untouched, previous file kept as .bak).
"""
from __future__ import annotations

import copy
import json
import os
import re
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QFont, QColor, QTextCursor, QTextFormat
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QGridLayout, QLabel, QLineEdit, QPushButton,
    QComboBox, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView, QPlainTextEdit,
    QSplitter, QWidget, QGroupBox, QToolButton, QMenu, QMessageBox, QFileDialog, QDateTimeEdit,
    QTextEdit, QApplication, QFrame,
)

from utils.Email_parser import lookup_store
from utils.Email_parser.email_parser_core import (
    EmailParserConfig, preview_message_output, lookup_bundle_from_entry, list_senders_by_folder,
    fetch_recent_messages, folder_key, _default_emit_config_S_to_D, _uniquify, _payloads_from_body,
    _build_row_for_S, _build_row_for_D,
)

MONO = QFont("Consolas")
MONO.setStyleHint(QFont.StyleHint.Monospace)

# Colours: set from the app theme (dark / light) when a dialog opens - see _load_theme()
from utils.Email_parser import ui_theme
BLUE = GREEN = GREEN_BG = AMBER = AMBER_BG = RED = HINT = ""
NAME_BG = UNNAMED_BG = PAYLOAD_BG = GREY = QColor()
STYLE = ""


_CHECK_ICON = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                           "resource", "icons", "check.svg").replace("\\", "/")


def _load_theme() -> None:
    global BLUE, GREEN, GREEN_BG, AMBER, AMBER_BG, RED, HINT, NAME_BG, UNNAMED_BG, PAYLOAD_BG, GREY, STYLE
    c = ui_theme.colors()
    BLUE, GREEN, GREEN_BG, AMBER, AMBER_BG, RED, HINT = (
        c["accent"], c["green"], c["green_bg"], c["amber"], c["amber_bg"], c["red"], c["hint"])
    NAME_BG = QColor(c["name_bg"])        # editable header-name cells
    UNNAMED_BG = QColor(c["unnamed_bg"])  # col1, col2 ... not named yet
    PAYLOAD_BG = QColor(c["payload_bg"])  # data line in the email text
    GREY = QColor(c["grey"])
    # Panels keep the app stylesheet's own background; only titles/borders/preview are tinted.
    STYLE = f"""
QGroupBox {{ font-weight: 600; border: 1px solid {c['border']}; border-radius: 6px; margin-top: 14px;
            padding-top: 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {c['accent']}; }}
QPlainTextEdit#preview {{ background: {c['preview_bg']}; border: 1px solid {c['border']}; }}
QPlainTextEdit, QLineEdit#pattern, QLabel#outname {{ font-family: Consolas, "Courier New", monospace; }}
QLabel#outname {{ font-size: 16px; font-weight: 700; color: {c['accent']}; }}
QPushButton:disabled {{ background: {c['border']}; color: {c['hint']}; }}
QTableWidget::indicator {{ width: 16px; height: 16px; border: 1px solid {c['hint']}; border-radius: 3px;
                           background: {c['panel_bg']}; }}
QTableWidget::indicator:checked {{ background: {c['accent']}; border: 1px solid {c['accent']};
                                   image: url({_CHECK_ICON}); }}
"""


_load_theme()

FORMATS = [("txt", "Text file (.txt, #D lines)"), ("csv", "CSV file (.csv)"), ("db", "Database (.db)")]
GRANULARITY = [("email", "each email"), ("day", "each day"), ("week", "each week"), ("month", "each month")]

# Timestamp rules understood by the parser (timeshifter.compute_effective_payload_ts12)
TS_RULES = [
    ("Transmit time (exact)", "tx"),
    ("Transmit time, rounded down to 5 min", "tx_last5"),
    ("Transmit time, rounded down to 10 min", "tx_last10"),
    ("Transmit time, rounded down to 30 min", "tx_last30"),
    ("Received time, rounded down to 10 min", "rx_last10"),
]

TOKEN_RE = re.compile(r"\(\s*([^) +]+)\s*(?:([+-])\s*(\d{1,2}:\d{2}|\d+))?\s*\)")
PERIOD_RE = re.compile(r"^(tx|transmit|transit|rx|received|recieved)_(first|last)\d+(min)?$", re.I)
PLACEHOLDER_RE = re.compile(r"^col\d+(_\d+)?$", re.I)
TIMEISH_RE = re.compile(r"\((payload_?date_?time|time|datetime|transmit|transit|tx_|rx_|received|recieved|use_nearest)",
                        re.I)


def _set_combo_value(combo: QComboBox, value: str) -> None:
    for i in range(combo.count()):
        if combo.itemData(i) == value:
            combo.setCurrentIndex(i)
            return
    if combo.isEditable():
        combo.setEditText(value)


def _combo_value(combo: QComboBox) -> str:
    i = combo.currentIndex()
    if i >= 0 and combo.itemText(i) == combo.currentText():
        d = combo.itemData(i)
        return "" if d is None else str(d)
    return combo.currentText().strip()


def _item(text: str, *, editable: bool = False, grey: bool = False, mono: bool = False,
          bg: Optional[QColor] = None, tip: str = "") -> QTableWidgetItem:
    it = QTableWidgetItem(text)
    if not editable:
        it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
    if grey:
        it.setForeground(GREY)
    if mono:
        it.setFont(MONO)
    if bg is not None:
        it.setBackground(bg)
        it.setForeground(QColor(ui_theme.colors()["text"]))
    if tip:
        it.setToolTip(tip)
    return it


def _hint(text: str) -> QLabel:
    lb = QLabel(text)
    lb.setWordWrap(True)
    lb.setStyleSheet(f"color: {HINT}; font-weight: normal;")
    return lb


def _pill(text: str, fg: str, bg: str) -> str:
    return f"<span style='background:{bg}; color:{fg};'>&nbsp;<b>{text}</b>&nbsp;</span>"


def folder_label(key: str) -> str:
    """The email's folder and its parent: 'Inbox > Logger Data > SEAI > L1' -> 'SEAI_L1'."""
    parts = [p.strip().replace(" ", "_") for p in (key or "").split(" > ") if p.strip()]
    return "_".join(parts[-2:]) if parts else (key or "")


def source_name(sender: str, folder_key: str = "") -> str:
    """Sender with its folder context: 'SEAI_L1_logger@example.com'."""
    lbl = folder_label(folder_key) if folder_key else ""
    return f"{lbl}_{sender}" if lbl else sender


class FieldCombo(QComboBox):
    """A #D line field: pick a header (its value is copied) or type fixed text."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.lineEdit().setPlaceholderText("pick a header or type fixed text")
        self.setMinimumContentsLength(14)

    def fill(self, headers: List[str], values: Dict[str, str]):
        self.blockSignals(True)
        cur = self.currentText()
        self.clear()
        for h in headers:
            self.addItem(f"{h}  →  {values.get(h, '')}", h)
        self.setEditText(cur)
        self.blockSignals(False)

    def set_value(self, fixed: str, from_header: str):
        self.blockSignals(True)
        if from_header:
            i = self.findData(from_header)
            if i < 0:
                self.addItem(f"{from_header}  →  (not in this email)", from_header)
                i = self.count() - 1
            self.setCurrentIndex(i)
        else:
            self.setCurrentIndex(-1)
            self.setEditText(fixed or "")
        self.blockSignals(False)

    def value(self) -> Tuple[str, str]:
        """(fixed text, header name) - one of them is empty."""
        i = self.currentIndex()
        if i >= 0 and self.itemText(i) == self.currentText():
            return "", str(self.itemData(i))
        return self.currentText().strip(), ""


class PasteSampleDialog(QDialog):
    def __init__(self, parent=None, sender: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Paste a sample message")
        self.resize(820, 560)
        v = QVBoxLayout(self)
        v.addWidget(_hint(
            "Paste the full text of one email (or just its #S / #D line). Use this when the source cannot be "
            "read from here, or to set up a new logger before its emails arrive."))
        frm = QFormLayout()
        self.sender = QLineEdit(sender)
        self.subject = QLineEdit()
        self.received = QDateTimeEdit(datetime.now().replace(microsecond=0))
        self.received.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.received.setCalendarPopup(True)
        frm.addRow("Sender / source ID:", self.sender)
        frm.addRow("Subject (optional):", self.subject)
        frm.addRow("Received time:", self.received)
        v.addLayout(frm)
        self.body = QPlainTextEdit()
        self.body.setFont(MONO)
        self.body.setPlaceholderText("Transmit Time: 2026-12-14T11:04:09Z UTC\n#S,44928,S9D,Logger9,2612141300,13.99,0.01,**")
        v.addWidget(self.body, 1)
        row = QHBoxLayout()
        btn_file = QPushButton("Load from file…")
        btn_file.clicked.connect(self._load_file)
        row.addWidget(btn_file)
        row.addStretch(1)
        ok = QPushButton("Use this sample")
        ok.setDefault(True)
        cancel = QPushButton("Cancel")
        ok.clicked.connect(self._ok)
        cancel.clicked.connect(self.reject)
        row.addWidget(ok)
        row.addWidget(cancel)
        v.addLayout(row)

    def _load_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load sample", "", "Text (*.txt *.eml *.csv);;All files (*)")
        if path:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                self.body.setPlainText(f.read())

    def _ok(self):
        if not self.sender.text().strip():
            QMessageBox.warning(self, "Sample", "Enter the sender / source ID this sample belongs to.")
            return
        if not self.body.toPlainText().strip():
            QMessageBox.warning(self, "Sample", "Paste the message text first.")
            return
        self.accept()

    def message(self) -> Dict[str, Any]:
        return {
            "subject": self.subject.text(),
            "sender": self.sender.text().strip(),
            "received_time": self.received.dateTime().toString("yyyy-MM-dd HH:mm:ss"),
            "body": self.body.toPlainText(),
            "folder_path": [],
        }


class HeaderMappingDialog(QDialog):
    """Map incoming headers, choose what is written and preview the output file."""

    def __init__(self, parent=None, cfg: Optional[EmailParserConfig] = None, *, auto_find: bool = True,
                 shared_lookups: Optional[List[str]] = None):
        super().__init__(parent)
        self.setWindowTitle("Configure headers")
        # lookup files the project's other parsers use (offered when this parser has none yet)
        self._shared_lookups: List[str] = [p for p in (shared_lookups or []) if p and os.path.isfile(p)]
        self._pasted_sender = False
        # file name / one-file-per for each folder ({folder key: {...}}); see EmailParserConfig.folder_outputs
        self._folder_outputs: Dict[str, Dict[str, str]] = copy.deepcopy(
            getattr(cfg, "folder_outputs", None) or {}) if cfg is not None else {}
        self._saved_outputs = ""
        self.on_saved: Optional[Callable[[], None]] = None   # called after each successful Save
        self.setSizeGripEnabled(True)
        self.resize(1500, 950)
        _load_theme()
        self.setStyleSheet(STYLE)

        self._cfg: EmailParserConfig = copy.deepcopy(cfg) if cfg is not None else EmailParserConfig()
        self._lookup_path: str = (self._cfg.lookup_path or "").strip()
        self._folders: List[str] = [folder_key(self._cfg, p) for p in (self._cfg.folder_paths or [])]
        self._by_folder: Dict[str, List[Dict[str, Any]]] = {}
        self._sender = ""
        self._entry: Dict[str, Any] = {}
        self._saved_json = ""
        self._is_new_sender = False
        self._msgs: List[Dict[str, Any]] = []
        self._msg_idx = 0
        self._loading = False
        self._rows: List[Dict[str, Any]] = []
        self._last_preview: Optional[Dict[str, Any]] = None

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._preview_timer.timeout.connect(self._update_preview)

        root = QVBoxLayout(self)
        root.setSpacing(8)
        root.addWidget(self._build_source_bar())

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self._build_email_panel())
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(self._build_headers_panel(), 1)
        rv.addWidget(self._build_output_panel())
        split.addWidget(right)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)

        vsplit = QSplitter(Qt.Orientation.Vertical)
        vsplit.addWidget(split)
        vsplit.addWidget(self._build_preview_panel())
        vsplit.setStretchFactor(0, 3)
        vsplit.setStretchFactor(1, 2)
        root.addWidget(vsplit, 1)

        btns = QHBoxLayout()
        self.lbl_dirty = QLabel("")
        btns.addWidget(self.lbl_dirty, 1)
        self.btn_save = QPushButton("Save")
        self.btn_save.setObjectName("primary")
        self.btn_save.setToolTip("Save this sender's mapping into the lookup file, and the output / file name "
                                 "settings into the parser (the project is saved too).")
        self.btn_save.clicked.connect(lambda: self._save())
        self.btn_close = QPushButton("Close")
        self.btn_close.clicked.connect(self.close)
        btns.addWidget(self.btn_save)
        btns.addWidget(self.btn_close)
        root.addLayout(btns)

        self._saved_outputs = self._outputs_json()
        self._fill_folder_combo()
        self._load_folder_output()
        self._show_message()
        if auto_find and self._source_readable():
            QTimer.singleShot(0, self._scan)

    # ------------------------------------------------------------------ build
    def _build_source_bar(self) -> QWidget:
        box = QGroupBox("1  Folder   ·   2  Sender")
        g = QGridLayout(box)
        g.addWidget(QLabel("Folder:"), 0, 0)
        self.folder_combo = QComboBox()
        self.folder_combo.setMinimumWidth(320)
        self.folder_combo.currentIndexChanged.connect(lambda _i: self._folder_changed())
        g.addWidget(self.folder_combo, 0, 1)
        g.addWidget(QLabel("Sender:"), 0, 2)
        self.sender_combo = QComboBox()
        self.sender_combo.setMinimumWidth(520)
        self.sender_combo.activated.connect(lambda _i: self._sender_picked())
        g.addWidget(self.sender_combo, 0, 3)
        self.btn_refresh = QToolButton()
        self.btn_refresh.setText("↻ Refresh")
        self.btn_refresh.setToolTip("Read the newest emails again (read-only).")
        self.btn_refresh.clicked.connect(self._scan)
        g.addWidget(self.btn_refresh, 0, 4)
        self.btn_paste = QToolButton()
        self.btn_paste.setText("Paste sample…")
        self.btn_paste.setToolTip("Use a pasted message instead (new logger, or a source that can't be read here).")
        self.btn_paste.clicked.connect(self._paste_sample)
        g.addWidget(self.btn_paste, 0, 5)
        g.setColumnStretch(3, 1)
        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_status.setStyleSheet("font-weight: normal;")
        g.addWidget(self.lbl_status, 1, 0, 1, 6)
        return box

    def _build_email_panel(self) -> QWidget:
        box = QGroupBox("Latest email")
        v = QVBoxLayout(box)
        nav = QHBoxLayout()
        self.btn_prev = QToolButton()
        self.btn_prev.setText("◀ newer")
        self.btn_next = QToolButton()
        self.btn_next.setText("older ▶")
        self.btn_prev.clicked.connect(lambda: self._step_msg(-1))
        self.btn_next.clicked.connect(lambda: self._step_msg(+1))
        self.lbl_nav = QLabel("")
        self.lbl_nav.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_nav.setStyleSheet("font-weight: normal;")
        nav.addWidget(self.btn_prev)
        nav.addWidget(self.lbl_nav, 1)
        nav.addWidget(self.btn_next)
        v.addLayout(nav)
        self.lbl_msg_meta = QLabel("")
        self.lbl_msg_meta.setWordWrap(True)
        self.lbl_msg_meta.setStyleSheet("font-weight: normal;")
        self.lbl_msg_meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.lbl_msg_meta)
        self.txt_body = QPlainTextEdit()
        self.txt_body.setReadOnly(True)
        self.txt_body.setFont(MONO)
        v.addWidget(self.txt_body, 1)
        return box

    def _build_headers_panel(self) -> QWidget:
        box = QGroupBox("3  Headers")
        v = QVBoxLayout(box)
        top = QHBoxLayout()
        self.lbl_kind = QLabel("")
        self.lbl_kind.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_kind.setStyleSheet("font-weight: normal;")
        top.addWidget(self.lbl_kind, 1)
        self.start_from = QComboBox()
        self.start_from.setToolTip("Copy the mapping of a sender with the same kind of logger, then adjust.")
        self.start_from.activated.connect(lambda _i: self._copy_from())
        self.lbl_start_from = QLabel("Start from:")
        self.lbl_start_from.setStyleSheet("font-weight: normal;")
        top.addWidget(self.lbl_start_from)
        top.addWidget(self.start_from)
        v.addLayout(top)

        self.table = QTableWidget(0, 0)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.AllEditTriggers)
        self.table.itemChanged.connect(self._table_changed)
        v.addWidget(self.table, 1)

        brow = QHBoxLayout()
        self.lbl_table_hint = _hint("")
        brow.addWidget(self.lbl_table_hint, 1)
        self.btn_add = QToolButton()
        self.btn_add.setText("+ value")
        self.btn_add.setToolTip("Add a header for a value that is missing in this email.")
        self.btn_del = QToolButton()
        self.btn_del.setText("− last")
        self.btn_del.setToolTip("Remove the last header.")
        self.btn_add.clicked.connect(self._s_add_row)
        self.btn_del.clicked.connect(self._s_remove_row)
        brow.addWidget(self.btn_add)
        brow.addWidget(self.btn_del)
        v.addLayout(brow)

        # #D line fields (TXT output from #S messages)
        self.line_box = QFrame()
        lg = QGridLayout(self.line_box)
        lg.setContentsMargins(0, 4, 0, 0)
        self.f_xyz, self.f_tag, self.f_m2 = FieldCombo(), FieldCombo(), FieldCombo()
        self.f_k1, self.f_batl, self.f_batv = FieldCombo(), FieldCombo(), FieldCombo()
        self.ts_s = QComboBox()
        self.ts_s.setEditable(True)
        self.ts_s.setToolTip("Which time goes in the #D line. You can also type a rule, e.g. 'tx_last10 +01:00'.")
        lbl = QLabel("#D line:")
        lbl.setStyleSheet(f"color:{BLUE};")
        lg.addWidget(lbl, 0, 0)
        for col, (name, w) in enumerate((("XYZ", self.f_xyz), ("TAG", self.f_tag), ("M2", self.f_m2))):
            l = QLabel(name)
            l.setStyleSheet("font-weight: normal;")
            lg.addWidget(l, 0, 1 + col * 2, Qt.AlignmentFlag.AlignRight)
            lg.addWidget(w, 0, 2 + col * 2)
        l = QLabel("Timestamp")
        l.setStyleSheet("font-weight: normal;")
        lg.addWidget(l, 1, 1, Qt.AlignmentFlag.AlignRight)
        lg.addWidget(self.ts_s, 1, 2, 1, 5)
        for col, (name, w) in enumerate((("K1", self.f_k1), ("Battery label", self.f_batl), ("Battery value", self.f_batv))):
            l = QLabel(name)
            l.setStyleSheet(f"font-weight: normal; color:{HINT};")
            lg.addWidget(l, 2, 1 + col * 2, Qt.AlignmentFlag.AlignRight)
            lg.addWidget(w, 2, 2 + col * 2)
        for c in (2, 4, 6):
            lg.setColumnStretch(c, 1)
        for w in (self.f_xyz, self.f_tag, self.f_m2, self.f_k1, self.f_batl, self.f_batv, self.ts_s):
            w.currentTextChanged.connect(lambda _=None: self._line_changed())
        v.addWidget(self.line_box)

        # TXT output from #D messages: only the timestamp rule
        self.d_txt_box = QFrame()
        dg = QHBoxLayout(self.d_txt_box)
        dg.setContentsMargins(0, 4, 0, 0)
        l = QLabel("#D line timestamp:")
        l.setStyleSheet(f"color:{BLUE};")
        dg.addWidget(l)
        self.ts_d = QComboBox()
        self.ts_d.setEditable(True)
        self.ts_d.currentTextChanged.connect(lambda _=None: self._line_changed())
        dg.addWidget(self.ts_d, 1)
        v.addWidget(self.d_txt_box)
        return box

    def _build_output_panel(self) -> QWidget:
        box = QGroupBox("4  Output file")
        g = QGridLayout(box)
        l1 = QLabel("Write to:")
        l1.setStyleSheet("font-weight: normal;")
        g.addWidget(l1, 0, 0)
        self.fmt_combo = QComboBox()
        for val, lbl in FORMATS:
            self.fmt_combo.addItem(lbl, val)
        _set_combo_value(self.fmt_combo, (self._cfg.output_format or "db").lower())
        self.fmt_combo.currentIndexChanged.connect(lambda _=None: self._output_changed(rebuild=True))
        g.addWidget(self.fmt_combo, 0, 1)
        self.lbl_gran = QLabel("One file for:")
        self.lbl_gran.setStyleSheet("font-weight: normal;")
        g.addWidget(self.lbl_gran, 0, 2)
        self.gran_combo = QComboBox()
        for val, lbl in GRANULARITY:
            self.gran_combo.addItem(lbl, val)
        _set_combo_value(self.gran_combo, (self._cfg.file_granularity or "day").lower())
        self.gran_combo.currentIndexChanged.connect(lambda _=None: self._output_changed())
        g.addWidget(self.gran_combo, 0, 3)
        self.lbl_pat = QLabel("File name:")
        self.lbl_pat.setToolTip("Each folder can have its own file name and one-file-per setting.")
        self.lbl_pat.setStyleSheet("font-weight: normal;")
        g.addWidget(self.lbl_pat, 1, 0)
        self.pattern_edit = QLineEdit(self._cfg.filename_pattern or "(payload_datetime)")
        self.pattern_edit.setFont(MONO)
        self.pattern_edit.setObjectName("pattern")
        self.pattern_edit.setToolTip("Text is kept as typed; (token) is replaced per email.")
        self.pattern_edit.textEdited.connect(lambda _=None: self._output_changed())
        g.addWidget(self.pattern_edit, 1, 1, 1, 2)
        self.btn_token = QToolButton()
        self.btn_token.setText("Insert token ▾")
        self.btn_token.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.token_menu = QMenu(self)
        self.token_menu.aboutToShow.connect(self._fill_token_menu)
        self.btn_token.setMenu(self.token_menu)
        g.addWidget(self.btn_token, 1, 3)
        self.lbl_scope = QLabel("")
        self.lbl_scope.setWordWrap(True)
        self.lbl_scope.setStyleSheet(f"color: {HINT}; font-weight: normal;")
        g.addWidget(self.lbl_scope, 2, 0, 1, 4)
        g.setColumnStretch(1, 1)
        g.setColumnStretch(3, 1)
        return box

    def _build_preview_panel(self) -> QWidget:
        box = QGroupBox("Preview — what the parser will write for this email")
        v = QVBoxLayout(box)
        self.lbl_out_name = QLabel("")
        f = QFont(MONO)
        f.setPointSize(f.pointSize() + 3)
        f.setBold(True)
        self.lbl_out_name.setFont(f)
        self.lbl_out_name.setObjectName("outname")
        self.lbl_out_name.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.lbl_out_name)
        self.lbl_out_where = QLabel("")
        self.lbl_out_where.setWordWrap(True)
        self.lbl_out_where.setStyleSheet(f"font-weight: normal; color:{HINT};")
        v.addWidget(self.lbl_out_where)
        self.lbl_warn = QLabel("")
        self.lbl_warn.setWordWrap(True)
        self.lbl_warn.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_warn.setStyleSheet("font-weight: normal;")
        v.addWidget(self.lbl_warn)
        self.txt_out = QPlainTextEdit()
        self.txt_out.setObjectName("preview")
        self.txt_out.setReadOnly(True)
        self.txt_out.setFont(MONO)
        self.txt_out.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        v.addWidget(self.txt_out, 1)
        return box

    # ------------------------------------------------------------ properties
    @property
    def lookup_path(self) -> str:
        return self._lookup_path

    @property
    def output_format(self) -> str:
        return _combo_value(self.fmt_combo) or "db"

    @property
    def filename_pattern(self) -> str:
        return self.pattern_edit.text().strip()

    @property
    def granularity(self) -> str:
        return _combo_value(self.gran_combo) or "day"

    @property
    def folder_outputs(self) -> Dict[str, Dict[str, str]]:
        return copy.deepcopy(self._folder_outputs)

    def _outputs_json(self) -> str:
        return json.dumps({"fmt": (self._cfg.output_format or "db").lower(), "folders": self._folder_outputs},
                          sort_keys=True)

    def _outputs_dirty(self) -> bool:
        return self._outputs_json() != self._saved_outputs

    def _folder_name_settings(self, fk: str) -> Tuple[str, str]:
        o = self._folder_outputs.get(fk) or {}
        pat = o.get("filename_pattern") or self._cfg.filename_pattern or "(payload_datetime)"
        gran = (o.get("file_granularity") or self._cfg.file_granularity or "day").lower()
        return pat, gran

    def _load_folder_output(self):
        """Show the file name / one-file-per of the selected folder."""
        fk = self._folder()
        pat, gran = self._folder_name_settings(fk)
        for w in (self.pattern_edit, self.gran_combo):
            w.blockSignals(True)
        self.pattern_edit.setText(pat)
        _set_combo_value(self.gran_combo, gran)
        for w in (self.pattern_edit, self.gran_combo):
            w.blockSignals(False)
        if fk:
            own = fk in self._folder_outputs
            self.lbl_scope.setText(f"File name for <b>{folder_label(fk)}</b>" +
                                   ("" if own else " (not set yet: using the parser's default)") +
                                   ". Each folder of this parser can have its own.")
        else:
            self.lbl_scope.setText("")

    # ------------------------------------------------------------ helpers
    def _source_readable(self) -> bool:
        c = self._cfg
        if getattr(c, "webhook_enabled", False):
            return bool(getattr(c, "webhook_url", ""))
        if getattr(c, "bdc_backup_enabled", False):
            return bool(getattr(c, "bdc_backup_folder", ""))
        if getattr(c, "csv_source_enabled", False):
            return bool(getattr(c, "csv_source_folder", ""))
        if (getattr(c, "source_type", "outlook") or "outlook").lower() == "imap":
            return False
        return bool(c.folder_paths)

    def _status(self, html: str):
        self.lbl_status.setText(html)

    def _mapped(self) -> set:
        return {s.lower() for s in lookup_store.list_senders(self._lookup_path)}

    def _folder(self) -> str:
        d = self.folder_combo.currentData()
        return "" if d is None else str(d)

    def _dirty(self) -> bool:
        if not self._sender:
            return False
        if self._is_new_sender:
            fm = copy.deepcopy(self._clean_entry().get("formats") or {})
            fs = fm.get("S")
            # the col1, col2 ... names filled in automatically are not an edit
            if isinstance(fs, dict) and set(fs) == {"columns"} and \
                    all(PLACEHOLDER_RE.match(str(c)) for c in fs["columns"] or []):
                fm.pop("S")
            return bool(fm)
        return json.dumps(self._entry, sort_keys=True) != self._saved_json

    def _lookup_to_save(self) -> bool:
        # a new sender can be saved even when every name was kept as it arrives
        return self._dirty() or (bool(self._sender) and self._is_new_sender and bool(self._rows))

    def _can_save(self) -> bool:
        return self._lookup_to_save() or self._outputs_dirty()

    def _update_dirty_label(self):
        if self._outputs_dirty() and not self._dirty():
            self.lbl_dirty.setText(_pill("Not saved", AMBER, AMBER_BG) +
                                   " &nbsp;Output / file name changed: press Save to keep it.")
        elif not self._sender:
            self.lbl_dirty.setText("")
        elif self._dirty():
            self.lbl_dirty.setText(_pill("Not saved", AMBER, AMBER_BG) +
                                   " &nbsp;The parser uses the mapping after you press Save.")
        elif self._is_new_sender:
            self.lbl_dirty.setText(_pill("Not mapped yet", AMBER, AMBER_BG) +
                                   " &nbsp;Check the preview, then press Save to add this sender.")
        else:
            self.lbl_dirty.setText(_pill("Saved", GREEN, GREEN_BG) + " &nbsp;The parser uses this mapping.")
        self.btn_save.setEnabled(self._can_save())

    def _confirm_discard(self, closing: bool = False) -> bool:
        if not (self._dirty() or (closing and self._outputs_dirty())):
            return True
        what = f"The mapping for {self._sender}" if self._dirty() else "The output / file name settings"
        r = QMessageBox.question(
            self, "Not saved", f"{what} is not saved. Save it first?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel)
        if r == QMessageBox.StandardButton.Save:
            return self._save()
        return r == QMessageBox.StandardButton.Discard

    def closeEvent(self, ev):
        if self._confirm_discard(closing=True):
            ev.accept()
            self.accept()
        else:
            ev.ignore()

    def reject(self):  # Esc
        self.close()

    # ------------------------------------------------------------ folder + sender
    def _fill_folder_combo(self):
        cur = self._folder()
        mapped = self._mapped()
        self.folder_combo.blockSignals(True)
        self.folder_combo.clear()
        for fk in self._folders:
            senders = self._by_folder.get(fk)
            label = folder_label(fk)
            if senders is not None:
                new = sum(1 for s in senders if s["sender"].lower() not in mapped)
                label += f"   ({len(senders)} sender{'s' if len(senders) != 1 else ''}" + \
                         (f", {new} not mapped)" if new else ")")
            self.folder_combo.addItem(label, fk)
            self.folder_combo.setItemData(self.folder_combo.count() - 1, fk, Qt.ItemDataRole.ToolTipRole)
        i = self.folder_combo.findData(cur)
        self.folder_combo.setCurrentIndex(i if i >= 0 else 0)
        self.folder_combo.setEnabled(self.folder_combo.count() > 1)
        self.folder_combo.blockSignals(False)

    def _scan(self):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self._status("Reading the newest emails (read-only)…")
        QApplication.processEvents()
        try:
            self._by_folder = list_senders_by_folder(self._cfg)
            err = ""
        except Exception as e:
            err = str(e)
        finally:
            QApplication.restoreOverrideCursor()
        if err:
            self._status(f"<span style='color:{AMBER}'>Could not read the emails: {err}</span> "
                         "Use <b>Paste sample…</b> instead.")
            return
        self._fill_folder_combo()
        if not self._sender:
            # open on the first folder that has a sender without a mapping, else the first folder
            mapped = self._mapped()
            for i in range(self.folder_combo.count()):
                ss = self._by_folder.get(self.folder_combo.itemData(i)) or []
                if any(s["sender"].lower() not in mapped for s in ss):
                    self.folder_combo.setCurrentIndex(i)
                    break
        self._folder_changed(force=True)

    def _fill_sender_combo(self):
        fk = self._folder()
        mapped = self._mapped()
        senders = list(self._by_folder.get(fk) or [])
        self.sender_combo.blockSignals(True)
        self.sender_combo.clear()
        for s in senders:
            ok = s["sender"].lower() in mapped
            txt = f"{source_name(s['sender'], fk)}   ·   {s['count']} recent, latest {s['latest'][5:16]}   " + \
                  ("✔ mapped" if ok else "⚠ not mapped")
            self.sender_combo.addItem(txt, s["sender"])
            self.sender_combo.setItemData(self.sender_combo.count() - 1, f"{fk} > {s['sender']}",
                                          Qt.ItemDataRole.ToolTipRole)
            self.sender_combo.setItemData(self.sender_combo.count() - 1,
                                          QColor(GREEN) if ok else QColor(AMBER), Qt.ItemDataRole.ForegroundRole)
        if self._sender and self._pasted_sender and self.sender_combo.findData(self._sender) < 0:
            self.sender_combo.addItem(f"{source_name(self._sender, fk)}   ·   pasted sample", self._sender)
        i = self.sender_combo.findData(self._sender)
        self.sender_combo.setCurrentIndex(i if i >= 0 else (0 if self.sender_combo.count() else -1))
        self.sender_combo.blockSignals(False)
        return senders

    def _folder_changed(self, force: bool = False):
        if not force:
            self._pasted_sender = False      # a new folder means a new sender
        self._load_folder_output()
        senders = self._fill_sender_combo()
        fk = self._folder()
        if not senders:
            if fk in self._by_folder:
                self._status(f"No emails found in {folder_label(fk)}. Pick another folder or paste a sample.")
            return
        names = [str(x["sender"]) for x in senders]
        if self._sender in names or (self._pasted_sender and self._sender):
            s = self._sender
        else:
            mapped = self._mapped()
            s = next((n for n in names if n.lower() not in mapped), names[0])
        i = self.sender_combo.findData(s)
        if i >= 0:
            self.sender_combo.setCurrentIndex(i)
        if force or s != self._sender:
            self._choose_sender(s)

    def _sender_picked(self):
        self._pasted_sender = False
        self._choose_sender(str(self.sender_combo.currentData() or ""))

    def _choose_sender(self, s: str):
        if s == self._sender and self._msgs:
            return
        if not self._confirm_discard():
            i = self.sender_combo.findData(self._sender)
            if i >= 0:
                self.sender_combo.setCurrentIndex(i)
            return
        self._set_sender(s)
        if s and self._source_readable():
            self._load_latest()
        self._show_message()

    def _set_sender(self, sender: str):
        self._sender = sender
        self._msgs, self._msg_idx = [], 0
        self._entry, self._is_new_sender = {}, False
        if sender:
            try:
                entry = lookup_store.get_sender_entry(self._lookup_path, sender)
            except Exception as e:
                entry = None
                QMessageBox.warning(self, "Lookup file", str(e))
            if entry is None:
                self._is_new_sender = True
                entry = {"formats": {}}
            self._entry = entry
        self._saved_json = json.dumps(self._entry, sort_keys=True) if sender and not self._is_new_sender else ""
        self._show_sender_status()

    def _show_sender_status(self):
        if not self._sender:
            self._status("Pick a folder and a sender.")
        elif self._is_new_sender:
            self._status(_pill("New source", AMBER, AMBER_BG) +
                         f" &nbsp;{self._sender} is not in the lookup file yet. Name its values in the table "
                         "(or start from a similar sender), check the preview, then Save.")
        else:
            self._status(_pill("Mapped", GREEN, GREEN_BG) +
                         f" &nbsp;Check that each value in the table matches its header name.")

    def _load_latest(self):
        fk = self._folder()
        c = copy.deepcopy(self._cfg)
        paths = [p for p in (self._cfg.folder_paths or []) if folder_key(self._cfg, p) == fk]
        if paths:
            c.folder_paths = paths
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._msgs = fetch_recent_messages(c, self._sender, max_results=10)
        except Exception as e:
            self._msgs = []
            self._status(f"<span style='color:{AMBER}'>Could not read emails: {e}</span> Use <b>Paste sample…</b>.")
        finally:
            QApplication.restoreOverrideCursor()
        self._msg_idx = 0

    def _paste_sample(self):
        dlg = PasteSampleDialog(self, sender=self._sender)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        m = dlg.message()
        if m["sender"] != self._sender:
            if not self._confirm_discard():
                return
            self._set_sender(m["sender"])
            self._pasted_sender = True
            self._fill_sender_combo()
        self._msgs.insert(0, m)
        self._msg_idx = 0
        self._show_message()

    def _step_msg(self, d: int):
        if self._msgs:
            self._msg_idx = max(0, min(len(self._msgs) - 1, self._msg_idx + d))
            self._show_message()

    def _current_msg(self) -> Optional[Dict[str, Any]]:
        return self._msgs[self._msg_idx] if 0 <= self._msg_idx < len(self._msgs) else None

    def _payloads(self) -> List[Tuple[str, List[str]]]:
        m = self._current_msg()
        return _payloads_from_body(m.get("body") or "")[1] if m else []

    def _msg_type(self) -> str:
        p = self._payloads()
        if p:
            return p[0][0]
        f = self._entry.get("formats") or {}
        if (f.get("S") or {}).get("columns"):
            return "S"
        return "D" if f.get("D") else "S"

    def _show_message(self):
        m = self._current_msg()
        self.btn_prev.setEnabled(self._msg_idx > 0)
        self.btn_next.setEnabled(self._msg_idx < len(self._msgs) - 1)
        if not m:
            self.lbl_nav.setText("No email loaded")
            self.lbl_msg_meta.setText("")
            self.txt_body.setPlainText("")
        else:
            self.lbl_nav.setText(f"Email {self._msg_idx + 1} of {len(self._msgs)}")
            fp = folder_label(" > ".join(m.get("folder_path") or [])) or "pasted sample"
            self.lbl_msg_meta.setText(f"<b>{m.get('subject') or '(no subject)'}</b><br>"
                                      f"Received {m.get('received_time')} · {fp}")
            body, payloads = _payloads_from_body(m.get("body") or "")
            self.txt_body.setPlainText(body)
            self._highlight_payload_lines()
        self._rebuild()
        self._schedule_preview()

    def _highlight_payload_lines(self):
        sels = []
        doc = self.txt_body.document()
        for i in range(doc.blockCount()):
            blk = doc.findBlockByNumber(i)
            t = blk.text().strip().strip('"').strip("'")
            if re.match(r"^(\[\d+\])?#[SD],", t):
                sel = QTextEdit.ExtraSelection()
                sel.format.setBackground(PAYLOAD_BG)
                sel.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
                sel.cursor = QTextCursor(blk)
                sels.append(sel)
        self.txt_body.setExtraSelections(sels)

    # ------------------------------------------------------------ entry helpers
    def _fmt(self, key: str, create: bool = True) -> Dict[str, Any]:
        if create:
            return self._entry.setdefault("formats", {}).setdefault(key, {})
        return (self._entry.get("formats") or {}).get(key) or {}

    def _bundle(self) -> Dict[str, Any]:
        return lookup_bundle_from_entry(self._entry)

    def _emit(self, create: bool = False) -> Dict[str, Any]:
        fs = self._fmt("S", create=create)
        emit = fs.get("emit_d")
        if not isinstance(emit, dict):
            emit = _default_emit_config_S_to_D(self._bundle()["S"])
            # the generic default names C_S / Source; drop references to headers this sender doesn't have
            have = set(_uniquify([str(c) for c in (self._bundle()["S"].get("columns") or [])]))
            for k in [k for k in emit if k.endswith("_from")]:
                if emit[k] not in have:
                    emit.pop(k)
            if emit.get("timestamp_field") not in have:
                emit["timestamp_field"] = ""
            if create:
                fs["emit_d"] = emit
        return emit

    def _first_row(self) -> Optional[Tuple[List[str], Dict[str, str]]]:
        t = self._msg_type()
        toks = next((tk for tg, tk in self._payloads() if tg == t), None)
        if toks is None:
            return None
        build = _build_row_for_S if t == "S" else _build_row_for_D
        headers, data_map, _d, _p = build(toks, self._bundle(), self._cfg.missing_value)
        return list(headers), dict(data_map)

    def _rename_refs(self, renames: Dict[str, str], fmt_key: str):
        """Keep output settings pointing at a header after it is renamed."""
        if not renames:
            return
        f = self._fmt(fmt_key)
        if isinstance(f.get("output_columns"), list):
            f["output_columns"] = [renames.get(c, c) for c in f["output_columns"]]
        if fmt_key == "D" and isinstance(f.get("columns"), list):
            f["columns"] = [renames.get(c, c) for c in f["columns"]]
        emit = f.get("emit_d")
        if fmt_key == "S" and isinstance(emit, dict):
            for k in list(emit.keys()):
                if k.endswith("_from") and emit[k] in renames:
                    emit[k] = renames[emit[k]]
            if emit.get("timestamp_field") in renames:
                emit["timestamp_field"] = renames[emit["timestamp_field"]]
            if isinstance(emit.get("param_order"), list):
                emit["param_order"] = [renames.get(c, c) for c in emit["param_order"]]
            if isinstance(emit.get("param_labels"), dict):
                emit["param_labels"] = {renames.get(k, k): v for k, v in emit["param_labels"].items()}

    # ------------------------------------------------------------ the table
    def _columns(self) -> List[Tuple[str, str]]:
        """(key, title) of the table columns for the current message type + output format."""
        t, fmt = self._msg_type(), self.output_format
        if t == "D" and fmt == "txt":
            return [("label_in", "Label in email"), ("value", "Value in this email"), ("name", "Header name")]
        if t == "S":
            return [("write", "Write"), ("value", "Value in this email"), ("name", "Header name")]
        return [("write", "Write"), ("label_in", "Label in email"), ("value", "Value in this email"),
                ("name", "Header name")]

    def _build_rows(self) -> List[Dict[str, Any]]:
        t = self._msg_type()
        payloads = self._payloads()
        rows: List[Dict[str, Any]] = []
        if t == "S":
            fs = self._fmt("S", create=False)
            cols = [str(c) for c in (fs.get("columns") or [])]
            toks = next((tk for tg, tk in payloads if tg == "S"), [])
            if self._is_new_sender and not cols and toks:
                cols = [f"col{i + 1}" for i in range(len(toks))]
                self._fmt("S")["columns"] = cols
            n = max(len(cols), len(toks))
            names = _uniquify(cols + [f"col{i + 1}" for i in range(len(cols), n)])
            for i in range(n):
                rows.append({"kind": "s", "pos": i, "value": toks[i] if i < len(toks) else None,
                             "name": cols[i] if i < len(cols) else "", "header": names[i]})
            return rows
        fd = self._fmt("D", create=False)
        label_map = {str(k): str(v) for k, v in (fd.get("label_map") or {}).items()}
        toks = next((tk for tg, tk in payloads if tg == "D"), [])
        pairs: List[Tuple[str, str]] = []
        try:
            ih = toks.index("##")
        except ValueError:
            ih = -1
        fixed = []
        if ih >= 0:
            vals = toks[ih + 1: ih + 8]
            for n, i in (("XYZ", 0), ("TAG", 1), ("K1", 2), ("M2", 4)):
                if i < len(vals):
                    fixed.append((n, vals[i]))
            i = ih + 8
            while i + 1 < len(toks):
                k = toks[i].strip()
                if k and k not in ("**", "##"):
                    pairs.append((k, toks[i + 1]))
                i += 2
        for lab, val in pairs:
            rows.append({"kind": "d", "label": lab, "value": val, "name": label_map.get(lab, lab),
                         "header": label_map.get(lab, lab)})
        have = {r["header"] for r in rows}
        for n, v in fixed:
            if n not in have:
                rows.append({"kind": "fixed", "label": n, "value": v, "name": n, "header": n})
                have.add(n)
        for c in (fd.get("columns") or []):
            if str(c) not in have:
                rows.append({"kind": "col", "label": "", "value": None, "name": str(c), "header": str(c)})
                have.add(str(c))
        return rows

    def _write_state(self) -> Dict[str, bool]:
        t, fmt = self._msg_type(), self.output_format
        if fmt == "txt" and t == "S":
            order = set(self._emit().get("param_order") or [])
            return {r["header"]: r["header"] in order for r in self._rows}
        sel = self._fmt(t, create=False).get("output_columns")
        return {r["header"]: (not sel) or r["header"] in sel for r in self._rows}

    def _rebuild(self):
        self._loading = True
        try:
            t, fmt = self._msg_type(), self.output_format
            has = bool(self._sender)
            kind = "#S line — values by position" if t == "S" else "#D line — labelled values"
            self.lbl_kind.setText(f"<b>{kind}</b>" if has else "Pick a folder and a sender.")
            senders = [s for s in lookup_store.list_senders(self._lookup_path) if s.lower() != self._sender.lower()]
            show_start = has and self._is_new_sender and bool(senders)
            self.lbl_start_from.setVisible(show_start)
            self.start_from.setVisible(show_start)
            if show_start:
                self.start_from.clear()
                self.start_from.addItem("— a similar sender's mapping —", "")
                # name each mapped sender by the folder(s) it sends to: 'SEAI_L1_logger@…'
                where: Dict[str, List[str]] = {}
                for fk, ss in (self._by_folder or {}).items():
                    for x in ss:
                        where.setdefault(x["sender"].lower(), []).append(fk)
                items = []
                for s in senders:
                    fks = where.get(s.lower())
                    if fks:
                        items += [(source_name(s, fk), s, f"{fk} > {s}") for fk in fks]
                    else:
                        items.append((f"{s}   ·   not in this parser's folders", s, s))
                for label, s, tip in sorted(items, key=lambda x: (x[0].endswith("folders"), x[0].lower())):
                    self.start_from.addItem(label, s)
                    self.start_from.setItemData(self.start_from.count() - 1, tip, Qt.ItemDataRole.ToolTipRole)

            self._rows = self._build_rows() if has else []
            cols = self._columns()
            ci = {k: i for i, (k, _t) in enumerate(cols)}
            self.table.clear()
            self.table.setColumnCount(len(cols))
            self.table.setHorizontalHeaderLabels([title for _k, title in cols])
            self.table.setRowCount(len(self._rows))
            write = self._write_state() if has else {}
            labels = {str(k): str(v) for k, v in (self._emit().get("param_labels") or {}).items()} \
                if (t == "S" and fmt == "txt" and has) else {}
            for r, row in enumerate(self._rows):
                if "write" in ci:
                    it = QTableWidgetItem()
                    it.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                    it.setCheckState(Qt.CheckState.Checked if write.get(row["header"]) else Qt.CheckState.Unchecked)
                    self.table.setItem(r, ci["write"], it)
                if "label_in" in ci:
                    self.table.setItem(r, ci["label_in"], _item(row.get("label", ""), mono=True,
                                                                grey=row["kind"] != "d"))
                v = row["value"]
                self.table.setItem(r, ci["value"], _item("(not in this email)" if v is None else v,
                                                         mono=v is not None, grey=v is None))
                editable = row["kind"] in ("s", "d")
                name = row["name"] if row["kind"] != "s" else (row["name"] or row["header"])
                unnamed = row["kind"] == "s" and PLACEHOLDER_RE.match(name or "")
                tip = "Not named yet — type the header name" if unnamed else (
                    "Fixed #D field" if row["kind"] == "fixed" else "")
                nit = _item(name, editable=editable, bg=(UNNAMED_BG if unnamed else NAME_BG if editable else None),
                            tip=tip)
                if row["kind"] == "d" and row["name"] != row["label"]:
                    f = nit.font()
                    f.setBold(True)
                    nit.setFont(f)
                    nit.setToolTip(f"Renamed from {row['label']}")
                self.table.setItem(r, ci["name"], nit)
                if "label" in ci:
                    self.table.setItem(r, ci["label"], _item(labels.get(row["header"], row["header"]),
                                                             editable=True, bg=NAME_BG))
            hv = self.table.horizontalHeader()
            for i, (k, _t) in enumerate(cols):
                hv.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents if k == "write"
                                        else QHeaderView.ResizeMode.Stretch)

            s_mode = has and t == "S"
            self.btn_add.setVisible(s_mode)
            self.btn_del.setVisible(s_mode)
            if not has:
                hint = ""
            elif fmt == "txt" and t == "D":
                hint = "TXT copies incoming #D lines unchanged (only the timestamp can change). Header names " \
                       "only matter for CSV/database output."
            elif fmt == "txt":
                hint = "Ticked values go after the battery field, as header name,value (in the order ticked)."
            else:
                hint = "Ticked headers are written (after subject, sender, received_time)."
            self.lbl_table_hint.setText(hint)

            # #D line fields
            self.line_box.setVisible(has and fmt == "txt" and t == "S")
            self.d_txt_box.setVisible(has and fmt == "txt" and t == "D")
            row0 = self._first_row() if has else None
            headers = row0[0] if row0 else [r["header"] for r in self._rows]
            values = row0[1] if row0 else {}
            if has and fmt == "txt" and t == "S":
                emit = self._emit()
                for fld, key, dflt in ((self.f_xyz, "xyz", ""), (self.f_tag, "tag", ""), (self.f_m2, "m2", "M2"),
                                       (self.f_k1, "k1", "K1"), (self.f_batl, "battery_label", "BATTERY"),
                                       (self.f_batv, "battery_value", "12")):
                    fld.fill(headers, values)
                    frm = str(emit.get(f"{key}_from", "") or "")
                    fixed = str(emit.get(key, "") or "")
                    fld.set_value(fixed if (fixed or frm) else dflt, "" if fixed else frm)
                self._fill_ts(self.ts_s, [h for h in headers if re.fullmatch(r"\d{10,14}", values.get(h, ""))],
                              str(emit.get("timestamp_field", "") or ""), keep_label="Time inside the message")
            if has and fmt == "txt" and t == "D":
                self._fill_ts(self.ts_d, [], str(self._fmt("D", create=False).get("timestamp_field", "") or ""),
                              keep_label="Keep the time in the #D line")
        finally:
            self._loading = False
        self._update_dirty_label()

    def _fill_ts(self, combo: QComboBox, headers: List[str], current: str, keep_label: str):
        combo.blockSignals(True)
        combo.clear()
        if keep_label:
            combo.addItem(keep_label, "")
        for h in headers:
            combo.addItem(f"Value of '{h}'", h)
        for lbl, val in TS_RULES:
            combo.addItem(lbl, val)
        _set_combo_value(combo, current)
        combo.blockSignals(False)

    def _table_changed(self, item: QTableWidgetItem):
        if self._loading or not self._sender:
            return
        cols = [k for k, _t in self._columns()]
        key = cols[item.column()]
        row = self._rows[item.row()]
        t, fmt = self._msg_type(), self.output_format
        rebuild = False
        if key == "name" and row["kind"] == "s":
            new = item.text().strip() or f"col{row['pos'] + 1}"
            fs = self._fmt("S")
            names = [str(c) for c in (fs.get("columns") or [])]
            while len(names) <= row["pos"]:
                names.append(f"col{len(names) + 1}")
            old = names[row["pos"]]
            names[row["pos"]] = new
            fs["columns"] = names
            if old != new:
                self._rename_refs({row["header"]: _uniquify(names)[row["pos"]]}, "S")
            rebuild = True
        elif key == "name" and row["kind"] == "d":
            new = item.text().strip() or row["label"]
            fd = self._fmt("D")
            lm = {str(k): str(v) for k, v in (fd.get("label_map") or {}).items()}
            if new == row["label"]:
                lm.pop(row["label"], None)
            else:
                lm[row["label"]] = new
            fd["label_map"] = lm
            if new != row["header"]:
                self._rename_refs({row["header"]: new}, "D")
            rebuild = True
        elif key == "write":
            on = item.checkState() == Qt.CheckState.Checked
            h = row["header"]
            if fmt == "txt" and t == "S":
                emit = self._emit(create=True)
                order = [x for x in (emit.get("param_order") or []) if x != h]
                if on:
                    order.append(h)
                emit["param_order"] = order
            else:
                f = self._fmt(t)
                natural = [r["header"] for r in self._rows]
                sel = list(f.get("output_columns") or natural)
                sel = [x for x in sel if x != h]
                if on:
                    sel.append(h)
                # keep the natural order whenever every ticked header is in it
                ordered = [x for x in natural if x in sel]
                if len(ordered) == len(sel) and set(ordered) == set(sel):
                    sel = ordered
                if sel == natural:
                    f.pop("output_columns", None)
                else:
                    f["output_columns"] = sel
        elif key == "label":
            emit = self._emit(create=True)
            labels = {str(k): str(v) for k, v in (emit.get("param_labels") or {}).items()}
            lbl = item.text().strip()
            if lbl and lbl != row["header"]:
                labels[row["header"]] = lbl
            else:
                labels.pop(row["header"], None)
            emit["param_labels"] = labels
        if rebuild:
            QTimer.singleShot(0, self._rebuild)
        self._schedule_preview()

    def _s_add_row(self):
        fs = self._fmt("S")
        cols = list(fs.get("columns") or [r["header"] for r in self._rows])
        cols.append(f"col{len(cols) + 1}")
        fs["columns"] = cols
        self._rebuild()
        self._schedule_preview()

    def _s_remove_row(self):
        fs = self._fmt("S")
        cols = list(fs.get("columns") or [])
        if cols:
            cols.pop()
            fs["columns"] = cols
            self._rebuild()
            self._schedule_preview()

    def _copy_from(self):
        other = str(self.start_from.currentData() or "")
        if not other:
            return
        src = lookup_store.get_sender_entry(self._lookup_path, other)
        if src is not None:
            self._entry = copy.deepcopy(src)
            self._rebuild()
            self._schedule_preview()

    def _line_changed(self):
        if self._loading or not self._sender:
            return
        if self.output_format != "txt":
            return
        if self._msg_type() == "S":
            emit = self._emit(create=True)
            for fld, key in ((self.f_xyz, "xyz"), (self.f_tag, "tag"), (self.f_m2, "m2"), (self.f_k1, "k1"),
                             (self.f_batl, "battery_label"), (self.f_batv, "battery_value")):
                fixed, frm = fld.value()
                emit.pop(key, None)
                emit.pop(f"{key}_from", None)
                if frm:
                    emit[f"{key}_from"] = frm
                else:
                    emit[key] = fixed
            emit["timestamp_field"] = _combo_value(self.ts_s)
            # a header used for a #D line field is not repeated in the values
            used = {emit.get(k) for k in ("xyz_from", "tag_from", "m2_from")} - {None, ""}
            if used & set(emit.get("param_order") or []):
                emit["param_order"] = [h for h in emit["param_order"] if h not in used]
                QTimer.singleShot(0, self._rebuild)
        else:
            fd = self._fmt("D")
            v = _combo_value(self.ts_d)
            if v:
                fd["timestamp_field"] = v
            else:
                fd.pop("timestamp_field", None)
        self._schedule_preview()

    def _output_changed(self, rebuild: bool = False):
        self._cfg.output_format = self.output_format
        fk = self._folder()
        pat, gran = self.pattern_edit.text().strip(), self.granularity
        if fk:
            if (pat, gran) != self._folder_name_settings(fk) or fk in self._folder_outputs:
                self._folder_outputs[fk] = {"filename_pattern": pat, "file_granularity": gran}
                self.lbl_scope.setText(f"File name for <b>{folder_label(fk)}</b>. "
                                       "Each folder of this parser can have its own.")
        else:
            self._cfg.file_granularity = gran
            self._cfg.filename_pattern = pat
        is_file = self.output_format in ("csv", "txt")
        for w in (self.lbl_gran, self.gran_combo, self.lbl_pat, self.pattern_edit, self.btn_token):
            w.setVisible(is_file)
        if rebuild:
            self._rebuild()
        self._schedule_preview()

    # ------------------------------------------------------------ token menu
    def _fill_token_menu(self):
        self.token_menu.clear()
        toks = (self._last_preview or {}).get("name_tokens") or {}

        def add(menu, key, note):
            a = menu.addAction(f"({key})    {note}")
            a.triggered.connect(lambda _=False, k=key: self._insert_token(k))

        for k in ("payload_datetime", "transmit_time", "prefix", "date"):
            add(self.token_menu, k, toks.get(k, ""))
        add(self.token_menu, "transmit_last10", "transmit time rounded down to 10 min")
        add(self.token_menu, "received_last10", "received time rounded down to 10 min")
        heads = [r["header"] for r in self._rows]
        if heads:
            m = self.token_menu.addMenu("A header value from this email")
            for h in heads:
                add(m, h, toks.get(h, ""))

    def _insert_token(self, key: str):
        self.pattern_edit.insert(f"({key})")
        self.pattern_edit.setFocus()
        self._output_changed()

    # ------------------------------------------------------------ preview
    def _preview_cfg(self) -> EmailParserConfig:
        c = copy.deepcopy(self._cfg)
        c.output_format = self.output_format
        c.file_granularity = self.granularity
        c.filename_pattern = self.pattern_edit.text().strip() or "(payload_datetime)"
        c.folder_outputs = {}   # the preview shows the selected folder's own name
        return c

    def _schedule_preview(self):
        self._update_dirty_label()
        self._preview_timer.start()

    def _update_preview(self):
        self._update_dirty_label()
        m = self._current_msg()
        cfg = self._preview_cfg()
        fmt = cfg.output_format
        if not m:
            self._last_preview = None
            self.lbl_out_name.setText("")
            self.lbl_out_where.setText("Pick a sender (or paste a sample) to see the output.")
            self.lbl_warn.setText("")
            self.txt_out.setPlainText("")
            return
        try:
            pv = preview_message_output(cfg, subject=m.get("subject", ""), sender=m.get("sender") or self._sender,
                                        received_time=m.get("received_time", ""), body=m.get("body", ""),
                                        lookup=self._bundle(), folder_path=m.get("folder_path") or None)
        except Exception as e:
            self._last_preview = None
            self.lbl_out_name.setText("")
            self.lbl_warn.setText(f"<span style='color:{RED}'>Preview failed: {e}</span>")
            self.txt_out.setPlainText("")
            return
        self._last_preview = pv
        if fmt == "db":
            self.lbl_out_name.setText(f"Table {pv['table']}")
            self.lbl_out_where.setText(f"in {cfg.db_path or '(no database file chosen yet)'}")
        else:
            self.lbl_out_name.setText(pv["file_name"])
            dests = []
            if getattr(cfg, "use_local_output", True):
                dests.append(cfg.output_dir or "(no output folder chosen yet)")
            if getattr(cfg, "use_ftp_output", False):
                dests.append(f"FTP {cfg.ftp_host}/{cfg.ftp_remote_dir}".rstrip("/"))
            more = "" if self.granularity == "email" else " Other emails in the same period are added to this file."
            self.lbl_out_where.setText(f"saved to {' and '.join(dests)}.{more}")
        self.txt_out.setPlainText(pv["content"])
        self.lbl_warn.setText(self._warnings(pv, cfg))

    def _warnings(self, pv: Dict[str, Any], cfg: EmailParserConfig) -> str:
        w: List[str] = []
        t = self._msg_type()
        if t == "S" and pv["rows"]:
            cols = [str(c) for c in (self._bundle()["S"].get("columns") or [])]
            n_vals = len(pv["rows"][0]["tokens"])
            if n_vals > len(cols):
                w.append(f"{n_vals - len(cols)} value(s) have no header name")
            unnamed = [c for c in cols if PLACEHOLDER_RE.match(c)]
            if unnamed:
                w.append("Not named yet: " + ", ".join(unnamed))
            dup = sorted({c for c in cols if cols.count(c) > 1})
            if dup:
                w.append("Same header name used twice (a _2 is added): " + ", ".join(dup))
        if cfg.output_format in ("csv", "txt"):
            known = {k.lower() for k in pv["name_tokens"]}
            for mt in TOKEN_RE.finditer(cfg.filename_pattern or ""):
                key = mt.group(1).strip()
                if PERIOD_RE.match(key):
                    if key.lower().startswith(("tx", "transmit", "transit")) and not pv.get("transmit_ts12"):
                        w.append(f"({key}): no Transmit Time in this email, the received time is used")
                    continue
                if key.lower() not in known:
                    w.append(f"({key}) is not a header or token, so it is left out of the name")
                elif not pv["name_tokens"].get(key, pv["name_tokens"].get(key.lower(), "")):
                    w.append(f"({key}) is empty for this email")
            if self.granularity == "email" and not TIMEISH_RE.search(cfg.filename_pattern or ""):
                w.append("The name has no time token, so the received time (HHMMSS) is added")
        if cfg.output_format == "txt":
            for r in pv["rows"]:
                parts = (r.get("line") or "").split(",")
                if r["tag"] != "S" or len(parts) < 10:
                    continue
                if not re.fullmatch(r"\d{12}", parts[9] or ""):
                    w.append(f"The #D timestamp is '{parts[9]}', not 12 digits — check Timestamp")
                empty = [n for n, i in (("XYZ", 3), ("TAG", 4)) if not parts[i].strip()]
                if empty:
                    w.append(f"The #D line has no {' or '.join(empty)} — pick a header or type it in the #D line row")
                break
        if not pv["payloads"]:
            w.append("No #S or #D line in this email — the parser writes an EMPTY line")
        if not w:
            return _pill("Ready", GREEN, GREEN_BG) + " &nbsp;No problems found."
        return _pill("Check", AMBER, AMBER_BG) + " &nbsp;" + " &nbsp;·&nbsp; ".join(w)

    # ------------------------------------------------------------ save
    def _ask_lookup_file(self) -> str:
        """This parser has no lookup file yet: use the project's shared one, or create a new file."""
        start_dir = os.path.dirname(self._shared_lookups[0]) if self._shared_lookups else ""
        if self._shared_lookups:
            shared = self._shared_lookups[0]
            box = QMessageBox(self)
            box.setWindowTitle("Lookup file")
            box.setIcon(QMessageBox.Icon.Question)
            box.setText(f"This parser has no lookup file yet.\n\nSave the mapping for\n{self._sender}\ninto the "
                        f"lookup file your other parsers use?\n\n{shared}\n\n"
                        "All senders live in that one file; other senders are not changed and the previous "
                        "file is kept as a .bak copy.")
            b_shared = box.addButton(f"Use {os.path.basename(shared)}", QMessageBox.ButtonRole.AcceptRole)
            b_new = box.addButton("New file…", QMessageBox.ButtonRole.ActionRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(b_shared)
            box.exec()
            if box.clickedButton() is b_shared:
                return shared
            if box.clickedButton() is not b_new:
                return ""
        path, _ = QFileDialog.getSaveFileName(self, "Create lookup file", start_dir, "JSON (*.json)")
        if path and not path.lower().endswith(".json"):
            path += ".json"
        return path

    def _clean_entry(self) -> Dict[str, Any]:
        e = copy.deepcopy(self._entry)
        fm = e.get("formats") or {}
        for k in list(fm.keys()):
            if not fm[k]:
                fm.pop(k)
        return e

    def _save(self) -> bool:
        lookup = self._lookup_to_save()
        outputs = self._outputs_dirty()
        if not lookup and not outputs:
            return True
        if lookup and not self._save_lookup():
            return False
        self._saved_outputs = self._outputs_json()
        self._update_dirty_label()
        if self.on_saved is not None:
            try:
                self.on_saved()
            except Exception as e:
                QMessageBox.warning(self, "Save", f"The parser settings could not be saved: {e}")
        return True

    def _save_lookup(self) -> bool:
        if not self._sender:
            return False
        entry = self._clean_entry()
        if not entry.get("formats") and self._is_new_sender and self._rows:
            # names kept as they arrive: store the headers so the sender counts as mapped
            t = self._msg_type()
            if t == "S":
                entry.setdefault("formats", {})["S"] = {"columns": [r["header"] for r in self._rows]}
            else:
                entry.setdefault("formats", {})["D"] = {"label_map": {}}
        if not entry.get("formats"):
            QMessageBox.information(self, "Save", "There is nothing to save yet — pick a sender with an email first.")
            return False
        path = self._lookup_path
        if not path:
            path = self._ask_lookup_file()
            if not path:
                return False
        else:
            r = QMessageBox.question(
                self, "Save mapping",
                f"Save the mapping for\n{self._sender}\ninto {os.path.basename(path)}?\n\n"
                "Other senders are not changed and the previous file is kept as a .bak copy. "
                "The parser uses it from its next run.")
            if r != QMessageBox.StandardButton.Yes:
                return False
        try:
            lookup_store.save_sender_entry(path, self._sender, entry)
        except Exception as e:
            QMessageBox.critical(self, "Save failed", str(e))
            return False
        self._lookup_path = path
        self._entry = entry
        self._saved_json = json.dumps(entry, sort_keys=True)
        self._is_new_sender = False
        self._fill_folder_combo()
        self._fill_sender_combo()
        self._show_sender_status()
        self._rebuild()
        return True

# email_parser_dialog.py
"""
"Configure Email/Webhook Parser" dialog.

Every setting is shown (no hidden "Advanced" section), grouped in the order a
parser works: where messages come from -> how their values are named
(header mapping) -> what file is written -> timestamps -> upload -> scan range.
The header mapping itself is edited in HeaderMappingDialog ("Configure headers…").
"""
from __future__ import annotations
from typing import List, Optional
import copy
import os
import re

from PyQt6.QtCore import Qt, QDateTime
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QLineEdit, QPushButton,
    QFileDialog, QListWidget, QListWidgetItem, QMessageBox, QCheckBox, QComboBox,
    QStackedWidget, QWidget, QDateTimeEdit, QGroupBox, QToolButton, QFrame, QScrollArea, QSpinBox, QMenu,
)

from utils.Email_parser.email_parser_core import (
    EmailParserConfig, DEFAULT_MAILBOX, list_outlook_folder_paths
)
from utils.Email_parser.email_parser_ftp import FTPSession
from utils.Email_parser.email_parser_timeshifter import compose_filename_tokens
from utils.Email_parser import lookup_store, ui_theme

from datetime import datetime, timezone, timedelta
try:
    # Python 3.9+
    from zoneinfo import ZoneInfo, available_timezones
except Exception:
    ZoneInfo = None
    def available_timezones():  # fallback; user can install tzdata to populate
        return {"UTC"}


DT_FORMAT = "yyyy-MM-dd HH:mm:ss"

SOURCES = [  # (stored key, label)
    ("Outlook", "Outlook mailbox"),
    ("Webhook", "Webhook feed (HTTP)"),
    ("BDC Backup", "BDC backup folder"),
    ("CSV Source", "Folder of CSV files"),
]
FORMATS = [("db", "Database (.db)"), ("csv", "CSV file (.csv)"), ("txt", "Text file (.txt, #D lines)")]
GRANULARITY = [("email", "each email"), ("day", "each day"), ("week", "each week"), ("month", "each month")]

NAME_TOKENS = [
    ("payload_datetime", "time inside the message (YYMMDDHHMMSS)"),
    ("transmit_time", "Iridium transmit time (YYMMDDHHMMSS)"),
    ("transmit_last10", "transmit time rounded down to 10 min"),
    ("transmit_last5", "transmit time rounded down to 5 min"),
    ("received_last10", "received time rounded down to 10 min"),
    ("date", "received date"),
    ("time", "received time"),
    ("prefix", "logger prefix from the header mapping"),
    ("sender", "sender address"),
    ("folder", "source folder"),
]


def _hhmm_to_minutes(s: str) -> int:
    """
    Parse strings like '+01:15', '-00:30', '1:00', '90' (minutes), or '0'.
    Returns signed minutes. Invalid/blank -> 0.
    """
    raw = (s or "").strip()
    if not raw:
        return 0
    # Pure integer (minutes)
    if re.fullmatch(r"[+-]?\d+", raw):
        try:
            return int(raw)
        except Exception:
            return 0
    # HH:MM with optional sign
    m = re.fullmatch(r"\s*([+-])?\s*(\d{1,2})\s*:\s*(\d{1,2})\s*", raw)
    if not m:
        return 0
    sign = -1 if (m.group(1) == "-") else 1
    hh = int(m.group(2))
    mm = int(m.group(3))
    return sign * (hh * 60 + mm)


def _fmt_offset(td):
    # td can be None for odd zones; treat as zero
    total_min = int((td or timedelta(0)).total_seconds() // 60)
    sign = "+" if total_min >= 0 else "-"
    total_min = abs(total_min)
    hh, mm = divmod(total_min, 60)
    return f"UTC{sign}{hh:02d}:{mm:02d}", (1 if sign == "+" else -1) * (hh * 60 + mm)


def _build_timezone_options(reference_dt=None):
    """
    Returns list[dict]: {"value": "Europe/Berlin", "label": "Europe/Berlin (UTC+02:00)",
    "offset_min": 120, "is_dst": True}. Sorted by offset then name.
    """
    if reference_dt is None:
        reference_dt = datetime.now(timezone.utc)
    if ZoneInfo is None:
        return [{"value": "UTC", "label": "UTC (UTC+00:00)", "offset_min": 0, "is_dst": False}]

    opts = []
    for tz in sorted(available_timezones()):
        zi = ZoneInfo(tz)
        local = reference_dt.astimezone(zi)
        offset_label, offset_min = _fmt_offset(local.utcoffset())
        is_dst = bool(local.dst() and local.dst().total_seconds() != 0)
        opts.append({"value": tz, "label": f"{tz} ({offset_label})", "offset_min": offset_min, "is_dst": is_dst})
    opts.sort(key=lambda r: (r["offset_min"], r["value"]))
    return opts


def _combo_data(combo: QComboBox, default: str = "") -> str:
    d = combo.currentData()
    return default if d is None else str(d)


def _select_data(combo: QComboBox, value: str) -> None:
    for i in range(combo.count()):
        if combo.itemData(i) == value:
            combo.setCurrentIndex(i)
            return


def _hint(text: str) -> QLabel:
    lb = QLabel(text)
    lb.setWordWrap(True)
    lb.setStyleSheet(ui_theme.hint_css())
    return lb


def _row(*widgets, stretch_first: bool = True) -> QWidget:
    """Widgets side by side in one container (a widget, so a form row can be hidden as a whole)."""
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    for i, x in enumerate(widgets):
        h.addWidget(x, 1 if (i == 0 and stretch_first) else 0)
    if not stretch_first:
        h.addStretch(1)
    return w


class EmailParserDialog(QDialog):
    def __init__(self, parent=None, default_db_dir: str = "", initial: Optional[EmailParserConfig] = None,
                 shared_lookups: Optional[List[str]] = None, on_apply=None):
        super().__init__(parent)
        self.setWindowTitle("Configure Email/Webhook Parser")
        # lookup files used by the project's other parsers, most used first
        self._shared_lookups = [p for p in (shared_lookups or []) if p and os.path.isfile(p)]
        # on_apply(cfg): store an EXISTING parser's settings now (Save in Configure headers)
        self._on_apply = on_apply
        self._folder_outputs = copy.deepcopy(getattr(initial, "folder_outputs", None) or {})
        self.setModal(True)
        self.setMinimumSize(1000, 760)
        self.resize(1150, 900)
        self.setSizeGripEnabled(True)

        self._default_db_dir = default_db_dir
        self._initial = initial or EmailParserConfig()
        _init = self._initial

        root = QVBoxLayout(self)
        scroller = QScrollArea(self)
        scroller.setWidgetResizable(True)
        scroller.setFrameShape(QFrame.Shape.NoFrame)
        scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(scroller, 1)
        host = QWidget()
        scroller.setWidget(host)
        page = QVBoxLayout(host)
        page.setContentsMargins(12, 12, 12, 12)
        page.setSpacing(12)

        # ── 1. Parser ──────────────────────────────────────────────────────
        g1 = QGroupBox("1 · Parser")
        f1 = QFormLayout(g1)
        self.name_edit = QLineEdit(_init.parser_name or "")
        if not self.name_edit.text().strip():
            if (_init.output_format or "db").lower() == "db" and _init.db_path:
                self.name_edit.setText(os.path.splitext(os.path.basename(_init.db_path))[0])
            elif _init.output_dir:
                self.name_edit.setText(f"{os.path.basename(_init.output_dir)}_{(_init.output_format or 'db').lower()}")
            else:
                self.name_edit.setText("parser")
        self.name_edit.setToolTip("Shown in the parser list and the log. Also names this parser's state "
                                  "(checkpoints), so keep it unique.")
        f1.addRow("Name:", self.name_edit)

        self.source_combo = QComboBox()
        for key, label in SOURCES:
            self.source_combo.addItem(label, key)
        if getattr(_init, "csv_source_enabled", False):
            init_src = "CSV Source"
        elif getattr(_init, "bdc_backup_enabled", False):
            init_src = "BDC Backup"
        elif getattr(_init, "webhook_enabled", False):
            init_src = "Webhook"
        else:
            init_src = "Outlook"
        _select_data(self.source_combo, init_src)
        f1.addRow("Messages come from:", self.source_combo)

        self.auto_run_check = QCheckBox("Run automatically every")
        self.auto_run_check.setChecked(_init.auto_run)
        self.auto_run_spin = QSpinBox()
        self.auto_run_spin.setRange(1, 1440)
        self.auto_run_spin.setSuffix(" min")
        self.auto_run_spin.setValue(max(1, int(getattr(_init, "auto_run_interval_min", 15) or 15)))
        self.auto_run_spin.setMinimumWidth(self.auto_run_spin.fontMetrics().horizontalAdvance("1440 min") + 34)
        self.auto_run_spin.setToolTip("This parser's own schedule; each parser can use a different interval.")
        self.auto_run_spin.setEnabled(self.auto_run_check.isChecked())
        self.auto_run_check.toggled.connect(self.auto_run_spin.setEnabled)
        f1.addRow("Auto-run:", _row(self.auto_run_check, self.auto_run_spin, stretch_first=False))
        self.refresh_tabs_check = QCheckBox("Refresh the project pages after each run")
        self.refresh_tabs_check.setChecked(bool(getattr(_init, "refresh_tabs", False)))
        f1.addRow("", self.refresh_tabs_check)
        page.addWidget(g1)

        # ── 2. Source ──────────────────────────────────────────────────────
        self.g_source = QGroupBox("2 · Source")
        v2 = QVBoxLayout(self.g_source)
        self.stack = QStackedWidget()
        self.page_outlook = self._build_page_outlook()
        self.page_webhook = self._build_page_webhook()
        self.page_bdc = self._build_page_bdc()
        self.page_csv = self._build_page_csv()
        for p in (self.page_outlook, self.page_webhook, self.page_bdc, self.page_csv):
            self.stack.addWidget(p)
        v2.addWidget(self.stack)
        page.addWidget(self.g_source)

        # ── 3. Header mapping ──────────────────────────────────────────────
        g3 = QGroupBox("3 · Header mapping (lookup)")
        v3 = QVBoxLayout(g3)
        v3.addWidget(_hint(
            "The header mapping names every value in an incoming message (per sender) and decides which "
            "headers go into the output. Open Configure headers to check it against the newest real email, "
            "map a new source, and preview the exact output file. It is saved in the lookup JSON below."))
        # a NEW parser starts on the lookup file the other parsers share (one file holds every sender)
        _lk = _init.lookup_path or ("" if initial is not None else (self._shared_lookups[:1] or [""])[0])
        self.lookup_edit = QLineEdit(_lk)
        self.lookup_edit.setPlaceholderText("No lookup file — values are named col1, col2, … (or by their #D labels)")
        self.lookup_edit.textChanged.connect(self._refresh_lookup_info)
        self.btn_cfg_headers = QPushButton("Configure headers…")
        f = self.btn_cfg_headers.font()
        f.setBold(True)
        self.btn_cfg_headers.setFont(f)
        self.btn_cfg_headers.clicked.connect(self._open_header_mapping)
        btn_load = QToolButton()
        btn_load.setText("Load…")
        btn_load.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        m = QMenu(btn_load)
        m.addAction("Lookup file (.json)…", self._pick_lookup_file)
        m.addAction("Folder of per-sender files…", self._pick_lookup_folder)
        m.addSeparator()
        m.addAction("No lookup (clear)", lambda: self.lookup_edit.setText(""))
        btn_load.setMenu(m)
        lrow = QHBoxLayout()
        lrow.addWidget(QLabel("Lookup:"))
        lrow.addWidget(self.lookup_edit, 1)
        lrow.addWidget(self.btn_cfg_headers)
        lrow.addWidget(btn_load)
        v3.addLayout(lrow)
        self.lbl_lookup_info = _hint("")
        v3.addWidget(self.lbl_lookup_info)
        page.addWidget(g3)

        # ── 4. Output ──────────────────────────────────────────────────────
        g4 = QGroupBox("4 · Output")
        self.out_form = QFormLayout(g4)
        self.out_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.format_combo = QComboBox()
        for val, lbl in FORMATS:
            self.format_combo.addItem(lbl, val)
        _select_data(self.format_combo, (_init.output_format or "db").lower())
        self.out_form.addRow("Write to:", self.format_combo)

        self.db_path_edit = QLineEdit(_init.db_path or "")
        btn_browse_db = QPushButton("Browse…")
        btn_browse_db.clicked.connect(self._pick_db_path)
        self.db_row = _row(self.db_path_edit, btn_browse_db)
        self.out_form.addRow("Database file:", self.db_row)

        self.chk_write_local = QCheckBox("Save files in a local folder")
        self.chk_write_local.setChecked(getattr(_init, "use_local_output", True))
        self.out_form.addRow("", self.chk_write_local)

        self.output_dir_edit = QLineEdit(_init.output_dir or "")
        btn_browse_dir = QPushButton("Choose…")
        btn_browse_dir.clicked.connect(self._pick_output_dir)
        self.dir_row = _row(self.output_dir_edit, btn_browse_dir)
        self.out_form.addRow("Output folder:", self.dir_row)

        self.retention_spin = QSpinBox()
        self.retention_spin.setRange(0, 3650)
        self.retention_spin.setSuffix(" days")
        self.retention_spin.setSpecialValueText("Never (keep all files)")
        self.retention_spin.setValue(int(getattr(_init, "local_retention_days", 0) or 0))
        self.retention_spin.setToolTip(
            "Delete exported .txt/.csv/.vrf files in the output folder once they are older than this "
            "(checked at most once an hour, after a parser run). Already-exported emails are not "
            "re-exported. 0 = never delete.")
        self.out_form.addRow("Delete local files older than:", self.retention_spin)

        self.chk_upload_ftp = QCheckBox("Upload files via FTP/FTPS (settings in section 6)")
        self.chk_upload_ftp.setChecked(getattr(_init, "use_ftp_output", False))
        self.out_form.addRow("", self.chk_upload_ftp)

        self.gran_combo = QComboBox()
        for val, lbl in GRANULARITY:
            self.gran_combo.addItem(lbl, val)
        _select_data(self.gran_combo, (_init.file_granularity or "day").lower())
        self.gran_combo.setToolTip("With 'each day/week/month', lines from all emails in that period go into one file.")
        self.out_form.addRow("One file for:", self.gran_combo)

        self.pattern_edit = QLineEdit(_init.filename_pattern or "(payload_datetime)")
        self.pattern_edit.setFont(QFont("Consolas"))
        btn_tok = QToolButton()
        btn_tok.setText("Insert token")
        btn_tok.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        tm = QMenu(btn_tok)
        for key, desc in NAME_TOKENS:
            tm.addAction(f"({key})    {desc}", lambda k=key: self._insert_token(k))
        tm.addSeparator()
        tm.addAction("Any header name, e.g. (M2) or (C_S) — see Configure headers").setEnabled(False)
        btn_tok.setMenu(tm)
        self.pattern_row = _row(self.pattern_edit, btn_tok)
        self.out_form.addRow("File name pattern:", self.pattern_row)
        self.lbl_name_example = QLabel("")
        self.lbl_name_example.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        btn_name_cfg = QPushButton("Change in Configure headers…")
        btn_name_cfg.setToolTip("File naming, one file per email/day/…, and the headers written are set per "
                                "parser in Configure headers, checked against the newest real email.")
        btn_name_cfg.clicked.connect(self._open_header_mapping)
        self.name_row = _row(self.lbl_name_example, btn_name_cfg)
        self.out_form.addRow("File name:", self.name_row)
        self.lbl_pattern_help = _hint(
            "The file name, one file per email/day/week/month and the headers written are set in "
            "Configure headers (section 3), where the preview shows the exact file for the newest email.")
        self.out_form.addRow("", self.lbl_pattern_help)
        # kept (hidden) so the values chosen in Configure headers are carried into the parser
        self.out_form.setRowVisible(self.gran_combo, False)
        self.out_form.setRowVisible(self.pattern_row, False)

        self.missing_combo = QComboBox()
        self.missing_combo.setEditable(True)
        self.missing_combo.addItems(["", "-9999", "N/A", "0"])
        self.missing_combo.setCurrentText(_init.missing_value or "")
        self.missing_combo.setToolTip("Written where a header has no value in a message. Empty = leave blank.")
        self.out_form.addRow("Missing value:", self.missing_combo)
        page.addWidget(g4)

        # ── 5. Timestamps ──────────────────────────────────────────────────
        self.grp_time = QGroupBox("5 · Timestamps (TXT/CSV files)")
        time_form = QFormLayout(self.grp_time)
        time_form.addRow(_hint(
            "Which time goes inside each line is set per sender in Configure headers (tab 3). "
            "The options below apply to all senders of this parser."))

        self.txt_mode_combo = QComboBox()
        self.txt_mode_combo.addItem("Time inside the message", "payload")
        self.txt_mode_combo.addItem("Received time, rounded down to 10 min", "received_prev10")
        _select_data(self.txt_mode_combo, getattr(_init, "txt_timestamp_mode", "payload") or "payload")
        self.txt_mode_combo.setToolTip("Used only when the sender's mapping has no timestamp rule.")
        time_form.addRow("Default line timestamp:", self.txt_mode_combo)

        self.chk_shift_payload = QCheckBox("Shift the timestamp inside lines by")
        self.chk_shift_payload.setChecked(bool(getattr(_init, "shift_payload_time", False)))
        self.shift_payload_edit = QLineEdit(getattr(_init, "payload_time_shift", "+00:00"))
        self.shift_payload_edit.setPlaceholderText("+HH:MM or minutes")
        time_form.addRow(_row(self.chk_shift_payload, self.shift_payload_edit, stretch_first=False))

        self.chk_shift_filename = QCheckBox("Shift time tokens in file names by")
        self.chk_shift_filename.setChecked(bool(getattr(_init, "shift_filename_time", False)))
        self.shift_filename_edit = QLineEdit(getattr(_init, "filename_time_shift", "+00:00"))
        self.shift_filename_edit.setPlaceholderText("+HH:MM or minutes")
        time_form.addRow(_row(self.chk_shift_filename, self.shift_filename_edit, stretch_first=False))

        self.chk_use_tz = QCheckBox("Convert shifted times from UTC to time zone")
        self.chk_use_tz.setChecked(getattr(_init, "use_timezone_shift", False))
        self.chk_use_tz.setToolTip("Applied together with the shifts above (only when a shift box is ticked). "
                                   "Daylight saving is handled.")
        self.tz_combo = QComboBox()
        self.tz_combo.setEditable(True)  # type-to-search 600+ zones

        def _populate_tz_combo(init_value: str):
            self.tz_combo.clear()
            for opt in _build_timezone_options():  # labels reflect current DST
                self.tz_combo.addItem(opt["label"], userData=opt["value"])
            iana = (init_value or "").strip() or "UTC"
            for i in range(self.tz_combo.count()):
                if self.tz_combo.itemData(i) == iana:
                    self.tz_combo.setCurrentIndex(i)
                    break

        _populate_tz_combo(getattr(_init, "timezone_name", "") or "UTC")
        btn_refresh_tz = QToolButton()
        btn_refresh_tz.setText("↻")
        btn_refresh_tz.setToolTip("Refresh time zone offsets (reflect DST now)")
        btn_refresh_tz.clicked.connect(lambda: _populate_tz_combo(self.tz_combo.currentData() or "UTC"))
        self.chk_use_tz.toggled.connect(self.tz_combo.setEnabled)
        self.chk_use_tz.toggled.connect(btn_refresh_tz.setEnabled)
        self.tz_combo.setEnabled(self.chk_use_tz.isChecked())
        btn_refresh_tz.setEnabled(self.chk_use_tz.isChecked())
        time_form.addRow(self.chk_use_tz)
        time_form.addRow("Time zone:", _row(self.tz_combo, btn_refresh_tz))
        page.addWidget(self.grp_time)

        # ── 6. FTP upload ──────────────────────────────────────────────────
        self.grp_ftp = QGroupBox("6 · FTP / FTPS upload")
        ftp_form = QFormLayout(self.grp_ftp)
        self.ftp_host_edit = QLineEdit(getattr(_init, "ftp_host", ""))
        self.ftp_port_edit = QLineEdit(str(getattr(_init, "ftp_port", 21)))
        self.ftp_user_edit = QLineEdit(getattr(_init, "ftp_username", ""))
        self.ftp_pass_edit = QLineEdit(getattr(_init, "ftp_password", ""))
        self.ftp_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.ftp_dir_edit = QLineEdit(getattr(_init, "ftp_remote_dir", ""))
        self.ftp_tls_chk = QCheckBox("Use FTPS (TLS)")
        self.ftp_tls_chk.setChecked(getattr(_init, "ftp_use_tls", False))
        self.ftp_pasv_chk = QCheckBox("Passive mode")
        self.ftp_pasv_chk.setChecked(getattr(_init, "ftp_passive", True))
        self.ftp_timeout_edit = QLineEdit(str(getattr(_init, "ftp_timeout", 20)))
        self.ftp_check_chk = QCheckBox("Check the connection at the start of each run")
        self.ftp_check_chk.setChecked(getattr(_init, "ftp_check_on_start", True))
        self.ftp_delete_chk = QCheckBox("Delete local files after upload")
        self.ftp_delete_chk.setChecked(getattr(_init, "ftp_delete_local_after_upload", False))
        self.ftp_vrf_chk = QCheckBox("Create a .vrf control file next to each TXT upload")
        self.ftp_vrf_chk.setChecked(getattr(_init, "ftp_make_vrf_files", False))
        self.ftp_test_btn = QPushButton("Test connection")
        self.ftp_test_btn.clicked.connect(self._test_ftp)
        ftp_form.addRow("Host:", self.ftp_host_edit)
        ftp_form.addRow("Port:", self.ftp_port_edit)
        ftp_form.addRow("Username:", self.ftp_user_edit)
        ftp_form.addRow("Password:", self.ftp_pass_edit)
        ftp_form.addRow("Remote folder:", self.ftp_dir_edit)
        ftp_form.addRow("Timeout (s):", self.ftp_timeout_edit)
        ftp_form.addRow(self.ftp_tls_chk)
        ftp_form.addRow(self.ftp_pasv_chk)
        ftp_form.addRow(self.ftp_vrf_chk)
        ftp_form.addRow(self.ftp_check_chk)
        ftp_form.addRow(self.ftp_delete_chk)
        ftp_form.addRow(_row(self.ftp_test_btn, stretch_first=False))
        page.addWidget(self.grp_ftp)

        # ── 7. Scan range & checkpoints ────────────────────────────────────
        g7 = QGroupBox("7 · Scan range && checkpoints")
        r_lay = QFormLayout(g7)
        r_lay.addRow(_hint(
            "Normally leave these as they are: each run reads emails newer than the last run (the checkpoint). "
            "Use From/To for a one-off re-parse of older emails."))
        self.lookback_spin = QSpinBox()
        self.lookback_spin.setRange(0, 720)
        self.lookback_spin.setSuffix(" h")
        self.lookback_spin.setValue(int(getattr(_init, "lookback_hours", 2) or 0))
        self.lookback_spin.setToolTip("Each run also re-checks this many hours before the checkpoint, to catch "
                                      "late-arriving emails. Already-exported emails are skipped.")
        r_lay.addRow("Re-check before checkpoint:", self.lookback_spin)

        self.chk_from = QCheckBox("From (oldest email):")
        self.dt_from = QDateTimeEdit()
        self.dt_from.setDisplayFormat(DT_FORMAT)
        self.dt_from.setCalendarPopup(True)
        self.chk_to = QCheckBox("To (newest email):")
        self.dt_to = QDateTimeEdit()
        self.dt_to.setDisplayFormat(DT_FORMAT)
        self.dt_to.setCalendarPopup(True)
        now = QDateTime.currentDateTime()
        self.dt_from.setDateTime(now.addDays(-1))
        self.dt_to.setDateTime(now)
        if (_init.manual_from or "").strip():
            self.chk_from.setChecked(True)
            self.dt_from.setDateTime(QDateTime.fromString(_init.manual_from, DT_FORMAT))
        if (_init.manual_to or "").strip():
            self.chk_to.setChecked(True)
            self.dt_to.setDateTime(QDateTime.fromString(_init.manual_to, DT_FORMAT))
        self.dt_from.setEnabled(self.chk_from.isChecked())
        self.dt_to.setEnabled(self.chk_to.isChecked())
        self.chk_from.toggled.connect(self.dt_from.setEnabled)
        self.chk_to.toggled.connect(self.dt_to.setEnabled)
        r_lay.addRow(self.chk_from, self.dt_from)
        r_lay.addRow(self.chk_to, self.dt_to)

        self.chk_respect = QCheckBox("Respect the checkpoint (recommended)")
        self.chk_respect.setToolTip("Untick together with From to re-parse older mail.")
        self.chk_respect.setChecked(getattr(_init, "respect_checkpoint", True))
        self.chk_update = QCheckBox("Move the checkpoint forward after each run")
        self.chk_update.setToolTip("Untick for a one-off historical run that should not move the checkpoint.")
        self.chk_update.setChecked(getattr(_init, "update_checkpoint", True))
        self.chk_reset = QCheckBox("Reload all emails on the next run (from 'From', or the whole folder)")
        self.chk_reset.setToolTip("One run only: forgets the checkpoints and which emails were already read, "
                                  "then unticks itself. Rows already in the database are not duplicated.")
        self.chk_reset.setChecked(getattr(_init, "reset_state_before_run", False))
        r_lay.addRow(self.chk_respect)
        r_lay.addRow(self.chk_update)
        r_lay.addRow(self.chk_reset)
        page.addWidget(g7)
        page.addStretch(1)

        # ── Buttons ────────────────────────────────────────────────────────
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_ok = QPushButton("OK")
        self.btn_ok.setDefault(True)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_ok.clicked.connect(self.accept)
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_ok)
        btn_row.addWidget(self.btn_cancel)
        root.addLayout(btn_row)

        # Signals and initial state
        self.source_combo.currentIndexChanged.connect(lambda _=None: self._on_source_changed())
        self.format_combo.currentIndexChanged.connect(lambda _=None: self._refresh_visibility())
        self.format_combo.currentIndexChanged.connect(lambda _=None: self._refresh_name_example())
        self.chk_write_local.toggled.connect(lambda _=None: self._refresh_visibility())
        self.chk_upload_ftp.toggled.connect(lambda _=None: self._refresh_visibility())
        for w in (self.pattern_edit, self.shift_filename_edit):
            w.textChanged.connect(lambda _=None: self._refresh_name_example())
        self.gran_combo.currentIndexChanged.connect(lambda _=None: self._refresh_name_example())
        self.chk_shift_filename.toggled.connect(lambda _=None: self._refresh_name_example())
        self._on_source_changed()
        self._refresh_lookup_info()
        self._refresh_name_example()

    # ──────────────────────────────────────
    # Per-source pages
    # ──────────────────────────────────────
    def _build_page_outlook(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        frm = QFormLayout()
        self.mailbox_edit = QLineEdit(self._initial.mailbox or DEFAULT_MAILBOX)
        self.mailbox_edit.setToolTip("The mailbox name exactly as shown in Outlook's folder pane.")
        self.btn_load = QPushButton("Load folders")
        self.btn_load.clicked.connect(self._load_folders)
        frm.addRow("Mailbox:", _row(self.mailbox_edit, self.btn_load))
        v.addLayout(frm)
        v.addWidget(_hint("Pick the folders this parser reads. Each folder becomes its own database table "
                          "(or the (folder) file-name token)."))

        folders_row = QHBoxLayout()
        left_col = QVBoxLayout()
        left_col.addWidget(QLabel("Folders in the mailbox:"))
        self.available_list = QListWidget()
        self.available_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.available_list.itemDoubleClicked.connect(lambda _it: self._add_selected())
        left_col.addWidget(self.available_list, 1)

        btns = QVBoxLayout()
        self.btn_add = QPushButton("Add →")
        self.btn_remove = QPushButton("← Remove")
        self.btn_add.clicked.connect(self._add_selected)
        self.btn_remove.clicked.connect(self._remove_selected)
        btns.addStretch(1)
        btns.addWidget(self.btn_add)
        btns.addWidget(self.btn_remove)
        btns.addStretch(2)

        right_col = QVBoxLayout()
        right_col.addWidget(QLabel("Folders this parser reads:"))
        self.selected_list = QListWidget()
        self.selected_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        right_col.addWidget(self.selected_list, 1)
        for p in (self._initial.folder_paths or []):
            if p and p[0] in ("WEBHOOK", "BDC_BACKUP", "CSV_SOURCE"):
                continue
            it = QListWidgetItem(" > ".join(p))
            it.setData(Qt.ItemDataRole.UserRole, list(p))
            self.selected_list.addItem(it)

        folders_row.addLayout(left_col, 5)
        folders_row.addLayout(btns, 1)
        folders_row.addLayout(right_col, 5)
        v.addLayout(folders_row, 1)
        self.available_list.setMinimumHeight(160)
        self.selected_list.setMinimumHeight(160)
        return w

    def _build_page_webhook(self) -> QWidget:
        w = QWidget()
        web_grid = QFormLayout(w)
        web_grid.setContentsMargins(0, 0, 0, 0)
        self.webhook_url_edit = QLineEdit(getattr(self._initial, "webhook_url", ""))
        self.webhook_auth_edit = QLineEdit(getattr(self._initial, "webhook_auth_header", ""))
        self.webhook_auth_edit.setPlaceholderText("e.g. Bearer abc123 (optional)")
        self.webhook_since_param_edit = QLineEdit(getattr(self._initial, "webhook_since_param", "since"))
        self.webhook_limit_param_edit = QLineEdit(getattr(self._initial, "webhook_limit_param", "limit"))
        self.webhook_limit_edit = QLineEdit(str(getattr(self._initial, "webhook_limit", 200)))
        web_grid.addRow("Feed URL:", self.webhook_url_edit)
        web_grid.addRow("Authorization header:", self.webhook_auth_edit)
        web_grid.addRow("'Since' query parameter:", self.webhook_since_param_edit)
        web_grid.addRow("'Limit' query parameter:", self.webhook_limit_param_edit)
        web_grid.addRow("Messages per request:", self.webhook_limit_edit)
        web_grid.addRow(_hint("Each message's IMEI is used as the sender in the header mapping."))
        return w

    def _build_page_bdc(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        frm = QFormLayout()
        self.bdc_folder_edit = QLineEdit(getattr(self._initial, "bdc_backup_folder", ""))
        btn_bdc = QPushButton("Browse…")
        btn_bdc.clicked.connect(self._pick_bdc_folder)
        frm.addRow("BDC backup folder:", _row(self.bdc_folder_edit, btn_bdc))
        v.addLayout(frm)
        v.addWidget(_hint(
            "BDC backup files are .txt files of comma-separated JSON records (status 'failed' or 'pending'). "
            "Each record's 'message' is parsed as a #D line. The TAG field of the #D line is used as the "
            "sender in the header mapping."))
        return w

    def _build_page_csv(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        frm = QFormLayout()
        self.csv_folder_edit = QLineEdit(getattr(self._initial, "csv_source_folder", ""))
        btn_csv_folder = QPushButton("Browse…")
        btn_csv_folder.clicked.connect(self._pick_csv_folder)
        frm.addRow("CSV source folder:", _row(self.csv_folder_edit, btn_csv_folder))
        self.csv_config_edit = QLineEdit(getattr(self._initial, "csv_source_config", ""))
        self.csv_config_edit.setPlaceholderText("Optional: per-file-pattern overrides (e.g. 'Alpha_*.csv')")
        btn_csv_cfg = QPushButton("Browse…")
        btn_csv_cfg.clicked.connect(self._pick_csv_config)
        frm.addRow("Per-pattern config JSON:", _row(self.csv_config_edit, btn_csv_cfg))
        v.addLayout(frm)

        row = QHBoxLayout()
        grp_hdr = QGroupBox("#D line header written for each CSV row")
        hdr_form = QFormLayout(grp_hdr)
        self.csv_xyz_edit = QLineEdit(getattr(self._initial, "csv_xyz", ""))
        self.csv_tag_edit = QLineEdit(getattr(self._initial, "csv_tag", ""))
        self.csv_k1_edit = QLineEdit(getattr(self._initial, "csv_k1", "K1"))
        self.csv_m2_edit = QLineEdit(getattr(self._initial, "csv_m2", "MW"))
        self.csv_batlbl_edit = QLineEdit(getattr(self._initial, "csv_battery_label", "Battery"))
        self.csv_batval_edit = QLineEdit(getattr(self._initial, "csv_battery_value", "12.0"))
        hdr_form.addRow("XYZ (site):", self.csv_xyz_edit)
        hdr_form.addRow("TAG (device ID):", self.csv_tag_edit)
        hdr_form.addRow("K1:", self.csv_k1_edit)
        hdr_form.addRow("M2:", self.csv_m2_edit)
        hdr_form.addRow("Battery label:", self.csv_batlbl_edit)
        hdr_form.addRow("Battery value:", self.csv_batval_edit)
        row.addWidget(grp_hdr, 1)

        right = QVBoxLayout()
        grp_ts = QGroupBox("Timestamp column")
        ts_form = QFormLayout(grp_ts)
        self.csv_ts_col_edit = QLineEdit(getattr(self._initial, "csv_timestamp_col", "timestamp"))
        self.csv_ts_fmt_combo = QComboBox()
        self.csv_ts_fmt_combo.addItems(["auto", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
                                        "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M",
                                        "%Y-%m-%d %H:%M", "%Y%m%d%H%M%S"])
        self.csv_ts_fmt_combo.setEditable(True)
        self.csv_ts_fmt_combo.setCurrentText(getattr(self._initial, "csv_timestamp_format", "auto"))
        ts_form.addRow("Column name:", self.csv_ts_col_edit)
        ts_form.addRow("Format (auto = try all):", self.csv_ts_fmt_combo)
        right.addWidget(grp_ts)

        grp_cols = QGroupBox("Columns")
        cols_form = QFormLayout(grp_cols)
        self.csv_skip_cols_edit = QLineEdit(getattr(self._initial, "csv_skip_cols", ""))
        self.csv_skip_cols_edit.setPlaceholderText("Comma-separated column names to leave out")
        self.csv_skip_nan_chk = QCheckBox("Skip empty / NaN values")
        self.csv_skip_nan_chk.setChecked(getattr(self._initial, "csv_skip_nan", True))
        self.csv_seq_edit = QLineEdit(str(getattr(self._initial, "csv_seq_start", 1)))
        cols_form.addRow("Skip columns:", self.csv_skip_cols_edit)
        cols_form.addRow(self.csv_skip_nan_chk)
        cols_form.addRow("Sequence start:", self.csv_seq_edit)
        right.addWidget(grp_cols)
        row.addLayout(right, 1)
        v.addLayout(row)
        v.addWidget(_hint("Each CSV row becomes one #D line; every column except the timestamp column is "
                          "added as label,value after the battery field."))
        return w

    # ──────────────────────────────────────
    # UI helpers
    # ──────────────────────────────────────
    def _source(self) -> str:
        return _combo_data(self.source_combo, "Outlook")

    def _on_source_changed(self):
        idx = {"Outlook": 0, "Webhook": 1, "BDC Backup": 2, "CSV Source": 3}.get(self._source(), 0)
        self.stack.setCurrentIndex(idx)
        self.g_source.setTitle("2 · Source — " + self.source_combo.currentText())
        self._refresh_visibility()

    def _refresh_visibility(self):
        fmt = _combo_data(self.format_combo, "db")
        is_db = fmt == "db"
        files = not is_db
        local = files and self.chk_write_local.isChecked()
        ftp = files and self.chk_upload_ftp.isChecked()
        f = self.out_form
        f.setRowVisible(self.db_row, is_db)
        f.setRowVisible(self.chk_write_local, files)
        f.setRowVisible(self.dir_row, local)
        f.setRowVisible(self.retention_spin, local)
        f.setRowVisible(self.chk_upload_ftp, files)
        f.setRowVisible(self.gran_combo, False)       # set in Configure headers
        f.setRowVisible(self.pattern_row, False)
        f.setRowVisible(self.name_row, files)
        f.setRowVisible(self.lbl_pattern_help, files)
        self.grp_ftp.setVisible(ftp)
        self.ftp_vrf_chk.setVisible(ftp and fmt == "txt")
        self.grp_time.setVisible(files)

    def _refresh_lookup_info(self):
        p = (self.lookup_edit.text() or "").strip()
        if not p:
            self.lbl_lookup_info.setText("No lookup chosen. Configure headers can create one.")
            return
        if os.path.isdir(p):
            n = len(lookup_store.list_senders(p))
            self.lbl_lookup_info.setText(f"Folder of per-sender files · {n} sender(s) mapped.")
            return
        if not os.path.isfile(p):
            self.lbl_lookup_info.setText(f"<span style='color:{ui_theme.colors()['amber']}'>File not found — the parser would run "
                                         "without a mapping.</span>")
            return
        try:
            n = len((lookup_store.read_lookup_file(p).get("senders") or {}))
            self.lbl_lookup_info.setText(f"{n} sender(s) mapped in this file.")
        except Exception as e:
            self.lbl_lookup_info.setText(f"<span style='color:{ui_theme.colors()['amber']}'>{e}</span>")

    def _insert_token(self, key: str):
        self.pattern_edit.insert(f"({key})")
        self.pattern_edit.setFocus()

    def _refresh_name_example(self):
        """Name for an email received now, per folder when folders have their own name."""
        hint = ui_theme.colors()['hint']
        default_pat = self.pattern_edit.text().strip() or "(payload_datetime)"
        default_gran = _combo_data(self.gran_combo, "day")
        lines = []
        keys = []
        for p in ([self.selected_list.item(j).data(Qt.ItemDataRole.UserRole) or []
                   for j in range(self.selected_list.count())] if hasattr(self, "selected_list") else []):
            keys.append(" > ".join(p[1:] if p and p[0].strip().lower() == (self.mailbox_edit.text() or
                                                                          DEFAULT_MAILBOX).strip().lower() else p))
        keys += [k for k in self._folder_outputs if k not in keys]
        for k in keys:
            o = self._folder_outputs.get(k) or {}
            pat = o.get("filename_pattern") or default_pat
            gran = o.get("file_granularity") or default_gran
            per = dict(GRANULARITY).get(gran, "")
            lines.append(f"<span style='color:{hint}'>{k.split(' > ')[-1]}:</span> "
                         f"<b style='font-family:Consolas'>{self._example_name(pat, gran)}</b> "
                         f"<span style='color:{hint}'>· one file for {per}</span>")
        if not lines:
            per = dict(GRANULARITY).get(default_gran, "")
            lines.append(f"<b style='font-family:Consolas'>{self._example_name(default_pat, default_gran)}</b> "
                         f"<span style='color:{hint}'>· one file for {per}</span>")
        self.lbl_name_example.setText("<br>".join(lines) +
                                      f"<br><span style='color:{hint}'>e.g. for an email received now</span>")

    def _example_name(self, pat: str, gran: str) -> str:
        fmt = _combo_data(self.format_combo, "db")
        now = datetime.utcnow().replace(microsecond=0)
        extra = {}
        builtin = {t for t, _ in NAME_TOKENS} | {"payload_date_time", "datetime", "transmit_ts12", "transmit_iso"}
        for m in re.finditer(r"\(\s*([^) +]+)", pat):
            k = m.group(1)
            if k.lower() not in builtin:
                extra[k] = k
        extra.setdefault("transmit_time", now.strftime("%y%m%d%H%M%S"))
        extra.setdefault("transmit_ts12", extra["transmit_time"])
        extra.setdefault("prefix", "prefix")
        try:
            name = compose_filename_tokens(
                pat, granularity=gran, received_time=now.strftime("%Y-%m-%d %H:%M:%S"),
                sender_slug="sender", folder_slug="folder", payload_date_time_ts12="", ext=f".{fmt}",
                extra_tokens=extra, apply_shift=self.chk_shift_filename.isChecked(),
                shift_hhmm=self.shift_filename_edit.text(), shift_minutes=0,
            )
        except Exception as e:
            name = f"(invalid pattern: {e})"
        return name

    def _open_header_mapping(self):
        from utils.Email_parser.header_mapping_dialog import HeaderMappingDialog
        cfg = self.get_config(validate=False)
        if self._source() == "Outlook" and not cfg.folder_paths:
            QMessageBox.information(self, "Configure headers",
                                    "Add the Outlook folders this parser reads first (section 2), so the newest "
                                    "emails can be shown. You can also paste a sample in the next window.")
        dlg = HeaderMappingDialog(self, cfg, shared_lookups=self._shared_lookups)

        def take():
            # Carry the choices made in the mapping window back into this form
            self.lookup_edit.setText(dlg.lookup_path)
            _select_data(self.format_combo, dlg.output_format)
            self._folder_outputs = dlg.folder_outputs
            dc = dlg._cfg
            _select_data(self.gran_combo, (dc.file_granularity or "day").lower())
            if dc.filename_pattern:
                self.pattern_edit.setText(dc.filename_pattern)
            self._refresh_lookup_info()
            self._refresh_name_example()

        def saved():
            take()
            if self._on_apply is not None:      # existing parser: store it (and the project) now
                self._on_apply(self.get_config(validate=False))

        dlg.on_saved = saved
        dlg.exec()
        if not dlg._outputs_dirty():   # not when the changes were discarded on close
            take()

    # ──────────────────────────────────────
    # Outlook folder picker handlers
    # ──────────────────────────────────────
    def _load_folders(self):
        self.available_list.clear()
        mailbox = (self.mailbox_edit.text() or DEFAULT_MAILBOX).strip() or DEFAULT_MAILBOX
        try:
            paths = list_outlook_folder_paths(mailbox)
            for p in paths:
                it = QListWidgetItem(" > ".join(p))
                it.setData(Qt.ItemDataRole.UserRole, p)
                self.available_list.addItem(it)
        except Exception as e:
            QMessageBox.critical(self, "Outlook", f"Failed to list folders:\n{e}")

    def _add_selected(self):
        for it in self.available_list.selectedItems():
            p = list(it.data(Qt.ItemDataRole.UserRole) or [])
            if not p:
                continue
            exists = any(self.selected_list.item(j).data(Qt.ItemDataRole.UserRole) == p
                         for j in range(self.selected_list.count()))
            if not exists:
                s = QListWidgetItem(" > ".join(p))
                s.setData(Qt.ItemDataRole.UserRole, p)
                self.selected_list.addItem(s)

    def _remove_selected(self):
        for it in self.selected_list.selectedItems():
            self.selected_list.takeItem(self.selected_list.row(it))

    # ──────────────────────────────────────
    # Common pickers
    # ──────────────────────────────────────
    def _pick_db_path(self):
        base = self._default_db_dir or os.getcwd()
        path, _ = QFileDialog.getSaveFileName(self, "Choose output .db", base, "SQLite DB (*.db)")
        if path:
            if not path.lower().endswith(".db"):
                path += ".db"
            self.db_path_edit.setText(path)

    def _pick_output_dir(self):
        base = self.output_dir_edit.text() or self._default_db_dir or os.getcwd()
        path = QFileDialog.getExistingDirectory(self, "Choose output folder", base)
        if path:
            self.output_dir_edit.setText(path)

    def _pick_lookup_file(self):
        cur = self.lookup_edit.text().strip()
        base = os.path.dirname(cur) if cur else (self._default_db_dir or os.getcwd())
        path, _ = QFileDialog.getOpenFileName(self, "Choose lookup JSON", base, "JSON (*.json)")
        if path:
            self.lookup_edit.setText(path)

    def _pick_lookup_folder(self):
        cur = self.lookup_edit.text().strip()
        base = cur if os.path.isdir(cur) else (self._default_db_dir or os.getcwd())
        path = QFileDialog.getExistingDirectory(self, "Choose folder of per-sender lookup files", base)
        if path:
            self.lookup_edit.setText(path)

    def _pick_bdc_folder(self):
        base = self._default_db_dir or os.getcwd()
        path = QFileDialog.getExistingDirectory(self, "Choose BDC backup folder", base)
        if path:
            self.bdc_folder_edit.setText(path)

    def _pick_csv_folder(self):
        base = self._default_db_dir or os.getcwd()
        path = QFileDialog.getExistingDirectory(self, "Choose CSV source folder", base)
        if path:
            self.csv_folder_edit.setText(path)

    def _pick_csv_config(self):
        base = self._default_db_dir or os.getcwd()
        path, _ = QFileDialog.getOpenFileName(self, "Choose per-pattern config JSON", base, "JSON (*.json)")
        if path:
            self.csv_config_edit.setText(path)

    # ──────────────────────────────────────
    # FTP test
    # ──────────────────────────────────────
    def _test_ftp(self):
        try:
            port = int(self.ftp_port_edit.text().strip() or "21")
        except Exception:
            port = 21
        try:
            timeout = int(self.ftp_timeout_edit.text().strip() or "20")
        except Exception:
            timeout = 20
        tmp = EmailParserConfig(
            ftp_host=self.ftp_host_edit.text().strip(),
            ftp_port=port,
            ftp_username=self.ftp_user_edit.text().strip(),
            ftp_password=self.ftp_pass_edit.text(),
            ftp_remote_dir=self.ftp_dir_edit.text().strip(),
            ftp_use_tls=self.ftp_tls_chk.isChecked(),
            ftp_passive=self.ftp_pasv_chk.isChecked(),
            ftp_timeout=timeout,
            quiet=False,
        )
        try:
            with FTPSession(tmp) as sess:
                ok, msg = sess.test_connection()
            if ok:
                QMessageBox.information(self, "FTP", "Connection OK.")
            else:
                QMessageBox.critical(self, "FTP", f"Connection failed:\n{msg}")
        except Exception as e:
            QMessageBox.critical(self, "FTP", f"Connection error:\n{e}")

    # ──────────────────────────────────────
    # Validation + export config
    # ──────────────────────────────────────
    def _problems(self) -> list:
        """Blocking problems (list of strings) for the current form."""
        p = []
        src = self._source()
        fmt = _combo_data(self.format_combo, "db")
        if not self.name_edit.text().strip():
            p.append("Give the parser a name (section 1).")
        if src == "Outlook" and self.selected_list.count() == 0:
            p.append("Add at least one Outlook folder (section 2).")
        if src == "Webhook" and not self.webhook_url_edit.text().strip():
            p.append("Enter the webhook feed URL (section 2).")
        if src == "BDC Backup" and not self.bdc_folder_edit.text().strip():
            p.append("Choose the BDC backup folder (section 2).")
        if src == "CSV Source" and not self.csv_folder_edit.text().strip():
            p.append("Choose the CSV source folder (section 2).")
        if fmt == "db" and not self.db_path_edit.text().strip():
            p.append("Choose the database file (section 4).")
        if fmt != "db":
            if not (self.chk_write_local.isChecked() or self.chk_upload_ftp.isChecked()):
                p.append("Choose where files go: a local folder and/or FTP (section 4).")
            if self.chk_upload_ftp.isChecked() and not self.ftp_host_edit.text().strip():
                p.append("Enter the FTP host (section 6).")
            if not self.pattern_edit.text().strip():
                p.append("Set the file name in Configure headers (section 3).")
        lk = self.lookup_edit.text().strip()
        if lk and not os.path.exists(lk):
            p.append(f"The lookup file does not exist: {lk} (section 3).")
        return p

    def accept(self):
        problems = self._problems()
        if problems:
            QMessageBox.warning(self, "Check the settings", "Please fix:\n\n• " + "\n• ".join(problems))
            return
        fmt = _combo_data(self.format_combo, "db")
        if fmt != "db" and self.chk_write_local.isChecked() and not self.output_dir_edit.text().strip():
            r = QMessageBox.question(self, "Output folder",
                                     "No output folder is chosen. Files will go to the project's default "
                                     "exports folder (if this parser is added from the main window). Continue?")
            if r != QMessageBox.StandardButton.Yes:
                return
        super().accept()

    def get_config(self, validate: bool = True) -> EmailParserConfig:
        # Start from the original so settings without a field here (IMAP, state folder, …) are kept
        cfg = copy.deepcopy(self._initial) if self._initial is not None else EmailParserConfig()
        cfg.mailbox = (self.mailbox_edit.text() or DEFAULT_MAILBOX).strip() or DEFAULT_MAILBOX
        cfg.parser_name = (self.name_edit.text() or "").strip() or "parser"

        fmt = _combo_data(self.format_combo, "db")
        cfg.output_format = fmt
        cfg.db_path = (self.db_path_edit.text() or "").strip()
        cfg.output_dir = (self.output_dir_edit.text() or "").strip()
        cfg.file_granularity = _combo_data(self.gran_combo, "day")
        cfg.lookup_path = (self.lookup_edit.text() or "").strip()

        cfg.filename_pattern = (self.pattern_edit.text() or "(payload_datetime)").strip()
        cfg.filename_code = ""  # legacy, unused
        cfg.folder_outputs = copy.deepcopy(self._folder_outputs)
        cfg.missing_value = self.missing_combo.currentText()
        cfg.auto_run = self.auto_run_check.isChecked()
        cfg.auto_run_interval_min = int(self.auto_run_spin.value())
        cfg.refresh_tabs = self.refresh_tabs_check.isChecked()

        cfg.txt_timestamp_mode = _combo_data(self.txt_mode_combo, "payload")

        cfg.shift_payload_time = self.chk_shift_payload.isChecked()
        cfg.payload_time_shift = (self.shift_payload_edit.text() or "").strip() or "+00:00"
        cfg.payload_time_shift_minutes = _hhmm_to_minutes(cfg.payload_time_shift)
        cfg.shift_filename_time = self.chk_shift_filename.isChecked()
        cfg.filename_time_shift = (self.shift_filename_edit.text() or "").strip() or "+00:00"
        cfg.filename_time_shift_minutes = _hhmm_to_minutes(cfg.filename_time_shift)
        cfg.use_timezone_shift = self.chk_use_tz.isChecked()
        cfg.timezone_name = (self.tz_combo.currentData() or self.tz_combo.currentText() or "").strip()

        src = self._source()
        cfg.webhook_enabled = (src == "Webhook")
        cfg.bdc_backup_enabled = (src == "BDC Backup")
        cfg.csv_source_enabled = (src == "CSV Source")

        cfg.folder_paths = []
        if src == "Outlook":
            for i in range(self.selected_list.count()):
                p = list(self.selected_list.item(i).data(Qt.ItemDataRole.UserRole) or [])
                if p and p[0].strip().lower() == cfg.mailbox.strip().lower():
                    p = p[1:]
                cfg.folder_paths.append(p)
        elif src == "Webhook":
            cfg.folder_paths = [["WEBHOOK"]]
        elif src == "BDC Backup":
            cfg.folder_paths = [["BDC_BACKUP"]]
        elif src == "CSV Source":
            cfg.folder_paths = [["CSV_SOURCE"]]

        cfg.webhook_url = self.webhook_url_edit.text().strip()
        cfg.webhook_auth_header = self.webhook_auth_edit.text().strip()
        cfg.webhook_since_param = self.webhook_since_param_edit.text().strip() or "since"
        cfg.webhook_limit_param = self.webhook_limit_param_edit.text().strip() or "limit"
        try:
            cfg.webhook_limit = int(self.webhook_limit_edit.text().strip() or "200")
        except Exception:
            cfg.webhook_limit = 200

        cfg.bdc_backup_folder = self.bdc_folder_edit.text().strip()

        cfg.csv_source_folder = self.csv_folder_edit.text().strip()
        cfg.csv_source_config = self.csv_config_edit.text().strip()
        cfg.csv_xyz = self.csv_xyz_edit.text().strip()
        cfg.csv_tag = self.csv_tag_edit.text().strip()
        cfg.csv_k1 = self.csv_k1_edit.text().strip() or "K1"
        cfg.csv_m2 = self.csv_m2_edit.text().strip() or "MW"
        cfg.csv_battery_label = self.csv_batlbl_edit.text().strip() or "Battery"
        cfg.csv_battery_value = self.csv_batval_edit.text().strip() or "12.0"
        cfg.csv_timestamp_col = self.csv_ts_col_edit.text().strip() or "timestamp"
        cfg.csv_timestamp_format = self.csv_ts_fmt_combo.currentText().strip() or "auto"
        cfg.csv_skip_cols = self.csv_skip_cols_edit.text().strip()
        cfg.csv_skip_nan = self.csv_skip_nan_chk.isChecked()
        try:
            cfg.csv_seq_start = int(self.csv_seq_edit.text().strip() or "1")
        except Exception:
            cfg.csv_seq_start = 1

        cfg.lookback_hours = int(self.lookback_spin.value())
        cfg.manual_from = self.dt_from.text().strip() if self.chk_from.isChecked() else ""
        cfg.manual_to = self.dt_to.text().strip() if self.chk_to.isChecked() else ""
        cfg.respect_checkpoint = self.chk_respect.isChecked()
        cfg.update_checkpoint = self.chk_update.isChecked()
        cfg.reset_state_before_run = self.chk_reset.isChecked()

        cfg.use_local_output = self.chk_write_local.isChecked()
        cfg.use_ftp_output = self.chk_upload_ftp.isChecked()
        cfg.local_retention_days = int(self.retention_spin.value())

        try:
            cfg.ftp_port = int(self.ftp_port_edit.text().strip() or "21")
        except Exception:
            cfg.ftp_port = 21
        try:
            cfg.ftp_timeout = int(self.ftp_timeout_edit.text().strip() or "20")
        except Exception:
            cfg.ftp_timeout = 20
        cfg.ftp_host = self.ftp_host_edit.text().strip()
        cfg.ftp_username = self.ftp_user_edit.text().strip()
        cfg.ftp_password = self.ftp_pass_edit.text()
        cfg.ftp_remote_dir = self.ftp_dir_edit.text().strip()
        cfg.ftp_use_tls = self.ftp_tls_chk.isChecked()
        cfg.ftp_passive = self.ftp_pasv_chk.isChecked()
        cfg.ftp_check_on_start = self.ftp_check_chk.isChecked()
        cfg.ftp_delete_local_after_upload = self.ftp_delete_chk.isChecked()
        cfg.ftp_make_vrf_files = self.ftp_vrf_chk.isChecked()

        if validate and fmt != "db" and not (cfg.use_local_output or cfg.use_ftp_output):
            cfg.use_local_output = True
        return cfg

"""
utils/sharing_dialogs.py
========================
Dialogs for moving set-ups between computers (logic in utils/project_bundle.py):
export/import email parsers (with their lookup files) and export/import a whole
project bundle (project file + database + lookups + alerts + parser state).
"""
from __future__ import annotations

import os
from typing import Any, Dict, List

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QLabel, QListWidget, QListWidgetItem, QCheckBox, QDialogButtonBox,
    QHBoxLayout, QLineEdit, QPushButton, QFileDialog,
)

from utils.Email_parser import ui_theme


def _folders_text(core: Dict[str, Any]) -> str:
    fps = core.get("folder_paths") or []
    shown = [" › ".join(p) for p in fps[:3]]
    more = f" (+{len(fps) - 3} more)" if len(fps) > 3 else ""
    return "; ".join(shown) + more if shown else "(no folders)"


class _ParserPickDialog(QDialog):
    def __init__(self, title: str, intro: str, parsers: List[Dict[str, Any]], parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(640, 460)
        self.lay = QVBoxLayout(self)
        lbl = QLabel(intro)
        lbl.setWordWrap(True)
        self.lay.addWidget(lbl)
        self.lst = QListWidget()
        for p in parsers:
            core = p.get("core") or {}
            lookup = os.path.basename(str(core.get("lookup_path") or "").rstrip("/\\")) or "no lookup"
            it = QListWidgetItem(f"{p.get('name')}   —   {_folders_text(core)}   [{lookup}]")
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            it.setToolTip("\n".join(" › ".join(fp) for fp in core.get("folder_paths") or []))
            self.lst.addItem(it)
        self.lay.addWidget(self.lst, 1)

    def add_buttons(self, ok_text: str):
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText(ok_text)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        self.lay.addWidget(bb)

    def checked_indices(self) -> List[int]:
        return [i for i in range(self.lst.count()) if self.lst.item(i).checkState() == Qt.CheckState.Checked]


class ExportParsersDialog(_ParserPickDialog):
    def __init__(self, parsers: List[Dict[str, Any]], parent=None):
        super().__init__(
            "Export email parsers",
            "Choose the parsers to export. Each parser's Outlook folders, settings and its lookup file "
            "(header mapping) are packed into one <b>.hpparsers</b> file that can be imported on another "
            "computer.", parsers, parent)
        self.chk_secrets = QCheckBox("Include passwords (IMAP / FTP / webhook auth)")
        self.chk_secrets.setToolTip("Off: the passwords are left out and must be typed in again after import.")
        self.lay.addWidget(self.chk_secrets)
        self.add_buttons("Export…")


class ImportParsersDialog(_ParserPickDialog):
    def __init__(self, manifest: Dict[str, Any], parsers: List[Dict[str, Any]], target_db: str,
                 lookups_dir: str, parent=None):
        made = manifest.get("created", "")
        comp = manifest.get("computer", "")
        super().__init__(
            "Import email parsers",
            f"Package made {made}{' on ' + comp if comp else ''}. Tick the parsers to add to this project.<br>"
            f"They will write to <b>{os.path.basename(target_db) or '(no database)'}</b>; "
            f"their lookup files go to <b>{lookups_dir}</b>.", parsers, parent)
        self.chk_auto = QCheckBox("Start them automatically (auto-run)")
        self.chk_auto.setToolTip("Off: the parsers are added but only run when you press Run. Check the Outlook "
                                 "mailbox and folders exist on this computer first.")
        self.lay.addWidget(self.chk_auto)
        notes = manifest.get("notes") or []
        if notes:
            n = QLabel("<br>".join(notes))
            n.setWordWrap(True)
            n.setStyleSheet(ui_theme.hint_css())
            self.lay.addWidget(n)
        self.add_buttons("Import")


class ExportBundleDialog(QDialog):
    def __init__(self, db_path: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Export project bundle")
        lay = QVBoxLayout(self)
        lbl = QLabel("Packs this project into one <b>.hpproject</b> file that someone else can open on their "
                     "computer (Project → Import project bundle…): project settings, charts, summary, groups, "
                     "alerts, email parsers and their lookup files.")
        lbl.setWordWrap(True)
        lay.addWidget(lbl)
        size = ""
        try:
            size = f" ({os.path.getsize(db_path) / 1e6:.0f} MB)"
        except Exception:
            pass
        self.chk_db = QCheckBox(f"Include the database{size}")
        self.chk_db.setChecked(True)
        self.chk_state = QCheckBox("Include the parsers' checkpoints (the new computer carries on from the last email "
                                   "read here instead of re-reading the mailbox)")
        self.chk_state.setChecked(True)
        self.chk_secrets = QCheckBox("Include passwords (IMAP / FTP / webhook auth)")
        for w in (self.chk_db, self.chk_state, self.chk_secrets):
            lay.addWidget(w)
        hint = QLabel("The database is copied consistently while the app keeps running; a parser run that "
                      "starts during the copy waits for it.")
        hint.setWordWrap(True)
        hint.setStyleSheet(ui_theme.hint_css())
        lay.addWidget(hint)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Export…")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


class ImportBundleDialog(QDialog):
    def __init__(self, manifest: Dict[str, Any], default_dir: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Import project bundle")
        self.resize(620, 300)
        lay = QVBoxLayout(self)
        made = manifest.get("created", "")
        comp = manifest.get("computer", "")
        has_db = "with its database" if manifest.get("includes_database") else "without data"
        lbl = QLabel(f"Project <b>{manifest.get('project_file', '')}</b>, made {made}"
                     f"{' on ' + comp if comp else ''}, {has_db}.<br>Choose an empty folder to unpack it into:")
        lbl.setWordWrap(True)
        lay.addWidget(lbl)
        row = QHBoxLayout()
        self.ed_dir = QLineEdit(default_dir)
        btn = QPushButton("Browse…")
        btn.clicked.connect(self._browse)
        row.addWidget(self.ed_dir, 1)
        row.addWidget(btn)
        lay.addLayout(row)
        self.chk_auto = QCheckBox("Start its email parsers automatically (auto-run)")
        self.chk_auto.setToolTip("Off: parsers only run when you press Run. Two computers parsing the same "
                                 "mailbox into their own copies is fine, but check the mailbox exists here first.")
        lay.addWidget(self.chk_auto)
        self.chk_open = QCheckBox("Open the project when done")
        self.chk_open.setChecked(True)
        lay.addWidget(self.chk_open)
        notes = manifest.get("notes") or []
        if notes:
            n = QLabel("<br>".join(notes[:8]))
            n.setWordWrap(True)
            n.setStyleSheet(ui_theme.hint_css())
            lay.addWidget(n)
        lay.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Import")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _browse(self):
        p = QFileDialog.getExistingDirectory(self, "Folder for the project", os.path.dirname(self.ed_dir.text()))
        if p:
            empty = os.path.isdir(p) and not os.listdir(p)
            self.ed_dir.setText(p if empty else os.path.join(p, os.path.basename(self.ed_dir.text())))

    def dest_dir(self) -> str:
        return os.path.abspath(self.ed_dir.text().strip())

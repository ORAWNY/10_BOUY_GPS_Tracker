from __future__ import annotations
from dataclasses import dataclass
from typing import List, Dict, Any, Optional
import os
import sys
import time
import subprocess
import re

from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QObject, QRunnable, QThreadPool, QSize, QEvent, QPointF, QRectF
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPalette, QPixmap, QTransform
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QCheckBox,
    QScrollArea, QFrame, QMessageBox, QToolButton, QMenu,
)
from utils.collapsible_section import ElidedLabel

from .email_parser_dialog import EmailParserDialog
from .email_parser_core import EmailParserConfig as CoreConfig, run_parser as core_run_parser, state_db_path
from .email_parser_outlook import (
    cleanup_outlook_logging, quit_outlook_gracefully, start_outlook_process,
)


# --------------------------- Manager-side model ---------------------------
@dataclass
class ManagedParser:
    name: str
    core: CoreConfig
    refresh_tabs: bool = False
    timer: Optional[QTimer] = None  # not persisted


class _RunTask(QRunnable):
    def __init__(self, manager: 'EmailParserManager', idx: int, force_refresh: bool):
        super().__init__()
        self.manager = manager
        self.idx = idx
        self.force = force_refresh

    def run(self):
        self.manager._run_one_index(self.idx, self.force)


class EmailParserManager(QObject):
    """
    Holds parser configs, persists them, and runs each one on its own interval
    (core.auto_run_interval_min, set in the parser's Configure dialog).

    Guardrails:
      - Auto-restart Outlook on Outlook/COM errors (optional).
      - If retry still fails, optionally ask the GUI to restart the app.
    """
    log = pyqtSignal(str)
    request_refresh_tabs = pyqtSignal(str, bool)  # (db_path, force)
    app_restart_requested = pyqtSignal(str)       # reason
    settings_changed = pyqtSignal()               # a run changed a parser setting (save the project)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._parsers: List[ManagedParser] = []
        self._pool = QThreadPool.globalInstance()
        # Ensure Outlook/Webhook aren’t hit in parallel
        self._pool.setMaxThreadCount(1)

        # Guardrail toggles
        self._auto_restart_outlook: bool = True
        self._restart_app_on_outlook_fail: bool = True

    # -------------------- Guardrail API (called by GUI) --------------------
    def set_auto_restart_outlook(self, enabled: bool):
        self._auto_restart_outlook = bool(enabled)
        self.log.emit(f"Auto-restart Outlook: {'ON' if self._auto_restart_outlook else 'OFF'}")

    def set_restart_app_on_outlook_fail(self, enabled: bool):
        self._restart_app_on_outlook_fail = bool(enabled)
        self.log.emit(f"Restart app on persistent Outlook error: {'ON' if self._restart_app_on_outlook_fail else 'OFF'}")

    @staticmethod
    def _looks_like_outlook_error(exc: Exception) -> bool:
        s = (str(exc) or "").lower()
        needles = (
            "pywintypes.com_error",
            "microsoft outlook",
            "mapi",
            "rpc_e_server_unavailable",
            "the rpc server is unavailable",
            "call was rejected by callee",
            "class not registered",
            "outlook is not running",
            "the attempted operation failed.  an object could not be found.",
            "folder not found",
            "-2147221233",
            "-2147352567",
            "shared resources",      # "Outlook has exhausted all shared resources"
            "-2147221234",           # MAPI_E_NOT_ENOUGH_RESOURCES
            "-2147024882",           # E_OUTOFMEMORY
        )
        return any(n in s for n in needles)

    @staticmethod
    def _restart_outlook(wait_s: float = 20.0):
        """Close Outlook (gracefully first, so it releases its resources and
        flushes its mail store), then start it again as a normal process."""
        try:
            if sys.platform.startswith("win"):
                if not quit_outlook_gracefully(wait_s=30.0):
                    try:
                        subprocess.run(["taskkill", "/F", "/IM", "OUTLOOK.EXE"], capture_output=True)
                    except Exception:
                        pass
                    time.sleep(3.0)
                start_outlook_process()
        finally:
            time.sleep(wait_s)

    # -------------------- Helpers for state & naming --------------------
    @staticmethod
    def _compute_state_dir(core_cfg: CoreConfig) -> str:
        """
        Base directory for per-parser state. Core will place DBs under a 'state/' subfolder.
        For DB mode → folder of the .db; for file modes → output_dir; else CWD.
        """
        data_base = (
            os.path.dirname(core_cfg.db_path)
            if (core_cfg.output_format or "db").lower() == "db" and core_cfg.db_path
            else core_cfg.output_dir or os.getcwd()
        )
        os.makedirs(data_base, exist_ok=True)
        return data_base  # core puts the file under data_base/state/

    @staticmethod
    def _slug(s: str) -> str:
        s = (s or "").strip().lower()
        s = re.sub(r"[^a-z0-9_.-]+", "_", s)
        return re.sub(r"_+", "_", s).strip("._") or "parser"

    # -------------------- Persistence --------------------
    def to_json(self) -> Dict[str, Any]:
        """
        Persist the ENTIRE CoreConfig (so we don't forget new fields like FTP ones).
        Falls back to a manual dict if to_dict() isn't available for any reason.
        """
        payload: Dict[str, Any] = {"parsers": []}

        for p in self._parsers:
            # Prefer the dataclass serializer if present
            core: Dict[str, Any]
            if hasattr(p.core, "to_dict"):
                try:
                    core = p.core.to_dict()  # includes ftp_host, ftp_port, ftp_username, ftp_password, ...
                except Exception:
                    core = {}  # fall through to manual mapping below
            else:
                core = {}

            if not core:
                # Manual mapping (kept for robustness)
                core = {
                    "mailbox": p.core.mailbox,
                    "db_path": p.core.db_path,
                    "folder_paths": list(p.core.folder_paths or []),
                    "auto_run": bool(p.core.auto_run),
                    "auto_run_interval_min": int(getattr(p.core, "auto_run_interval_min", 15) or 15),
                    "output_format": p.core.output_format,
                    "output_dir": p.core.output_dir,
                    "file_granularity": p.core.file_granularity,
                    "lookup_path": p.core.lookup_path,
                    "filename_pattern": p.core.filename_pattern,
                    "filename_code": p.core.filename_code,
                    "missing_value": p.core.missing_value,
                    "parser_name": p.core.parser_name,
                    "state_dir": p.core.state_dir,
                    "lookback_hours": getattr(p.core, "lookback_hours", 2),

                    # --- FTP / FTPS fields ---
                    "use_local_output": getattr(p.core, "use_local_output", True),
                    "use_ftp_output": getattr(p.core, "use_ftp_output", False),
                    "ftp_host": getattr(p.core, "ftp_host", ""),
                    "ftp_port": getattr(p.core, "ftp_port", 21),
                    "ftp_username": getattr(p.core, "ftp_username", ""),
                    "ftp_password": getattr(p.core, "ftp_password", ""),
                    "ftp_remote_dir": getattr(p.core, "ftp_remote_dir", ""),
                    "ftp_use_tls": getattr(p.core, "ftp_use_tls", False),
                    "ftp_passive": getattr(p.core, "ftp_passive", True),
                    "ftp_timeout": getattr(p.core, "ftp_timeout", 20),
                    "ftp_check_on_start": getattr(p.core, "ftp_check_on_start", True),
                    "ftp_delete_local_after_upload": getattr(p.core, "ftp_delete_local_after_upload", False),

                    # WEBHOOK fields
                    "webhook_enabled": getattr(p.core, "webhook_enabled", False),
                    "webhook_url": getattr(p.core, "webhook_url", ""),
                    "webhook_auth_header": getattr(p.core, "webhook_auth_header", ""),
                    "webhook_since_param": getattr(p.core, "webhook_since_param", "since"),
                    "webhook_limit_param": getattr(p.core, "webhook_limit_param", "limit"),
                    "webhook_limit": getattr(p.core, "webhook_limit", 200),

                    # Manual / checkpoint
                    "manual_from": getattr(p.core, "manual_from", ""),
                    "manual_to": getattr(p.core, "manual_to", ""),
                    "respect_checkpoint": getattr(p.core, "respect_checkpoint", True),
                    "update_checkpoint": getattr(p.core, "update_checkpoint", True),
                    "reset_state_before_run": getattr(p.core, "reset_state_before_run", False),

                    # TXT options
                    "txt_timestamp_mode": getattr(p.core, "txt_timestamp_mode", "payload"),
                    "quiet": getattr(p.core, "quiet", True),
                }

            payload["parsers"].append({
                "name": p.name,
                "refresh_tabs": p.refresh_tabs,
                "core": core,
            })

        return payload

    def from_json(self, payload: Dict[str, Any]):
        self._parsers.clear()
        if not payload:
            return

        # Projects saved before 2.0 had one interval for all parsers: give it to each parser once
        legacy_iv = payload.get("global_interval_min")

        for raw in payload.get("parsers", []):
            c = raw.get("core", raw) or {}
            core = CoreConfig.from_dict(c)
            if "auto_run_interval_min" not in c and legacy_iv:
                core.auto_run_interval_min = max(1, int(legacy_iv))
            name = raw.get("name") or self._derive_name(core)
            refresh_tabs = bool(raw.get("refresh_tabs", False))

            if not getattr(core, "parser_name", ""):
                core.parser_name = name
            core.state_dir = core.state_dir or self._compute_state_dir(core)

            core.refresh_tabs = refresh_tabs      # one source of truth (shown in Configure)
            self._parsers.append(ManagedParser(name=name, core=core, refresh_tabs=refresh_tabs))

        self._rebuild_all_timers()

    # -------------------- Public API --------------------
    def add_parser(self, core_cfg: CoreConfig, name: Optional[str] = None):
        if name is None:
            name = self._derive_name(core_cfg)
        if not getattr(core_cfg, "parser_name", ""):
            core_cfg.parser_name = name
        core_cfg.state_dir = self._compute_state_dir(core_cfg)

        mp = ManagedParser(name=name, core=core_cfg, refresh_tabs=bool(getattr(core_cfg, "refresh_tabs", False)))
        self._parsers.append(mp)
        where = core_cfg.db_path if core_cfg.output_format == "db" else core_cfg.output_dir
        self.log.emit(f"Added parser '{mp.name}' → {core_cfg.output_format.upper()}: {where}")
        self._ensure_timer(mp)

    def update_parser(self, index: int, new_core: CoreConfig):
        if 0 <= index < len(self._parsers):
            mp = self._parsers[index]
            if mp.timer:
                mp.timer.stop()
                mp.timer.deleteLater()
                mp.timer = None
            if not getattr(new_core, "parser_name", ""):
                new_core.parser_name = self._derive_name(new_core)
            new_core.state_dir = self._compute_state_dir(new_core)
            mp.core = new_core
            mp.name = new_core.parser_name
            mp.refresh_tabs = bool(getattr(new_core, "refresh_tabs", mp.refresh_tabs))
            self._ensure_timer(mp)
            self.log.emit(f"Updated parser '{mp.name}'")

    def rename_parser(self, index: int, new_name: str):
        """Rename a parser and move its state DB (checkpoint + processed ids) so it keeps its place."""
        if not (0 <= index < len(self._parsers)):
            return
        mp = self._parsers[index]
        old_name = mp.name
        new_name = (new_name or "").strip()
        if not new_name or new_name == old_name:
            return
        import copy
        new_cfg = copy.copy(mp.core)
        new_cfg.parser_name = new_name
        old_path, new_path = state_db_path(mp.core), state_db_path(new_cfg)
        try:
            if os.path.isfile(old_path) and os.path.normcase(old_path) != os.path.normcase(new_path):
                if os.path.exists(new_path):
                    raise FileExistsError(f"'{new_path}' already exists")
                os.makedirs(os.path.dirname(new_path), exist_ok=True)
                for suffix in ("", "-wal", "-shm"):
                    if os.path.isfile(old_path + suffix):
                        os.replace(old_path + suffix, new_path + suffix)
        except Exception as e:
            self.log.emit(f"Rename warning: could not move state DB '{old_path}' → '{new_path}': {e}")
        mp.core.parser_name = new_name
        mp.name = new_name
        self.log.emit(f"Renamed parser '{old_name}' → '{new_name}'")

    def remove_parser(self, index: int):
        if 0 <= index < len(self._parsers):
            mp = self._parsers.pop(index)
            if mp.timer:
                mp.timer.stop()
                mp.timer.deleteLater()
                mp.timer = None
            self.log.emit(f"Removed parser '{mp.name}'")

    def parsers(self) -> List[ManagedParser]:
        return self._parsers

    def is_busy(self) -> bool:
        """True while a parser run is in progress or queued (one runs at a time)."""
        try:
            return self._pool.activeThreadCount() > 0
        except Exception:
            return False

    def run_now(self, index: int, *, force_refresh: bool = True):
        if 0 <= index < len(self._parsers):
            self.log.emit(f"[{self._parsers[index].name}] Queued to run now…")
            self._pool.start(_RunTask(self, index, force_refresh))

    def run_all_now(self):
        for i in range(len(self._parsers)):
            self.run_now(i, force_refresh=True)

    # -------------------- Timers --------------------
    def _rebuild_all_timers(self):
        for p in self._parsers:
            self._ensure_timer(p)

    def _ensure_timer(self, p: ManagedParser):
        if p.timer:
            p.timer.stop()
            p.timer.deleteLater()
            p.timer = None

        if not p.core.auto_run:
            return

        minutes = max(1, int(getattr(p.core, "auto_run_interval_min", 15) or 15))
        p.timer = QTimer(self)
        p.timer.setInterval(minutes * 60 * 1000)
        p.timer.timeout.connect(lambda mp=p: self.run_now(self._parsers.index(mp), force_refresh=False))
        p.timer.start()
        self.log.emit(f"Auto-update ON for '{p.name}' every {minutes} min")

    # -------------------- Runner --------------------
    def _housekeeping(self):
        """Hourly: delete Outlook trace files older than 2 days from %TEMP%/Outlook Logging."""
        try:
            n, freed = cleanup_outlook_logging(max_age_days=2.0)
            if n:
                self.log.emit(f"Housekeeping: deleted {n} old Outlook log file(s) ({freed / 1e9:.2f} GB)")
        except Exception:
            pass

    def _run_one_index(self, idx: int, force_refresh: bool):
        mp = self._parsers[idx]
        self._housekeeping()
        try:
            self.log.emit(f"[{mp.name}] Running parser…")
            was_reset = bool(getattr(mp.core, "reset_state_before_run", False))
            core_run_parser(mp.core, logger=lambda s: self.log.emit(f"[{mp.name}] {s}"))
            self.log.emit(f"[{mp.name}] Update complete.")
            if was_reset and not getattr(mp.core, "reset_state_before_run", False):
                # the one-shot 'reload all emails' was used: save it as off
                self.settings_changed.emit()
            if mp.refresh_tabs:
                self.request_refresh_tabs.emit(mp.core.db_path, force_refresh)
            return

        except Exception as e:
            self.log.emit(f"[{mp.name}] ERROR: {e}")

            if self._auto_restart_outlook and self._looks_like_outlook_error(e):
                self.log.emit(f"[{mp.name}] Outlook/COM error detected; restarting Outlook and retrying once…")
                self._restart_outlook()
                try:
                    core_run_parser(mp.core, logger=lambda s: self.log.emit(f"[{mp.name}] {s}"))
                    self.log.emit(f"[{mp.name}] Update complete after Outlook restart.")
                    if mp.refresh_tabs:
                        self.request_refresh_tabs.emit(mp.core.db_path, force_refresh)
                    return
                except Exception as e2:
                    self.log.emit(f"[{mp.name}] Retry failed after Outlook restart: {e2}")
                    if self._restart_app_on_outlook_fail:
                        self.log.emit(f"[{mp.name}] Requesting app restart due to persistent Outlook error.")
                        self.app_restart_requested.emit("outlook_error_persisted")
                    return  # prevent falling through

    # -------------------- Hooks from UI --------------------
    def set_auto_update(self, index: int, enabled: bool):
        if 0 <= index < len(self._parsers):
            self._parsers[index].core.auto_run = enabled
            self._ensure_timer(self._parsers[index])

    def set_refresh_tabs(self, index: int, enabled: bool):
        if 0 <= index < len(self._parsers):
            self._parsers[index].refresh_tabs = enabled

    # -------------------- Utils --------------------
    @staticmethod
    def _derive_name(core_cfg: CoreConfig) -> str:
        if core_cfg.output_format == "db" and core_cfg.db_path:
            base = os.path.splitext(os.path.basename(core_cfg.db_path))[0]
            if base:
                return base
        if core_cfg.output_format in ("csv", "txt") and core_cfg.output_dir:
            return f"{os.path.basename(core_cfg.output_dir)}_{core_cfg.output_format}"
        return core_cfg.mailbox or "Parser"


# =============================== Dock UI ===============================

_PILL_SS = {
    # idle: semi-transparent so it adapts to light and dark backgrounds
    "idle":    "border-radius:8px; padding:1px 7px; font-size:10px; "
               "background: rgba(128,128,128,0.18); border: 1px solid rgba(128,128,128,0.3);",
    "running": "color:#ffffff; background:#2563eb; border-radius:8px; padding:1px 7px; font-size:10px;",
    "ok":      "color:#ffffff; background:#16a34a; border-radius:8px; padding:1px 7px; font-size:10px;",
    "error":   "color:#ffffff; background:#dc2626; border-radius:8px; padding:1px 7px; font-size:10px;",
}

_BTN_SS = (
    "QPushButton { font-size: 11px; border: 1px solid rgba(128,128,128,0.4); border-radius: 5px; "
    "  padding: 3px 10px; background: transparent; }"
    "QPushButton:hover   { background: rgba(128,128,128,0.15); }"
    "QPushButton:pressed { background: rgba(128,128,128,0.3); }"
)
def _ghost(btn):
    """Outline button: text colour comes from the theme QSS (QPushButton[ghost="true"])."""
    btn.setStyleSheet(_BTN_SS)
    btn.setProperty("ghost", True)


_BTN_BLUE_SS = (
    "QPushButton { font-size: 11px; border: none; border-radius: 5px; "
    "  padding: 3px 10px; background: #2563eb; color: #ffffff; font-weight: 600; }"
    "QPushButton:hover   { background: #1d4ed8; }"
    "QPushButton:pressed { background: #1e40af; }"
)
_BTN_RED_SS = (
    "QPushButton { font-size: 11px; border: 1px solid rgba(220,38,38,0.5); border-radius: 5px; "
    "  padding: 3px 10px; background: transparent; color: #dc2626; }"
    "QPushButton:hover   { background: rgba(220,38,38,0.1); }"
    "QPushButton:pressed { background: rgba(220,38,38,0.2); }"
)


_ICON_BTN_SS = (
    "QToolButton { border: 1px solid rgba(128,128,128,0.4); border-radius: 5px; padding: 2px 6px; "
    "  background: transparent; font-size: 12px; }"
    "QToolButton:hover { background: rgba(128,128,128,0.15); }"
    "QToolButton::menu-indicator { image: none; width: 0px; }"
)


class _GearButton(QToolButton):
    """⚙ button drawn as a vector icon in the button's theme text colour (the ⚙ emoji is grey on Windows
    and ignores the theme). Redrawn when the theme / stylesheet changes."""

    def __init__(self, tooltip: str = "", parent=None):
        super().__init__(parent)
        self._colour = None                         # before setStyleSheet: it fires changeEvent
        self.setStyleSheet(_ICON_BTN_SS)
        self.setProperty("ghost", True)            # text colour from the theme QSS
        self.setToolTip(tooltip)
        self.setMinimumHeight(26)
        self.setIconSize(QSize(16, 16))
        self._refresh_icon()

    def _refresh_icon(self):
        try:
            c = self.palette().color(QPalette.ColorRole.ButtonText)
            if getattr(self, "_colour", None) == c.name():
                return
            self._colour = c.name()
            self.setIcon(_gear_icon(c, 16))
        except Exception:
            pass                                    # never let an icon problem take the app down

    def changeEvent(self, ev):
        super().changeEvent(ev)
        if ev.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self._refresh_icon()

    def showEvent(self, ev):
        super().showEvent(ev)
        self._refresh_icon()


def _gear_icon(colour: QColor, size: int = 16) -> QIcon:
    """Gear: ring with 8 teeth and a hollow centre."""
    dpr = 2.0
    pm = QPixmap(int(size * dpr), int(size * dpr)); pm.setDevicePixelRatio(dpr); pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm); p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(size / 2.0, size / 2.0)
    path = QPainterPath()
    r_out, r_body, r_hole, tooth_w = size * 0.48, size * 0.36, size * 0.15, size * 0.22
    path.addEllipse(QPointF(0, 0), r_body, r_body)
    for i in range(8):
        t = QPainterPath(); t.addRoundedRect(QRectF(-tooth_w / 2, -r_out, tooth_w, r_out - r_body + 2), 1.2, 1.2)
        path = path.united(QTransform().rotate(45 * i).map(t))
    hole = QPainterPath(); hole.addEllipse(QPointF(0, 0), r_hole, r_hole)
    p.fillPath(path.subtracted(hole), colour)
    p.end()
    return QIcon(pm)


class _ParserCard(QFrame):
    """One compact row per parser: name + status, Auto toggle, Run now and ⚙ Configure.
    Everything else (name, source, output, schedule, refresh) lives in the Configure dialog."""

    def __init__(self, index: int, mp: ManagedParser, dock: "EmailParsersDock"):
        super().__init__(dock)
        self._index = index
        self._mp = mp
        self._dock = dock
        self.setObjectName("parserRow")
        self.setStyleSheet("QFrame#parserRow { border: 1px solid rgba(128,128,128,0.28); border-radius: 6px; }")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(4)

        top = QHBoxLayout(); top.setSpacing(6)
        self._name_lbl = ElidedLabel(mp.name)
        self._name_lbl.setStyleSheet("font-weight: 600; background: transparent;")
        top.addWidget(self._name_lbl, 1)
        self._status_pill = QLabel("idle")
        self._status_pill.setStyleSheet(_PILL_SS["idle"])
        top.addWidget(self._status_pill)
        lay.addLayout(top)

        bottom = QHBoxLayout(); bottom.setSpacing(6)
        self._auto_chk = QCheckBox("Auto")
        self._auto_chk.setChecked(mp.core.auto_run)
        self._auto_chk.toggled.connect(self._on_auto_toggled)
        bottom.addWidget(self._auto_chk)
        bottom.addStretch(1)
        self._btn_run = QPushButton("▶ Run now")
        self._btn_run.setMinimumHeight(26)
        self._btn_run.setStyleSheet(_BTN_BLUE_SS)
        self._btn_run.setToolTip(f"Run '{mp.name}' now")
        self._btn_run.clicked.connect(self._on_run)
        bottom.addWidget(self._btn_run)
        self._btn_cfg = _GearButton(f"Configure '{mp.name}' (name, source, output, schedule…)")
        self._btn_cfg.clicked.connect(self._on_edit)
        bottom.addWidget(self._btn_cfg)
        lay.addLayout(bottom)
        self.update_interval()

    def set_status(self, state: str):
        """state: 'idle' | 'running' | 'ok' | 'error'"""
        labels = {"idle": "idle", "running": "running…", "ok": "✓ ok", "error": "✕ error"}
        self._status_pill.setText(labels.get(state, state))
        self._status_pill.setStyleSheet(_PILL_SS.get(state, _PILL_SS["idle"]))

    def update_interval(self):
        """Show this parser's auto-run interval on its Auto toggle."""
        minutes = int(getattr(self._mp.core, "auto_run_interval_min", 15) or 15)
        self._auto_chk.setText(f"Auto · {minutes} min")
        self._auto_chk.setToolTip(f"Run automatically every {minutes} min (change the interval in ⚙ Configure)")

    def _on_auto_toggled(self, checked: bool):
        self._dock.mgr.set_auto_update(self._index, checked)
        self.update_interval()
        self._dock.mgr.settings_changed.emit()      # keep the project file in step

    def _on_run(self):
        self.set_status("running")
        self._dock.mgr.run_now(self._index, force_refresh=True)

    def _on_edit(self):
        self._dock._edit_one(self._index)


class EmailParsersDock(QWidget):
    """
    Dock UI: a header (Run All + ⚙ menu: add / export / import / remove) and one compact row per parser
    (status, Auto toggle, Run now, ⚙ Configure). All parser details are in its Configure dialog.
    """

    export_requested = pyqtSignal()
    import_requested = pyqtSignal()

    def __init__(self, mgr: EmailParserManager, parent=None):
        super().__init__(parent)
        self.mgr = mgr
        self._cards: List[_ParserCard] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # ── Top bar: title, Run All, settings menu ──────────────────────────
        top = QHBoxLayout()
        top.setSpacing(6)
        title = QLabel("Email / Webhook Parsers")
        title.setStyleSheet("font-weight: 600; font-size: 12px;")
        title.setWordWrap(True)          # wraps instead of forcing the panel wider
        top.addWidget(title, 1)
        self.btn_run_all = QPushButton("▶▶ Run All")
        self.btn_run_all.setMinimumHeight(28)
        self.btn_run_all.setStyleSheet(_BTN_BLUE_SS)
        self.btn_run_all.clicked.connect(self._run_all_clicked)
        top.addWidget(self.btn_run_all)

        self.btn_settings = _GearButton("Parser settings: add, export, import, remove")
        self.btn_settings.setMinimumHeight(28)
        self.btn_settings.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.settings_menu = QMenu(self.btn_settings)
        self.act_add = self.settings_menu.addAction("＋  Add parser…", self._add_clicked)
        self.settings_menu.addSeparator()
        self.act_export = self.settings_menu.addAction("⇪  Export parsers…", self.export_requested.emit)
        self.act_export.setToolTip("Save parsers and their lookup files to a .hpparsers file for another computer")
        self.act_import = self.settings_menu.addAction("⇩  Import parsers…", self.import_requested.emit)
        self.act_import.setToolTip("Add parsers (with their lookups) from a .hpparsers file")
        self.settings_menu.addSeparator()
        self.remove_menu = self.settings_menu.addMenu("✕  Remove parser")
        self.remove_menu.aboutToShow.connect(self._fill_remove_menu)
        self.settings_menu.setToolTipsVisible(True)
        self.btn_settings.setMenu(self.settings_menu)
        top.addWidget(self.btn_settings)
        root.addLayout(top)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: rgba(128,128,128,0.3);")
        root.addWidget(sep)

        # ── Scrollable cards area ─────────────────────────────────────────────
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        # cards fit the panel width (no sideways scrolling)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(self._scroll, 1)

        self._cards_widget = QWidget()
        self._cards_lay = QVBoxLayout(self._cards_widget)
        self._cards_lay.setContentsMargins(0, 0, 0, 0)
        self._cards_lay.setSpacing(4)
        self._cards_lay.addStretch(1)
        self._scroll.setWidget(self._cards_widget)

        # ── Empty placeholder ─────────────────────────────────────────────────
        self._empty_lbl = QLabel(
            "No parsers configured.\n\nClick  ＋ Add  to set one up."
        )
        self._empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_lbl.setStyleSheet(
            "color: #9ca3af; font-size: 12px; padding: 24px; background: transparent;"
        )
        self._cards_lay.insertWidget(0, self._empty_lbl)

        # Connect log signal so we can update card status
        self.mgr.log.connect(self._on_log)

        self.reload()

    # ── Rebuild ───────────────────────────────────────────────────────────────

    def reload(self):
        # Remove old cards (leave the stretch at the end)
        for card in self._cards:
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()

        parsers = self.mgr.parsers()
        self._empty_lbl.setVisible(len(parsers) == 0)

        for idx, mp in enumerate(parsers):
            card = _ParserCard(idx, mp, self)
            self._cards.append(card)
            self._cards_lay.insertWidget(idx, card)

    # ── Actions ───────────────────────────────────────────────────────────────

    def _fill_remove_menu(self):
        self.remove_menu.clear()
        parsers = self.mgr.parsers()
        if not parsers:
            self.remove_menu.addAction("(no parsers)").setEnabled(False)
            return
        for i, mp in enumerate(parsers):
            self.remove_menu.addAction(mp.name, lambda i=i: self._remove_one(i))

    def _remove_one(self, index: int, confirm: bool = True):
        if not (0 <= index < len(self.mgr.parsers())):
            return
        name = self.mgr.parsers()[index].name
        if confirm and QMessageBox.question(
                self, "Remove parser", f"Remove parser '{name}'?\n\nIts data and state files are kept on disk.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.mgr.remove_parser(index)
        self.reload()
        self.mgr.settings_changed.emit()     # keep the project file in step

    def _run_all_clicked(self):
        for card in self._cards:
            card.set_status("running")
        self.mgr.run_all_now()

    def _shared_lookups(self) -> list:
        """Lookup files the existing parsers use, most used first."""
        count: dict = {}
        for mp in self.mgr.parsers():
            p = (getattr(mp.core, "lookup_path", "") or "").strip()
            if p and os.path.isfile(p):
                count[p] = count.get(p, 0) + 1
        return sorted(count, key=lambda p: -count[p])

    def _add_clicked(self):
        dlg = EmailParserDialog(self, shared_lookups=self._shared_lookups())
        if dlg.exec() == dlg.DialogCode.Accepted:
            core_cfg = dlg.get_config()
            name = EmailParserManager._derive_name(core_cfg)
            self.mgr.add_parser(core_cfg, name=name)
            self.reload()
            self.mgr.settings_changed.emit()     # keep the project file in step

    def _edit_one(self, index: int):
        if 0 <= index < len(self.mgr._parsers):
            mp = self.mgr._parsers[index]
            mp.core.refresh_tabs = mp.refresh_tabs

            def store(cfg):
                # a new name in Configure: move the state DB first so the parser keeps its checkpoint
                new_name = (getattr(cfg, "parser_name", "") or "").strip()
                if new_name and new_name != self.mgr._parsers[index].name:
                    self.mgr.rename_parser(index, new_name)
                self.mgr.update_parser(index, cfg)
                self.reload()
                self.mgr.settings_changed.emit()     # keep the project file in step

            dlg = EmailParserDialog(self, initial=mp.core, shared_lookups=self._shared_lookups(), on_apply=store)
            if dlg.exec() == dlg.DialogCode.Accepted:
                store(dlg.get_config())

    def _on_log(self, msg: str):
        """Update card status pill based on log messages."""
        for card in self._cards:
            name = card._mp.name
            if f"[{name}]" not in msg:
                continue
            if "running parser" in msg.lower():
                card.set_status("running")
            elif "complete" in msg.lower():
                card.set_status("ok")
            elif "error" in msg.lower() or "failed" in msg.lower():
                card.set_status("error")

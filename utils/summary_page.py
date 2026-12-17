# utils/summary_page.py
from __future__ import annotations

import sqlite3
import uuid as _uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
from PyQt6.QtGui import QBrush, QColor, QPainter, QPen
from PyQt6.QtCore import Qt, QTimer, QRect

from PyQt6.QtWidgets import (
    QWidget,
    QSplitter,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QAbstractItemView,
    QHeaderView,
    QDialog,
    QDialogButtonBox,
    QListWidget,
    QListWidgetItem,
    QSpinBox,
    QFormLayout,
    QStyledItemDelegate,
)

from utils.time_settings import local_zone, parse_series_to_local_naive
from utils.alerts import REGISTRY, AlertSpec
from utils.alerts import summary_stale_alerts as stale_mod
from utils.alerts.evaluator import load_specs, save_specs
from utils.alerts.store import read_last_status, read_last_observed, read_current_settings
from utils.constants import is_battery_column, is_project_table
from utils.location_view import location_badge, is_location_spec
from utils import availability as _av
from utils import project_context

# Force registration of the Stale handler (ensures REGISTRY["Stale"] exists)
try:
    from utils.alerts import stale_alert as _stale_alert  # noqa: F401
except Exception:
    _stale_alert = None


# ------------------------- DB helpers -------------------------


def _list_user_tables(db_path: str) -> list[str]:
    try:
        with sqlite3.connect(db_path, timeout=10) as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            )
            return [r[0] for r in cur.fetchall() if is_project_table(r[0])]
    except Exception:
        return []


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    try:
        rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        return [r[1] for r in rows]
    except Exception:
        return []


def _choose_dt_col(conn: sqlite3.Connection, table: str) -> Optional[str]:
    cols = _table_columns(conn, table)
    pref = ["received_time", "timestamp", "datetime", "time", "date"]
    lower = {c.lower(): c for c in cols}
    for name in pref:
        if name in lower:
            return lower[name]
    return cols[0] if cols else None


def _fmt_dt(x: Optional[pd.Timestamp]) -> str:
    if x is None or pd.isna(x):
        return "—"
    try:
        return pd.Timestamp(x).to_pydatetime().strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(x)


def _fmt_td(td: Optional[pd.Timedelta]) -> str:
    if td is None or pd.isna(td):
        return "—"
    total = int(max(0, td.total_seconds()))
    d, rem = divmod(total, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    return f"{d}d {h:02}:{m:02}:{s:02}" if d > 0 else f"{h:02}:{m:02}:{s:02}"


def _status_to_level(st: Any) -> str:
    """Map Status enum (or string) to 'green/amber/red/off/unknown'."""
    if st is None:
        return "unknown"
    if hasattr(st, "value"):
        st = st.value
    s = str(st).strip().upper()
    if s in {"GREEN", "AMBER", "RED"}:
        return s.lower()
    if s == "OFF":
        return "off"
    return "unknown"


def _status_color(level: str) -> QColor:
    lvl = (level or "").strip().lower()
    css = {
        "green": "#2f9e44",
        "amber": "#f59f00",
        "red": "#e03131",
        "unknown": "#868e96",
        "off": "#868e96",
    }.get(lvl, "#868e96")
    return QColor(css)


# ------------------------- Columns -------------------------

DEFAULT_COLS       = ["Project", "Since last", "Alerts", "Last DP"]
ALL_AVAILABLE_COLS = ["Project", "Group", "Count", "Since last", "Availability", "Alerts", "Battery", "Location",
                      "Last DP", "First DP"]
COLUMNS_VERSION = 2   # v2 added Group + Availability (shown once on old projects; can be removed)

# Custom data roles
ROLE_SINCE_LEVEL = int(Qt.ItemDataRole.UserRole) + 1
ROLE_ALERTS      = int(Qt.ItemDataRole.UserRole) + 2  # list of (char, level, enabled)
ROLE_BATTERY     = int(Qt.ItemDataRole.UserRole) + 3  # list of (value_str, level, enabled)
ROLE_LOCATION    = int(Qt.ItemDataRole.UserRole) + 4  # [(text, level, enabled, note, spec_id)]
ROLE_AVAIL_LEVEL = int(Qt.ItemDataRole.UserRole) + 5  # 'green' | 'amber' | 'red'

# Column header icon prefixes (Unicode, consistent on Windows/Qt)
_COL_ICONS = {
    "Project":    "📁",
    "Group":      "▦",
    "Availability": "📶",
    "Since last": "⏱",
    "Battery":    "⚡",
    "Location":   "📍",
    "Last DP":    "❤",
    "Alerts":     "🔔",
}


# ------------------------- Delegate (the important bit) -------------------------

class SinceLastDelegate(QStyledItemDelegate):
    """
    Paint the "Since last" column ourselves so QSS / alternating rows cannot override it.
    Forces consistent text colour (white) ONLY for this column.
    """
    def paint(self, painter: QPainter, option, index):
        # Read level from our custom role
        level = index.data(ROLE_SINCE_LEVEL)
        level = str(level or "unknown").lower()
        bg = _status_color(level)

        # Text we want to show
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")

        painter.save()

        # 1) Fill background ourselves (this bypasses QSS + alternatingRowColors)
        painter.fillRect(option.rect, bg)

        # 2) Draw text ourselves (this bypasses QSS text colour)
        painter.setPen(QPen(QColor("#ffffff")))

        # Left aligned, vertically centered, with padding
        pad = 8
        r = QRect(option.rect)
        r.adjust(pad, 0, -pad, 0)

        fm = painter.fontMetrics()
        elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, r.width())
        painter.drawText(r, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), elided)

        painter.restore()

    def sizeHint(self, option, index):
        return super().sizeHint(option, index)


class AvailabilityDelegate(QStyledItemDelegate):
    """Availability column: filled traffic-light cell (green >= 85 %, amber >= 75 %, red below)."""
    def paint(self, painter: QPainter, option, index):
        level = str(index.data(ROLE_AVAIL_LEVEL) or "")
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        if not level:
            return super().paint(painter, option, index)
        painter.save()
        painter.fillRect(option.rect, QColor(_av.LEVEL_FILL.get(level, "#868e96")))
        painter.setPen(QPen(QColor(_av.LEVEL_TEXT.get(level, "#ffffff"))))
        f = painter.font(); f.setBold(True); painter.setFont(f)
        painter.drawText(option.rect, int(Qt.AlignmentFlag.AlignCenter), text)
        painter.restore()


# Kind char → display letter
_KIND_LETTER = {"Stale": "S", "Threshold": "T", "MissingData": "M", "Distance": "D"}
# Fallback: first letter of kind
_BADGE_SIZE = 18   # diameter of each coloured circle
_BADGE_GAP  = 3    # gap between badges


class AlertsDelegate(QStyledItemDelegate):
    """
    Paint the Alerts column as a strip of coloured letter-badge circles.

    Each badge represents one alert for the table.
    Colour = status level (green/amber/red/off/unknown).
    Letter = first char of kind (S=Stale, T=Threshold, M=MissingData, D=Distance).
    Greyed-out if enabled=False.

    Data is stored on the cell via ROLE_ALERTS:
        List[Tuple[str, str, bool]]   →   (kind_char, level, enabled)
    """

    def paint(self, painter: QPainter, option, index):
        badges = index.data(ROLE_ALERTS)

        # Let Qt draw the standard cell background first
        super().paint(painter, option, index)

        if not badges:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        r = option.rect
        x = r.left() + 4
        cy = r.top() + r.height() // 2

        for kind_char, level, enabled, *_ in badges:
            color = _status_color(level)
            if not enabled:
                color = QColor("#adb5bd")   # grey-out disabled alerts

            # Circle
            painter.setBrush(QBrush(color))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(x, cy - _BADGE_SIZE // 2, _BADGE_SIZE, _BADGE_SIZE)

            # Letter
            painter.setPen(QPen(QColor("#ffffff")))
            fr = QRect(x, cy - _BADGE_SIZE // 2, _BADGE_SIZE, _BADGE_SIZE)
            painter.drawText(
                fr,
                int(Qt.AlignmentFlag.AlignCenter),
                kind_char[:1].upper(),
            )
            x += _BADGE_SIZE + _BADGE_GAP

        painter.restore()

    def sizeHint(self, option, index):
        badges = index.data(ROLE_ALERTS)
        n = len(badges) if badges else 0
        w = max(40, n * (_BADGE_SIZE + _BADGE_GAP) + 8)
        h = max(super().sizeHint(option, index).height(), _BADGE_SIZE + 6)
        from PyQt6.QtCore import QSize
        return QSize(w, h)


_BATT_H   = 20   # pill height
_BATT_GAP = 4    # gap between pills
_BATT_HPAD = 7   # horizontal text padding inside pill


class BatteryDelegate(QStyledItemDelegate):
    """
    Paint the Battery column as a strip of coloured pill badges showing voltage values.

    Each pill represents one Threshold-type alert for the table.
    Colour = status level (green/amber/red/off/unknown).
    Text   = latest value of the monitored column (e.g. "12.4V").
    """

    role = ROLE_BATTERY

    def paint(self, painter: QPainter, option, index):
        badges = index.data(self.role)
        super().paint(painter, option, index)
        if not badges:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        r = option.rect
        x = r.left() + 4
        cy = r.top() + r.height() // 2

        fm = painter.fontMetrics()
        for value_str, level, enabled, *_ in badges:
            color = _status_color(level)
            if not enabled:
                color = QColor("#adb5bd")

            text_w = fm.horizontalAdvance(str(value_str))
            pill_w = text_w + _BATT_HPAD * 2
            from PyQt6.QtCore import QRect as _QRect
            pill_rect = _QRect(x, cy - _BATT_H // 2, pill_w, _BATT_H)

            painter.setBrush(QBrush(color))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(pill_rect, _BATT_H / 2, _BATT_H / 2)

            painter.setPen(QPen(QColor("#ffffff")))
            painter.drawText(pill_rect, int(Qt.AlignmentFlag.AlignCenter), str(value_str))

            x += pill_w + _BATT_GAP

        painter.restore()

    def sizeHint(self, option, index):
        badges = index.data(self.role)
        from PyQt6.QtCore import QSize
        if not badges:
            return QSize(50, super().sizeHint(option, index).height())
        fm = option.fontMetrics
        total_w = 8
        for value_str, _level, _en, *_ in badges:
            text_w = fm.horizontalAdvance(str(value_str))
            total_w += text_w + _BATT_HPAD * 2 + _BATT_GAP
        h = max(super().sizeHint(option, index).height(), _BATT_H + 6)
        return QSize(max(50, total_w), h)


class LocationDelegate(BatteryDelegate):
    """Location column: one pill — distance from the watch-circle centre (or the latest position)."""
    role = ROLE_LOCATION


# ------------------------- Config -------------------------


def _default_stale_payload() -> Dict[str, Any]:
    """
    Mirrors utils/alerts/stale_alert.py defaults (safe subset; extra keys OK).
    """
    return {
        "amber_min": 30,
        "red_min": 60,
        "scope_all": False,  # False → since last; True → max historical gap
        "interval_min": 15,
        "email_cooldown_min": 240,
        "email_on_amber": False,
        "email_on_escalation": True,
        "email_on_recovery": False,
        "recipients": [],
        "threshold_min": 30,  # legacy
        "also_tables": [],  # optional multi-table monitoring
    }


@dataclass
class SummaryState:
    selected_tables: List[str]
    columns: List[str]
    sample_limit: int
    stale_cfg_by_table: Dict[str, Dict[str, Any]]

    def to_json(self) -> Dict[str, Any]:
        return {
            "selected_tables": list(self.selected_tables),
            "columns": list(self.columns),
            "columns_version": COLUMNS_VERSION,
            "sample_limit": int(self.sample_limit),
            "stale_cfg_by_table": dict(self.stale_cfg_by_table or {}),
        }

    @staticmethod
    def from_json(d: Dict[str, Any], *, db_tables: List[str]) -> "SummaryState":
        sel = d.get("selected_tables") or []
        sel = [t for t in sel if t in db_tables]
        if not sel:
            sel = list(db_tables)

        cols = d.get("columns") or []
        # Migrate old column names
        _rename = {"Std gap": None, "Avg gap": None, "Last time": "Last DP"}
        migrated = []
        for c in cols:
            if c in _rename:
                replacement = _rename[c]
                if replacement and replacement not in migrated:
                    migrated.append(replacement)
                # None → drop the column (now merged into Since last)
            else:
                migrated.append(c)
        cols = [c for c in migrated if c in ALL_AVAILABLE_COLS]
        if not cols:
            cols = list(DEFAULT_COLS)
        # Add any new DEFAULT_COLS that weren't in the saved state
        for dc in DEFAULT_COLS:
            if dc not in cols:
                cols.append(dc)
        # v2: show the new Group + Availability columns once (user can remove them via Columns…)
        if int(d.get("columns_version") or 1) < 2:
            if "Group" not in cols:
                cols.insert(cols.index("Project") + 1 if "Project" in cols else 0, "Group")
            if "Availability" not in cols:
                cols.insert(cols.index("Since last") + 1 if "Since last" in cols else len(cols), "Availability")

        sample = int(d.get("sample_limit") or 20000)
        sample = max(2000, min(sample, 200000))

        raw_cfg = d.get("stale_cfg_by_table") or {}
        cfg: Dict[str, Dict[str, Any]] = {}
        if isinstance(raw_cfg, dict):
            for k, v in raw_cfg.items():
                if k in db_tables and isinstance(v, dict):
                    cfg[k] = dict(v)

        return SummaryState(
            selected_tables=sel,
            columns=cols,
            sample_limit=sample,
            stale_cfg_by_table=cfg,
        )

    def stale_cfg_for(self, table: str) -> Dict[str, Any]:
        base = _default_stale_payload()
        user = dict(self.stale_cfg_by_table.get(table, {}) or {})
        base.update(user)
        if "amber_min" in base:
            base["threshold_min"] = int(base.get("amber_min") or base.get("threshold_min") or 30)
        return base

    def set_stale_cfg(self, table: str, payload: Dict[str, Any]) -> None:
        if isinstance(payload, dict):
            self.stale_cfg_by_table[table] = dict(payload)


# ------------------------- Dialogs -------------------------


class _PickListDialog(QDialog):
    """Simple checklist dialog. Optionally supports re-order via move up/down."""

    def __init__(
        self,
        title: str,
        items: List[str],
        checked: List[str],
        parent=None,
        *,
        allow_reorder: bool = False,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)

        v = QVBoxLayout(self)

        self.list = QListWidget(self)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        checked_set = set(checked or [])
        for it in items:
            li = QListWidgetItem(it)
            li.setFlags(li.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            li.setCheckState(Qt.CheckState.Checked if it in checked_set else Qt.CheckState.Unchecked)
            self.list.addItem(li)
        v.addWidget(self.list, 1)

        btn_row = QHBoxLayout()
        self.btn_up = QPushButton("Move up", self)
        self.btn_dn = QPushButton("Move down", self)
        self.btn_up.setVisible(allow_reorder)
        self.btn_dn.setVisible(allow_reorder)
        btn_row.addWidget(self.btn_up)
        btn_row.addWidget(self.btn_dn)
        btn_row.addStretch(1)
        v.addLayout(btn_row)

        self.btn_up.clicked.connect(self._move_up)
        self.btn_dn.clicked.connect(self._move_down)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        v.addWidget(btns)

    def _move_up(self):
        r = self.list.currentRow()
        if r <= 0:
            return
        it = self.list.takeItem(r)
        self.list.insertItem(r - 1, it)
        self.list.setCurrentRow(r - 1)

    def _move_down(self):
        r = self.list.currentRow()
        if r < 0 or r >= self.list.count() - 1:
            return
        it = self.list.takeItem(r)
        self.list.insertItem(r + 1, it)
        self.list.setCurrentRow(r + 1)

    def result_checked_in_order(self) -> List[str]:
        out: List[str] = []
        for i in range(self.list.count()):
            li = self.list.item(i)
            if li.checkState() == Qt.CheckState.Checked:
                out.append(li.text())
        return out


class _SettingsDialog(QDialog):
    def __init__(self, state: SummaryState, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Summary settings")
        self.setModal(True)
        self._state = state

        v = QVBoxLayout(self)
        form = QFormLayout()
        self.spin_sample = QSpinBox(self)
        self.spin_sample.setRange(2000, 200000)
        self.spin_sample.setSingleStep(2000)
        self.spin_sample.setValue(int(state.sample_limit))
        form.addRow("Gap stats sample size (rows):", self.spin_sample)
        v.addLayout(form)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        v.addWidget(btns)

    def result_sample_limit(self) -> int:
        return int(self.spin_sample.value())


# ------------------------- Minimal Host (for stale viewer/editor) -------------------------


class _LiteHost:
    """Minimal Host-like object for alert viewers/editors: db_path, table_name, df, datetime_col."""

    def __init__(self, db_path: str, table: str, df: pd.DataFrame, dt_col: str):
        self.db_path = db_path
        self.table_name = table
        self.df = df
        self.datetime_col = dt_col


# ------------------------- Main Page -------------------------


class SummaryPage(QWidget):
    """
    Summary dashboard as a single table.

    Performance model:
    - Full refresh (expensive): refresh_from_db() -> recompute everything.
    - Light refresh (cheap): refresh_light_from_db() -> updates count + last timestamp only.
    - Tick: updates Since last visually every second using cached last_dt (no DB I/O).
    """

    def __init__(self, db_path: str, alerts_provider: Optional[Any] = None, parent=None):
        super().__init__(parent)
        self.db_path = db_path
        self.alerts_provider = alerts_provider

        self._db_tables = stale_mod.list_user_tables(self.db_path)
        self._state = SummaryState(
            selected_tables=list(self._db_tables),
            columns=list(DEFAULT_COLS),
            sample_limit=20000,
            stale_cfg_by_table={},
        )

        # table -> dict(count, last_dt, last_time_str, std_gap_str, std_gap_tip, since_last_level, since_last_tip, dt_col)
        self._stats_cache: Dict[str, Dict[str, Any]] = {}
        self._avail_ts: Dict[str, Dict[str, Any]] = {}   # table -> {dt_col, ts (sorted np), raw_max, n}
        self._host_by_table: Dict[str, _LiteHost] = {}
        self._building = False

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        # Header
        top = QHBoxLayout()
        self.badge_lbl = QLabel("—")
        self.badge_lbl.setStyleSheet(
            "padding:4px 10px; border-radius:10px; background:#343a40; color:white; font-weight:bold;"
        )
        top.addWidget(self.badge_lbl)

        self.btn_refresh = QPushButton("Refresh", self)
        self.btn_refresh.clicked.connect(self.refresh_from_db)
        top.addWidget(self.btn_refresh)

        self.btn_projects = QPushButton("Projects…", self)
        self.btn_projects.clicked.connect(self._pick_projects)
        top.addWidget(self.btn_projects)

        self.btn_columns = QPushButton("Columns…", self)
        self.btn_columns.clicked.connect(self._pick_columns)
        top.addWidget(self.btn_columns)

        self.btn_settings = QPushButton("Settings…", self)
        self.btn_settings.clicked.connect(self._open_settings)
        top.addWidget(self.btn_settings)

        top.addStretch(1)
        root.addLayout(top)

        # Table
        self.table = QTableWidget(self)
        self.table.setColumnCount(0)
        self.table.setRowCount(0)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.cellClicked.connect(self._on_cell_clicked)

        # Group map above the table (drag the divider to resize or hide it)
        self.open_group = None          # set by ProjectsView: open_group(name)
        self._map_fix = {}
        self._map_fix_t = 0.0
        self._split = QSplitter(Qt.Orientation.Vertical, self)
        try:
            from utils.groups_map import GroupsMapWidget
            self.group_map = GroupsMapWidget(self, open_group=lambda g: self.open_group and self.open_group(g))
            self._split.addWidget(self.group_map)
        except Exception as e:
            print(f"[SummaryPage] group map unavailable: {e!r}")
            self.group_map = None
        self._split.addWidget(self.table)
        self._split.setStretchFactor(0, 0)
        self._split.setStretchFactor(1, 1)
        self._split.setSizes([230, 600])
        root.addWidget(self._split, 1)

        # Tick timer: updates “Since last” visually without DB calls
        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._tick_since_last_only)
        self._tick.start()

        self.refresh_from_db()

    # ---------------- persistence hooks ----------------

    def export_state(self) -> Dict[str, Any]:
        return self._state.to_json()

    def import_state(self, data: Dict[str, Any]):
        self._db_tables = stale_mod.list_user_tables(self.db_path)
        self._state = SummaryState.from_json(data or {}, db_tables=self._db_tables)
        self.refresh_from_db()

    # ---------------- pickers / settings ----------------

    def _pick_projects(self):
        self._db_tables = stale_mod.list_user_tables(self.db_path)
        dlg = _PickListDialog(
            "Select projects to show",
            items=list(self._db_tables),
            checked=list(self._state.selected_tables),
            parent=self,
            allow_reorder=False,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            picked = dlg.result_checked_in_order()
            self._state.selected_tables = picked if picked else list(self._db_tables)
            self.refresh_from_db()

    def _pick_columns(self):
        dlg = _PickListDialog(
            "Select columns (and reorder)",
            items=list(ALL_AVAILABLE_COLS),
            checked=list(self._state.columns),
            parent=self,
            allow_reorder=True,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            cols = dlg.result_checked_in_order()
            self._state.columns = cols if cols else list(DEFAULT_COLS)
            self._render_from_cache()

    def _open_settings(self):
        dlg = _SettingsDialog(self._state, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._state.sample_limit = dlg.result_sample_limit()
            self.refresh_from_db()

    # ---------------- click handling ----------------
    # ---------------- stale alert syncing (single source of truth) ----------------

    def _provider_find_stale(self, table: str) -> Optional[AlertSpec]:
        """
        Ask the alerts_provider for the *canonical* Stale alert for this table.

        We intentionally duck-type this so it works with whatever your Alerts tab/manager exposes.
        Supported provider methods (first match wins):
          - get_stale_alert(table) -> AlertSpec|None
          - find_alert(table, kind) -> AlertSpec|None
          - get_alert(table, kind) -> AlertSpec|None
        """
        ap = self.alerts_provider
        if ap is None:
            return None

        for fn_name in ("get_stale_alert", "find_alert", "get_alert"):
            fn = getattr(ap, fn_name, None)
            if callable(fn):
                try:
                    # common conventions
                    if fn_name == "get_stale_alert":
                        spec = fn(table)
                    else:
                        spec = fn(table, "Stale")
                    if isinstance(spec, AlertSpec):
                        return spec
                except Exception:
                    pass
        return None

    def _provider_upsert_alert(self, table: str, spec: AlertSpec) -> None:
        """
        Persist the spec back into the alerts system.
        Supported provider methods:
          - upsert_alert(table, spec)
          - save_alert(table, spec)
          - set_alert(table, spec)
        """
        ap = self.alerts_provider
        if ap is None:
            return

        for fn_name in ("upsert_alert", "save_alert", "set_alert"):
            fn = getattr(ap, fn_name, None)
            if callable(fn):
                try:
                    fn(table, spec)
                    return
                except Exception:
                    pass

    def _get_canonical_stale_spec(self, table: str) -> AlertSpec:
        """
        Return the *single* alert spec we should use for 'Since last'.
        Priority:
          1) alerts_provider's stored Stale alert (canonical)
          2) SummaryState fallback (legacy)
        """
        # 1) canonical from provider
        spec = self._provider_find_stale(table)
        if spec is not None:
            return spec

        # 2) fallback: build from SummaryState (your current behavior)
        payload = self._state.stale_cfg_for(table)
        return stale_mod.build_spec_for_table(table, payload)

    def _on_cell_clicked(self, row: int, col: int):
        headers = self._header_names()
        if col < 0 or col >= len(headers):
            return

        table = self._table_name_from_row(row, headers)
        if not table:
            return

        if headers[col] == "Battery":
            self._open_battery_chart(table, row, col)
            return

        if headers[col] == "Location":
            self._open_location(table)
            return

        if headers[col] == "Availability":
            self._open_availability_view(table)
            return

        if headers[col] == "Alerts":
            self._open_alerts_dialog(table)
            return

        if headers[col] != "Since last":
            return

        self._open_stale_viewer(table)

    def _battery_pill_index_at_cursor(self, row: int, col: int, n_pills: int) -> int:
        """Return which pill in the Battery cell the mouse is over (mirrors BatteryDelegate.paint)."""
        if n_pills <= 1:
            return 0
        try:
            from PyQt6.QtGui import QCursor
            pos = self.table.viewport().mapFromGlobal(QCursor.pos())
            rect = self.table.visualRect(self.table.model().index(row, col))
            it = self.table.item(row, col)
            badges = it.data(ROLE_BATTERY) if it else None
            fm = self.table.fontMetrics()
            x = rect.left() + 4
            for i, (value_str, *_rest) in enumerate(badges or []):
                pill_w = fm.horizontalAdvance(str(value_str)) + _BATT_HPAD * 2
                if pos.x() < x + pill_w + _BATT_GAP // 2:
                    return i
                x += pill_w + _BATT_GAP
            return n_pills - 1
        except Exception:
            return 0

    def _open_battery_chart(self, table: str, row: int, col: int):
        """Open the battery voltage chart (Threshold viewer) for the clicked pill.

        Falls back to the alerts dialog only when the table has no battery alert
        to chart (e.g. the user removed them all).
        """
        try:
            specs = load_specs(self.db_path, table)
        except Exception:
            specs = []
        battery_specs = [s for s in specs if self._spec_is_battery(s)]
        if not battery_specs:
            self._open_alerts_dialog(table)
            return

        # Pills are built in the same order as battery_specs (see _load_battery_values)
        it = self.table.item(row, col)
        badges = (it.data(ROLE_BATTERY) if it else None) or []
        idx = self._battery_pill_index_at_cursor(row, col, len(badges))
        spec = None
        if 0 <= idx < len(badges) and len(badges[idx]) > 4:
            spec = next((s for s in battery_specs if str(s.id) == str(badges[idx][4])), None)
        if spec is None:
            spec = battery_specs[min(idx, len(battery_specs) - 1)]

        handler = REGISTRY.get(spec.kind)
        if not handler or not hasattr(handler, "create_viewer"):
            self._open_alerts_dialog(table)
            return

        val_col = str((spec.payload or {}).get("column", "") or "")
        try:
            with sqlite3.connect(self.db_path, timeout=10) as conn:
                dt_col = _choose_dt_col(conn, table)
                if not dt_col or val_col not in _table_columns(conn, table):
                    raise ValueError(f"Column '{val_col}' not found in {table}")
                df = pd.read_sql_query(
                    f'SELECT "{dt_col}", "{val_col}" FROM "{table}" '
                    f'WHERE "{val_col}" IS NOT NULL '
                    f'ORDER BY "{dt_col}" DESC LIMIT 200000',
                    conn,
                )
        except Exception as e:
            QMessageBox.warning(self, "Battery", f"Could not load battery data for {table}:\n{e}")
            return
        df = df.iloc[::-1].reset_index(drop=True)
        df[dt_col] = parse_series_to_local_naive(df[dt_col])
        host = _LiteHost(self.db_path, table, df, dt_col)
        self._battery_host = host  # used by configure_spec() for "Edit thresholds"

        try:
            dlg = handler.create_viewer(spec, host, self)
            dlg.setWindowTitle(f"{table} — {spec.name or val_col}")
            try:
                dlg.range_combo.setCurrentText("7 d")
                dlg._rebuild()
            except Exception:
                pass
            dlg.exec()
        except Exception as e:
            QMessageBox.critical(self, "Battery", str(e))
            return
        finally:
            self._battery_host = None

        # Thresholds may have been edited from the chart's "Edit thresholds" button
        try:
            save_specs(self.db_path, table, specs)
        except Exception:
            pass
        self._refresh_alerts_cell_for_table(table)

    def _open_location(self, table: str):
        """Map of the latest positions; the user sets the watch circle there."""
        try:
            from utils.location_view import LocationDialog
            with sqlite3.connect(self.db_path, timeout=10) as conn:
                dt_col = _choose_dt_col(conn, table)
            dlg = LocationDialog(self.db_path, table, dt_col, self)
        except Exception as e:
            QMessageBox.critical(self, "Location", f"Could not open the location map:\n{e}")
            return
        dlg.exec()
        self._refresh_alerts_cell_for_table(table)

    def _location_cell(self, table: str) -> QTableWidgetItem:
        try:
            with sqlite3.connect(self.db_path, timeout=5) as conn:
                dt_col = _choose_dt_col(conn, table)
            badges = location_badge(self.db_path, table, dt_col)
        except Exception:
            badges = []
        it = QTableWidgetItem("")
        it.setData(ROLE_LOCATION, badges)
        it.setToolTip(badges[0][3] if badges else "No latitude/longitude columns found for this project.")
        return it

    def _open_alerts_dialog(self, table: str):
        """Open the TableAlertsDialog for per-table alert management."""
        try:
            from utils.alerts.alerts_panel import TableAlertsDialog
        except Exception as e:
            QMessageBox.critical(self, "Alerts", f"Could not load alerts panel:\n{e}")
            return

        dlg = TableAlertsDialog(
            db_path=self.db_path,
            table_name=table,
            parent=self,
        )
        dlg.exec()
        # Refresh alerts column for this table after dialog closes
        self._refresh_alerts_cell_for_table(table)

    def _open_stale_viewer(self, table: str):
        host = self._build_host_for_stale(table, for_viewer=True)
        if host is None:
            QMessageBox.information(self, "Since last", f"Could not load data for {table}.")
            return
        self._host_by_table[table] = host

        payload = self._state.stale_cfg_for(table)
        spec = AlertSpec(
            id=table,
            kind="Stale",
            name=f"Since last — {table}",
            enabled=True,
            recipients=list(payload.get("recipients", []) or []),
            payload=payload,
        )

        handler = REGISTRY.get("Stale")
        if not handler:
            QMessageBox.information(
                self,
                "Since last",
                "Stale handler not registered. Import utils.alerts.stale_alert.",
            )
            return

        try:
            dlg = handler.create_viewer(spec, host, self)
            if isinstance(dlg, QDialog):
                dlg.exec()
        except Exception as e:
            QMessageBox.critical(self, "Since last", str(e))
            return

        # Persist edits:
        # 1) If we have an alerts_provider, save back into the canonical alert store
        self._provider_upsert_alert(table, spec)

        # 2) Also keep SummaryState in sync as fallback/legacy (optional but safe)
        try:
            self._state.set_stale_cfg(table, dict(spec.payload or {}))
        except Exception:
            pass

        # Thresholds changed → recompute status colours (no DB refresh)
        self._recompute_status_for_table_from_cache(table)
        self._render_from_cache()

    def _table_name_from_row(self, row: int, headers: Optional[List[str]] = None) -> Optional[str]:
        if headers is None:
            headers = self._header_names()
        for c in range(self.table.columnCount()):
            if c < len(headers) and headers[c] == "Project":
                it = self.table.item(row, c)
                if it:
                    return str(it.data(Qt.ItemDataRole.UserRole) or it.text())
        return None

    # Used by StaleViewDialog._on_edit() (it checks for parent.configure_spec(spec))
    def configure_spec(self, spec: AlertSpec):
        # Battery chart's "Edit thresholds" button: open the Threshold editor;
        # _open_battery_chart saves the edited spec when the chart closes.
        if getattr(spec, "kind", "") == "Threshold":
            handler = REGISTRY.get("Threshold")
            host = getattr(self, "_battery_host", None)
            if handler and host is not None:
                try:
                    handler.create_editor(spec, host, self).exec()
                except Exception as e:
                    QMessageBox.critical(self, "Edit thresholds", str(e))
            return

        table = str(getattr(spec, "id", "") or "")
        if not table:
            return
        host = self._host_by_table.get(table)
        if host is None:
            host = self._build_host_for_stale(table, for_viewer=True)
            if host is None:
                return
            self._host_by_table[table] = host

        handler = REGISTRY.get(spec.kind)
        if not handler or not hasattr(handler, "create_editor"):
            return

        try:
            dlg = handler.create_editor(spec, host, self)
            if isinstance(dlg, QDialog) and dlg.exec():
                self._state.set_stale_cfg(table, dict(spec.payload or {}))
        except Exception:
            pass

    # ---------------- refresh (DB vs cache) ----------------

    def refresh_from_db(self):
        """Full refresh FROM SQLite (expensive). Only runs on user action."""
        if self._building:
            return
        self._building = True
        try:
            self._load_cache_from_db()
            self._render_from_cache()
        finally:
            self._building = False

    def refresh_light_from_db(self):
        """
        Light refresh FROM SQLite (cheap):
          - updates count + last_dt
          - DOES NOT recompute std-gap sampling (expensive)
          - recomputes stale level/tooltips using the handler (fast eval slice) per touched table
        """
        if self._building:
            return
        self._building = True
        try:
            tables_live = set(_list_user_tables(self.db_path))
            tables = [t for t in self._state.selected_tables if t in tables_live]
            if not tables:
                tables = list(sorted(tables_live))

            new_cache: Dict[str, Dict[str, Any]] = dict(self._stats_cache or {})

            with sqlite3.connect(self.db_path, timeout=10) as conn:
                for table in tables:
                    dt_col = _choose_dt_col(conn, table)
                    if not dt_col:
                        new_cache[table] = {"table": table, "count": 0, "last_dt": None, "dt_col": None}
                        continue

                    try:
                        df_basic = pd.read_sql_query(
                            f'SELECT COUNT(1) AS n, MAX("{dt_col}") AS mx FROM "{table}"',
                            conn,
                        )
                    except Exception:
                        df_basic = pd.DataFrame()

                    count = 0
                    last_dt: Optional[pd.Timestamp] = None
                    if not df_basic.empty:
                        try:
                            count = int(df_basic.loc[0, "n"] or 0)
                        except Exception:
                            count = 0
                        try:
                            mx_s = pd.Series([df_basic.loc[0, "mx"]])
                            mx = parse_series_to_local_naive(mx_s).dropna()
                            last_dt = mx.iloc[0] if not mx.empty else None
                        except Exception:
                            last_dt = None

                    prev = new_cache.get(table, {})
                    avail = self._availability_for(conn, table, dt_col, count, full=False)
                    new_cache[table] = {
                        "table": table,
                        "dt_col": dt_col,
                        "count": count,
                        "avail": avail,
                        "last_dt": last_dt,
                        "last_time_str": _fmt_dt(last_dt),
                        "first_time_str": prev.get("first_time_str", "—"),
                        "std_gap_str": prev.get("std_gap_str", "—"),
                        "std_gap_tip": prev.get("std_gap_tip", ""),
                        "since_last_level": prev.get("since_last_level", "unknown"),
                        "since_last_tip": prev.get("since_last_tip", ""),
                    }

            self._stats_cache = new_cache

            for table in tables:
                self._recompute_status_for_table_from_cache(table)

            self._render_from_cache()
        finally:
            self._building = False

    def refresh(self):
        """Compatibility method: re-render cached values (no DB)."""
        self._render_from_cache()

    def _load_cache_from_db(self):
        tables_live = set(_list_user_tables(self.db_path))
        tables = [t for t in self._state.selected_tables if t in tables_live]
        if not tables:
            tables = list(sorted(tables_live))

        new_cache: Dict[str, Dict[str, Any]] = {}

        try:
            with sqlite3.connect(self.db_path, timeout=10) as conn:
                for table in tables:
                    dt_col = _choose_dt_col(conn, table)
                    if not dt_col:
                        new_cache[table] = {"table": table, "count": 0, "last_dt": None, "dt_col": None}
                        continue

                    # cheap stats: COUNT + MAX(dt) + MIN(dt)
                    try:
                        df_basic = pd.read_sql_query(
                            f'SELECT COUNT(1) AS n, MAX("{dt_col}") AS mx, MIN("{dt_col}") AS mn FROM "{table}"',
                            conn,
                        )
                    except Exception:
                        df_basic = pd.DataFrame()

                    count = 0
                    last_dt: Optional[pd.Timestamp] = None
                    first_dt: Optional[pd.Timestamp] = None
                    if not df_basic.empty:
                        try:
                            count = int(df_basic.loc[0, "n"] or 0)
                        except Exception:
                            count = 0
                        try:
                            mx_s = pd.Series([df_basic.loc[0, "mx"]])
                            mx = parse_series_to_local_naive(mx_s).dropna()
                            last_dt = mx.iloc[0] if not mx.empty else None
                        except Exception:
                            last_dt = None
                        try:
                            mn_s = pd.Series([df_basic.loc[0, "mn"]])
                            mn = parse_series_to_local_naive(mn_s).dropna()
                            first_dt = mn.iloc[0] if not mn.empty else None
                        except Exception:
                            first_dt = None

                    # "Avg gap": mean of positive inter-message gaps (matches project tab calculation)
                    std_gap_str = "—"
                    std_gap_tip = ""
                    if count >= 2:
                        lim = int(self._state.sample_limit or 20000)
                        lim = max(2000, min(lim, 200000))
                        try:
                            df_ts = pd.read_sql_query(
                                f'SELECT "{dt_col}" AS t FROM "{table}" ORDER BY "{dt_col}" DESC LIMIT {lim}',
                                conn,
                            )
                        except Exception:
                            df_ts = pd.DataFrame()

                        if not df_ts.empty:
                            ts = parse_series_to_local_naive(df_ts["t"]).dropna()
                            if ts.shape[0] >= 2:
                                ts = ts.sort_values(kind="stable")
                                deltas = ts.diff().dropna()
                                if not deltas.empty:
                                    sec = deltas.dt.total_seconds().astype(float)
                                    sec = sec[sec > 0]
                                    if not sec.empty:
                                        avg_s = float(sec.mean())
                                        std_gap_str = _fmt_td(pd.Timedelta(seconds=avg_s))
                                        std_gap_tip = (
                                            f"Average gap (mean) from {int(sec.shape[0])} intervals."
                                        )

                    new_cache[table] = {
                        "table": table,
                        "dt_col": dt_col,
                        "count": count,
                        "avail": self._availability_for(conn, table, dt_col, count, full=True),
                        "last_dt": last_dt,
                        "last_time_str": _fmt_dt(last_dt),
                        "first_time_str": _fmt_dt(first_dt),
                        "std_gap_str": std_gap_str,
                        "std_gap_tip": std_gap_tip,
                    }

        except Exception:
            return

        self._stats_cache = new_cache

        for table in list(self._stats_cache.keys()):
            self._recompute_status_for_table_from_cache(table)

    # ---------------- data availability ----------------
    def _availability_for(self, conn: sqlite3.Connection, table: str, dt_col: str, count: int,
                          full: bool) -> Optional[_av.Availability]:
        """Availability since the first reading. Timestamps are cached; a light refresh only reads new rows."""
        ent = self._avail_ts.get(table)
        try:
            if full or not ent or ent.get("dt_col") != dt_col:
                ent = None
            else:
                new = [r[0] for r in conn.execute(
                    f'SELECT "{dt_col}" FROM "{table}" WHERE "{dt_col}" > ?', (ent["raw_max"],)).fetchall()]
                if ent["n"] + len(new) != count:
                    ent = None                      # rows changed some other way: read them all again
                elif new:
                    add = parse_series_to_local_naive(pd.Series(new)).dropna().to_numpy(dtype="datetime64[ns]")
                    ent["ts"] = np.sort(np.concatenate([ent["ts"], add]))
                    ent["raw_max"] = max([ent["raw_max"]] + [str(v) for v in new if v is not None])
                    ent["n"] += len(new)
            if ent is None:
                vals = [r[0] for r in conn.execute(f'SELECT "{dt_col}" FROM "{table}"').fetchall()]
                ts = parse_series_to_local_naive(pd.Series(vals)).dropna()
                strs = [str(v) for v in vals if v is not None]
                ent = {"dt_col": dt_col, "ts": np.sort(ts.to_numpy(dtype="datetime64[ns]")),
                       "raw_max": max(strs) if strs else "", "n": len(vals)}
            self._avail_ts[table] = ent
            key = (ent["n"], project_context.interval_override_min(table))
            if ent.get("iv_key") != key:           # re-detect the interval only when data / setting changed
                ent["iv"] = _av.interval_for(table, ent["ts"])
                ent["iv_key"] = key
            iv, src = ent["iv"]
            return _av.compute(ent["ts"], interval_s=iv, interval_source=src)
        except Exception:
            return None

    def _availability_series(self, table: str):
        """(sorted local timestamps, interval s, 'auto'|'set') for a table, from the cache (loaded if missing)."""
        ent = self._avail_ts.get(table)
        if not ent or ent.get("ts") is None:
            try:
                with sqlite3.connect(self.db_path, timeout=10) as conn:
                    dt_col = _choose_dt_col(conn, table)
                    if not dt_col:
                        return None, None, "auto"
                    count = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                    self._availability_for(conn, table, dt_col, count, full=True)
            except Exception:
                return None, None, "auto"
            ent = self._avail_ts.get(table)
            if not ent:
                return None, None, "auto"
        iv, src = _av.interval_for(table, ent["ts"])
        return ent["ts"], iv, src

    def _open_availability_view(self, table: str):
        """Daily availability chart (bars per day, thresholds, mean ± 1σ) for the chosen span."""
        try:
            from utils.availability_view import AvailabilityViewDialog
            dlg = AvailabilityViewDialog(table, lambda: self._availability_series(table),
                                         on_edit_interval=lambda: self._edit_expected_interval(table), parent=self)
        except Exception as e:
            QMessageBox.critical(self, "Availability", f"Could not open the availability chart:\n{e}")
            return
        dlg.exec()

    def _edit_expected_interval(self, table: str):
        from PyQt6.QtWidgets import QInputDialog
        ent = self._avail_ts.get(table) or {}
        auto = _av.infer_interval_s(ent.get("ts")) if ent.get("ts") is not None else None
        cur = project_context.interval_override_min(table) or 0
        minutes, ok = QInputDialog.getInt(
            self, "Expected data interval",
            f"{table}\n\nOne reading expected every … minutes\n"
            f"(0 = auto-detect from the data: currently {_av.fmt_interval(auto)}).\n\n"
            "Used for the availability % here, on the group pages and on the project page. "
            "Save the project to keep it.",
            int(cur), 0, 10080, 1)
        if not ok:
            return
        project_context.set_interval_override_min(table, minutes or None)
        row = self._stats_cache.get(table)
        if row is not None and ent.get("ts") is not None:
            iv, src = _av.interval_for(table, ent["ts"])
            row["avail"] = _av.compute(ent["ts"], interval_s=iv, interval_source=src)
        self._render_from_cache()

    def _recompute_status_for_table_from_cache(self, table: str):
        row = self._stats_cache.get(table)
        if not row:
            return

        spec = self._get_canonical_stale_spec(table)

        handler = REGISTRY.get("Stale")
        if not handler:
            row["since_last_level"] = "unknown"
            row["since_last_tip"] = "Stale handler not registered."
            return

        host = self._build_host_for_stale(table, for_viewer=False)
        if host is None:
            row["since_last_level"] = "unknown"
            row["since_last_tip"] = "Could not load host data."
            return

        try:
            res = handler.evaluate(spec, host)
            row["since_last_level"] = _status_to_level(res.get("status"))
            row["since_last_tip"] = str(res.get("summary") or "") or "Click to view chart and edit thresholds."
        except Exception:
            row["since_last_level"] = self._fallback_level_from_last_dt(table)
            row["since_last_tip"] = "Click to view chart and edit thresholds."

    def _fallback_level_from_last_dt(self, table: str) -> str:
        row = self._stats_cache.get(table) or {}
        last_dt = row.get("last_dt", None)
        if last_dt is None:
            return "unknown"

        now_local = pd.Timestamp.now(tz=local_zone()).tz_localize(None)
        since_s = float((now_local - last_dt).total_seconds())

        payload = self._state.stale_cfg_for(table)
        amb = int(payload.get("amber_min", payload.get("threshold_min", 30)) or 30)
        red = int(payload.get("red_min", max(amb * 2, 60)) or max(amb * 2, 60))
        if red < amb:
            red = amb

        if since_s >= float(red * 60):
            return "red"
        if since_s >= float(amb * 60):
            return "amber"
        return "green"

    def _update_badge(self, tables: List[str]) -> None:
        g = a = r = u = 0
        for t in tables:
            row = self._stats_cache.get(t, {})
            last_dt = row.get("last_dt")
            lvl = self._fallback_level_from_last_dt(t) if last_dt is not None else row.get("since_last_level", "unknown")
            lvl = str(lvl or "unknown").lower()
            if lvl == "green":
                g += 1
            elif lvl == "amber":
                a += 1
            elif lvl == "red":
                r += 1
            else:
                u += 1

        parts = []
        if r:
            parts.append(f"🔴 {r}")
        if a:
            parts.append(f"🟠 {a}")
        if g:
            parts.append(f"🟢 {g}")
        if u:
            parts.append(f"⚪ {u}")
        self.badge_lbl.setText(f"Status: {'  '.join(parts) if parts else '—'}")

    def _header_names(self) -> List[str]:
        """Return logical column names (stored in UserRole, fallback to text)."""
        result = []
        for i in range(self.table.columnCount()):
            hi = self.table.horizontalHeaderItem(i)
            if hi is None:
                result.append("")
                continue
            logical = hi.data(Qt.ItemDataRole.UserRole)
            result.append(str(logical) if logical else hi.text())
        return result

    def _apply_since_delegate(self, cols: List[str]):
        """
        Important: set the delegate AFTER columns exist (and after re-render),
        otherwise Qt may ignore it for new models/headers.
        """
        if "Since last" in cols:
            since_col = cols.index("Since last")
            self.table.setItemDelegateForColumn(since_col, SinceLastDelegate(self.table))
        if "Alerts" in cols:
            alerts_col = cols.index("Alerts")
            self.table.setItemDelegateForColumn(alerts_col, AlertsDelegate(self.table))
        if "Battery" in cols:
            batt_col = cols.index("Battery")
            self.table.setItemDelegateForColumn(batt_col, BatteryDelegate(self.table))
        if "Location" in cols:
            self.table.setItemDelegateForColumn(cols.index("Location"), LocationDelegate(self.table))
        if "Availability" in cols:
            self.table.setItemDelegateForColumn(cols.index("Availability"), AvailabilityDelegate(self.table))

    def _render_from_cache(self):
        tables_live = set(_list_user_tables(self.db_path))
        tables = [t for t in self._state.selected_tables if t in tables_live]
        if not tables:
            tables = list(sorted(tables_live))

        self._update_badge(tables)

        cols = list(self._state.columns)
        group_of = {t: g for g, ts in project_context.table_groups(sorted(tables_live)).items() for t in ts}
        if "Group" in cols:
            order = {t: i for i, t in enumerate(tables)}
            tables = sorted(tables, key=lambda t: (group_of.get(t, "").lower(), order[t]))

        self.table.clear()
        self.table.setColumnCount(len(cols))
        self.table.setRowCount(len(tables))

        tips = {
            "Project":    "Parent folder + buoy folder (hover a cell for the full table name).",
            "Group":      "Folder group (the Outlook folder above the buoy's folder). Change with Groups… "
                          "on the Projects list.",
            "Availability": "Readings received / expected since parsing began (first reading to now). "
                            "Click to view daily availability (variation over 7 d … All) and set the "
                            "expected interval (auto-detected by default).",
            "Count":      "Total number of rows in the table.",
            "Since last": "Time since the most recent datapoint  ·  average gap. Click to view chart and edit thresholds.",
            "Alerts":     "Alert status per type. Click to manage alerts for this table.",
            "Battery":    "Latest voltage for each battery sensor. Click a value to open its battery chart.",
            "Location":   "Distance of the latest position from the watch circle (or the latest position when no "
                          "circle is set). Click to see the map and set the watch circle.",
            "Last DP":    "Timestamp of the most recent datapoint (from last Refresh).",
            "First DP":   "Timestamp of the earliest datapoint in the table.",
        }
        for i, name in enumerate(cols):
            icon = _COL_ICONS.get(name, "")
            display = f"{icon} {name}" if icon else name
            hi = QTableWidgetItem(display)
            hi.setData(Qt.ItemDataRole.UserRole, name)   # logical name for comparisons
            hi.setToolTip(tips.get(name, name))
            self.table.setHorizontalHeaderItem(i, hi)

        # ✅ Make sure the Since last delegate is active
        self._apply_since_delegate(cols)

        now_local = pd.Timestamp.now(tz=local_zone()).tz_localize(None)
        short = project_context.short_names(tables)

        for r, table_name in enumerate(tables):
            row = self._stats_cache.get(table_name, {"table": table_name})
            last_dt = row.get("last_dt", None)
            since_td = (now_local - last_dt) if last_dt is not None else None
            since_last_str = _fmt_td(since_td)

            since_last_level = self._fallback_level_from_last_dt(table_name) if last_dt is not None else "unknown"
            since_last_tip = row.get("since_last_tip", "") or ""

            for c, colname in enumerate(cols):
                if colname == "Project":
                    it = QTableWidgetItem(short.get(table_name, table_name))
                    it.setData(Qt.ItemDataRole.UserRole, table_name)      # the real table name (lookups use this)
                    it.setToolTip(table_name)
                    self.table.setItem(r, c, it)

                elif colname == "Count":
                    self.table.setItem(r, c, QTableWidgetItem(str(row.get("count", "—"))))

                elif colname == "Group":
                    self.table.setItem(r, c, QTableWidgetItem(group_of.get(table_name, "—")))

                elif colname == "Availability":
                    a = row.get("avail")
                    it = QTableWidgetItem(a.text() if a else "—")
                    if a:
                        it.setData(ROLE_AVAIL_LEVEL, _av.level_for_pct(a.pct))
                        it.setToolTip(a.tooltip() + "\nGreen >= 85 %, amber >= 75 %, red below."
                                      "\nClick to set the expected interval.")
                    else:
                        it.setToolTip("Not enough data to work out the expected interval. Click to set it.")
                    it.setTextAlignment(int(Qt.AlignmentFlag.AlignCenter))
                    self.table.setItem(r, c, it)

                elif colname == "Since last":
                    # Combined: "2h 30m  ·  avg 45m"
                    avg_str = row.get("std_gap_str", "—")
                    combined = f"{since_last_str}  ·  {avg_str}"
                    it = QTableWidgetItem(combined)
                    it.setData(ROLE_SINCE_LEVEL, str(since_last_level))
                    tip = since_last_tip
                    if row.get("std_gap_tip"):
                        tip = f"{tip}\n{row['std_gap_tip']}" if tip else row["std_gap_tip"]
                    it.setToolTip(tip)
                    self.table.setItem(r, c, it)

                elif colname == "Alerts":
                    badges = self._load_alerts_status(table_name)
                    it = QTableWidgetItem("")
                    it.setData(ROLE_ALERTS, badges)
                    tip_parts = []
                    for ch, lvl, en, *rest in badges:
                        name = rest[0] if rest else ""
                        obs  = rest[1] if len(rest) > 1 else ""
                        label = name or ch
                        tip = f"{label}: {'ON' if en else 'off'} ({lvl})"
                        if obs:
                            tip += f"  —  Latest: {obs}"
                        tip_parts.append(tip)
                    it.setToolTip("\n".join(tip_parts) if tip_parts else "No alerts configured. Click to add.")
                    self.table.setItem(r, c, it)

                elif colname == "Battery":
                    batt_badges = self._load_battery_values(table_name)
                    it = QTableWidgetItem("")
                    it.setData(ROLE_BATTERY, batt_badges)
                    tip_parts = []
                    for val, lvl, en, *rest in batt_badges:
                        note = rest[0] if rest else None
                        if note:
                            tip_parts.append(f"{val}  —  {note}")
                        else:
                            tip_parts.append(f"{val} ({'ON' if en else 'off'}, {lvl})")
                    it.setToolTip("  |  ".join(tip_parts) if tip_parts else "No Threshold alerts configured. Click to add.")
                    self.table.setItem(r, c, it)

                elif colname == "Location":
                    self.table.setItem(r, c, self._location_cell(table_name))

                elif colname == "Last DP":
                    it = QTableWidgetItem(row.get("last_time_str", "—"))
                    it.setToolTip("Most recent datapoint timestamp.")
                    self.table.setItem(r, c, it)

                elif colname == "First DP":
                    it = QTableWidgetItem(row.get("first_time_str", "—"))
                    it.setToolTip("Earliest datapoint timestamp in this table.")
                    self.table.setItem(r, c, it)

                else:
                    self.table.setItem(r, c, QTableWidgetItem("—"))

        self.table.resizeColumnsToContents()
        if "Project" in cols:                       # a little slack: the QSS font can be wider
            pc_i = cols.index("Project")
            self.table.setColumnWidth(pc_i, self.table.columnWidth(pc_i) + 14)
        self.table.horizontalHeader().setStretchLastSection(True)

        # Force a repaint so the delegate kicks in immediately
        self.table.viewport().update()
        self._update_group_map()

    # ------------------------------------------------------------------ group map
    def _update_group_map(self, force_positions: bool = False):
        """Markers per folder group: median of the projects' latest GPS fixes (re-read at most every
        5 min), colour = worst of the projects' 'Since last' and availability levels."""
        m = getattr(self, "group_map", None)
        if m is None:
            return
        try:
            import time as _time
            from utils.groups_map import worst
            from utils.location_view import last_fix
            tables = sorted(self._stats_cache.keys())
            if force_positions or _time.time() - getattr(self, "_map_fix_t", 0) > 300 \
                    or set(tables) - set(getattr(self, "_map_fix", {})):
                with sqlite3.connect(self.db_path, timeout=5) as conn:
                    dts = {t: _choose_dt_col(conn, t) for t in tables}
                self._map_fix = {t: last_fix(self.db_path, t, dts[t]) for t in tables}
                self._map_fix_t = _time.time()
            out = []
            for g, members in project_context.table_groups(tables).items():
                pts = [self._map_fix.get(t) for t in members if self._map_fix.get(t)]
                if not pts:
                    continue
                lines, levels = [], []
                for t in members:
                    row = self._stats_cache.get(t) or {}
                    a = row.get("avail")
                    sl = row.get("since_last_level", "unknown")
                    al = _av.level_for_pct(a.pct) if a else "unknown"
                    levels += [sl, al]
                    lines.append(f"  {t.split('_')[-1]}: last data {row.get('last_time_str', '—')}, "
                                 f"availability {a.text() if a else '—'}")
                lvl = worst(levels)
                out.append({"name": g, "lat": float(np.median([p[0] for p in pts])),
                            "lon": float(np.median([p[1] for p in pts])), "level": lvl,
                            "tip": f"{g} — {len(members)} project{'s' if len(members) != 1 else ''} "
                                   f"({len(pts)} with GPS)\n" + "\n".join(lines) + "\nClick to open the group."})
            m.set_groups(out)
        except Exception as e:
            print(f"[SummaryPage] group map: {e!r}")

    def _tick_since_last_only(self):
        """Update only the Since last cell display + colour, without DB reads."""
        if self.table.rowCount() <= 0:
            return

        headers = self._header_names()
        if "Since last" not in headers or "Project" not in headers:
            return

        col_since = headers.index("Since last")
        col_proj = headers.index("Project")

        now_local = pd.Timestamp.now(tz=local_zone()).tz_localize(None)

        for r in range(self.table.rowCount()):
            it_proj = self.table.item(r, col_proj)
            if not it_proj:
                continue
            table = str(it_proj.data(Qt.ItemDataRole.UserRole) or it_proj.text())
            row = self._stats_cache.get(table)
            if not row:
                continue

            last_dt = row.get("last_dt", None)
            if last_dt is None:
                continue

            since_td = now_local - last_dt
            since_str = _fmt_td(since_td)
            level = self._fallback_level_from_last_dt(table)
            avg_str = row.get("std_gap_str", "—")
            combined = f"{since_str}  ·  {avg_str}"

            it_since = self.table.item(r, col_since)
            if not it_since:
                it_since = QTableWidgetItem()
                self.table.setItem(r, col_since, it_since)

            it_since.setText(combined)
            it_since.setData(ROLE_SINCE_LEVEL, str(level))

        # repaint only once at end
        self.table.viewport().update()

    # ---------------- alerts status helpers ----------------

    # Maps AlertSpec kind → badge character
    _KIND_TO_CHAR = {"Stale": "S", "Threshold": "T", "MissingData": "M", "Distance": "D"}

    @staticmethod
    def _spec_is_battery(spec) -> bool:
        """Return True if this alert spec should be treated as a battery alert.

        An alert is considered a battery alert if:
          - its payload has ``is_battery=True`` (manually set by the user), OR
          - it is a Threshold alert whose monitored column name matches the
            battery/voltage pattern defined in ``is_battery_column``.
        """
        if spec.kind != "Threshold":
            return False
        p = spec.payload or {}
        if p.get("is_battery", False):
            return True
        return is_battery_column(str(p.get("column", "")))

    def _load_alerts_status(self, table: str) -> List[tuple]:
        """
        Return [(kind_char, level, enabled, spec_name, observed_str), ...] for all saved
        alert specs for *table*. Reads persisted last-status from the state DB (no evaluation).
        """
        try:
            specs = load_specs(self.db_path, table)
        except Exception:
            specs = []

        result = []
        for spec in specs:
            # Battery threshold alerts belong in the Battery column, the watch circle in Location
            if self._spec_is_battery(spec) or is_location_spec(spec) or \
                    (spec.kind == "Distance" and "Location" in (self._state.columns or [])):
                continue
            kind_char  = self._KIND_TO_CHAR.get(spec.kind, spec.kind[:1].upper())
            spec_name  = str(spec.name or spec.kind)
            enabled    = bool(getattr(spec, "enabled", True))
            if not enabled:
                result.append((kind_char, "off", False, spec_name, ""))
                continue
            # Read last persisted status and observed value from state DB
            try:
                raw = read_last_status(self.db_path, table, str(spec.id))
            except Exception:
                raw = None
            level = _status_to_level(raw) if raw else "unknown"
            try:
                obs_val = read_last_observed(self.db_path, table, str(spec.id))
                observed_str = f"{obs_val:.4g}" if obs_val is not None else ""
            except Exception:
                observed_str = ""
            result.append((kind_char, level, True, spec_name, observed_str))

        return result

    @staticmethod
    def _inline_battery_level(v: float, payload: dict) -> str:
        """Evaluate green/amber/red directly from a raw value using spec thresholds.

        Used when a spec exists but has not yet been evaluated by the background
        runner (read_last_status returns None on first load).
        """
        mode = str(payload.get("mode", "less"))
        try:
            red   = float(payload.get("red",   11.0))
            amber = float(payload.get("amber", 11.8))
        except (TypeError, ValueError):
            return "unknown"
        if mode == "greater":
            if v >= red:   return "red"
            if v >= amber: return "amber"
            return "green"
        else:  # "less" — lower voltage is worse
            if v <= red:   return "red"
            if v <= amber: return "amber"
            return "green"

    def _load_battery_values(self, table: str) -> List[tuple]:
        """
        Return [(value_str, level, enabled, na_reason), ...] for the Battery column.
        na_reason is None for valid readings, or a short explanation string when N/A.

        Any battery/voltage column found in the DB that does not yet have a
        ThresholdAlertSpec is automatically registered with sensible 12 V
        defaults (mode=less, red≤11.0 V, amber≤11.8 V).  This means:
          • The pill shows a real green/amber/red colour immediately.
          • The spec appears in the Alerts panel so the user can tune it.
          • All pills consistently show "ColumnName: X.XV".
        """
        try:
            specs = load_specs(self.db_path, table)
        except Exception:
            specs = []

        battery_specs = [s for s in specs if self._spec_is_battery(s)]
        alerted_cols  = {str(s.payload.get("column", "")) for s in battery_specs}

        # Read the set of battery columns the user has deliberately removed so
        # we do not recreate them on every refresh.
        dismissed_cols: set = set()
        try:
            raw_settings = read_current_settings(self.db_path, table)
            if raw_settings:
                import json as _json
                saved = _json.loads(raw_settings) if isinstance(raw_settings, str) else raw_settings
                dismissed = saved.get("dismissed_battery_cols", [])
                if isinstance(dismissed, list):
                    dismissed_cols = set(dismissed)
        except Exception:
            pass

        needs_save = False
        result = []
        try:
            with sqlite3.connect(self.db_path, timeout=5) as conn:
                dt_col     = _choose_dt_col(conn, table)
                order_expr = f'"{dt_col}"' if dt_col else "rowid"

                # ── Auto-register any unconfigured battery columns ─────────────
                all_cols  = _table_columns(conn, table)
                auto_cols = sorted(
                    c for c in all_cols
                    if is_battery_column(c) and c not in alerted_cols and c not in dismissed_cols
                )
                for col in auto_cols:
                    new_spec = AlertSpec(
                        id=str(_uuid.uuid4()),
                        kind="Threshold",
                        name=f"Battery \u2014 {col}",
                        enabled=True,
                        recipients=[],
                        payload={
                            "column": col,
                            "mode": "less",      # lower voltage = worse
                            "red":   11.0,
                            "amber": 11.8,
                            "green": 12.5,
                            "scope": "most_recent",
                            "is_battery": True,
                            "interval_min": 15,
                            "email_cooldown_min": 240,
                            "email_on_escalation": False,
                            "email_on_recovery": False,
                            "recipients": [],
                        },
                    )
                    specs.append(new_spec)
                    battery_specs.append(new_spec)
                    alerted_cols.add(col)
                    needs_save = True

                # ── Build pills for every battery spec ─────────────────────────
                for spec in battery_specs:
                    enabled = bool(getattr(spec, "enabled", True))
                    p       = spec.payload or {}
                    val_col = str(p.get("column", "") or "")

                    raw_val   = None
                    na_reason = None
                    value_str = f"{val_col}: N/A" if val_col else "N/A"
                    if not val_col:
                        na_reason = "No column configured for this alert"
                    else:
                        try:
                            row = conn.execute(
                                f'SELECT "{val_col}" FROM "{table}" '
                                f'WHERE "{val_col}" IS NOT NULL '
                                f'ORDER BY {order_expr} DESC LIMIT 1'
                            ).fetchone()
                            if row is None:
                                na_reason = "No readings found for this sensor"
                            else:
                                try:
                                    raw_val   = float(row[0])
                                    value_str = f"{val_col}: {raw_val:.1f}V"
                                except Exception:
                                    value_str = f"{val_col}: {str(row[0])[:6]}"
                        except Exception:
                            na_reason = "Could not read from database"

                    if not enabled:
                        level = "off"
                    else:
                        try:
                            raw = read_last_status(self.db_path, table, str(spec.id))
                        except Exception:
                            raw = None
                        if raw:
                            level = _status_to_level(raw)
                        elif raw_val is not None:
                            # Spec exists but hasn't been evaluated yet — compute inline
                            level = self._inline_battery_level(raw_val, p)
                        else:
                            level = "unknown"

                    result.append((value_str, level, enabled, na_reason, str(spec.id)))

        except Exception:
            pass

        # Persist any newly auto-registered specs
        if needs_save:
            try:
                save_specs(self.db_path, table, specs)
            except Exception:
                pass

        return result

    def _refresh_alerts_cell_for_table(self, table: str):
        """Update the Alerts and Battery cells for *table* after dialog closes (no full re-render)."""
        headers = self._header_names()
        if "Project" not in headers:
            return
        col_proj = headers.index("Project")
        col_alerts = headers.index("Alerts") if "Alerts" in headers else -1
        col_batt   = headers.index("Battery") if "Battery" in headers else -1
        col_loc    = headers.index("Location") if "Location" in headers else -1

        for r in range(self.table.rowCount()):
            it_proj = self.table.item(r, col_proj)
            if not it_proj:
                continue
            row_table = str(it_proj.data(Qt.ItemDataRole.UserRole) or it_proj.text())
            if row_table != table:
                continue

            if col_alerts >= 0:
                badges = self._load_alerts_status(table)
                it = self.table.item(r, col_alerts)
                if it is None:
                    it = QTableWidgetItem("")
                    self.table.setItem(r, col_alerts, it)
                it.setData(ROLE_ALERTS, badges)
                tip_parts = []
                for ch, lvl, en, *rest in badges:
                    name = rest[0] if rest else ""
                    obs  = rest[1] if len(rest) > 1 else ""
                    label = name or ch
                    tip = f"{label}: {'ON' if en else 'off'} ({lvl})"
                    if obs:
                        tip += f"  —  Latest: {obs}"
                    tip_parts.append(tip)
                it.setToolTip("\n".join(tip_parts) if tip_parts else "No alerts configured.")

            if col_batt >= 0:
                batt_badges = self._load_battery_values(table)
                it = self.table.item(r, col_batt)
                if it is None:
                    it = QTableWidgetItem("")
                    self.table.setItem(r, col_batt, it)
                it.setData(ROLE_BATTERY, batt_badges)
                tip_parts = []
                for v, lvl, en, *rest in batt_badges:
                    note = rest[0] if rest else None
                    if note:
                        tip_parts.append(f"{v}  —  {note}")
                    else:
                        tip_parts.append(f"{v} ({'ON' if en else 'off'}, {lvl})")
                it.setToolTip("  |  ".join(tip_parts) if tip_parts else "No Threshold alerts configured.")

            if col_loc >= 0:
                self.table.setItem(r, col_loc, self._location_cell(table))

            break
        self.table.viewport().update()

    # ---------------- host builder for stale viewer/editor ----------------

    def _build_host_for_stale(self, table: str, *, for_viewer: bool = True) -> Optional[_LiteHost]:
        """
        Build a Host-like object for the Stale viewer/editor.

        - for_viewer=True loads up to sample_limit rows (chronological) for charting.
        - for_viewer=False loads a smaller slice (fast eval path).
        """
        try:
            with sqlite3.connect(self.db_path, timeout=10) as conn:
                dt_col = _choose_dt_col(conn, table)
                if not dt_col:
                    return None

                lim = int(self._state.sample_limit or 20000) if for_viewer else 5000
                lim = max(2000, min(lim, 200000))

                q = f'SELECT "{dt_col}" FROM "{table}" ORDER BY "{dt_col}" DESC LIMIT {lim}'
                df = pd.read_sql_query(q, conn)

                if df.empty:
                    return _LiteHost(self.db_path, table, df, dt_col)

                df = df.iloc[::-1].reset_index(drop=True)  # chronological
                df[dt_col] = parse_series_to_local_naive(df[dt_col])
                return _LiteHost(self.db_path, table, df, dt_col)
        except Exception:
            return None

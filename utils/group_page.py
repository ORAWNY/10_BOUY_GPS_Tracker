"""
utils/group_page.py
===================
One page per folder group (e.g. SEAI, Magnora, OceanWinds_B3) plus an "All projects"
page. Everything on it is built automatically from the group's projects (SQLite
tables), so voltages, availability and positions can be compared across buoys:

- **Members table**: last data, time since, availability % for the chosen period and
  since parsing began, expected interval, latest battery voltages, latest position.
- **Battery voltages**: every battery/voltage column of every project on one time axis
  (or one panel per project).
- **Data availability**: % per project for the period + a daily heat-strip.
- **Positions**: GPS tracks for the period, latest fix marked.
- **Compare**: pick any numeric columns from ANY project (not only this group) and
  plot them together.
- **Export data…**: the group's data for the period as one combined CSV, a
  time-aligned CSV, one CSV per project, or an Excel workbook.

Data are read only when the page is shown (and on Refresh), so the parser's
3-minute refresh does not pay for groups nobody is looking at.
"""
from __future__ import annotations

import os
import sqlite3
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import matplotlib.dates as mdates
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.backends.backend_qtagg import NavigationToolbar2QT as NavigationToolbar
from matplotlib.figure import Figure

from PyQt6.QtCore import Qt, QDateTime, QTimer
from PyQt6.QtGui import QColor, QBrush
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QComboBox, QDateTimeEdit,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView, QTabWidget, QCheckBox,
    QTreeWidget, QTreeWidgetItem, QLineEdit, QSplitter, QDialog, QDialogButtonBox, QFormLayout,
    QScrollArea, QFrame, QToolButton,
    QListWidget, QListWidgetItem, QRadioButton, QButtonGroup, QSpinBox, QFileDialog, QMessageBox,
    QGroupBox, QApplication,
)

from utils import availability as av
from utils import project_context
from utils.charts.base import alert_chart_colors
from utils.constants import SENTINEL_VALUES, find_latlon_columns, is_battery_column, is_project_table
from utils.geo_utils import clean_latlon
from utils.time_settings import local_zone, parse_series_to_local_naive

META_COLS = {"id", "subject", "sender", "received_time", "__dt_iso"}
RANGES = [("24 hours", pd.Timedelta(hours=24)), ("7 days", pd.Timedelta(days=7)),
          ("30 days", pd.Timedelta(days=30)), ("90 days", pd.Timedelta(days=90)),
          ("Since parsing began", None), ("Custom", None)]
LEVEL_CSS = {"green": "#2f9e44", "amber": "#f59f00", "red": "#e03131", "unknown": "#868e96"}


# ====================================================================== data
def _connect_ro(db_path: str) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{os.path.abspath(db_path)}?mode=ro", uri=True, timeout=10)


def list_tables(db_path: str) -> List[str]:
    try:
        with _connect_ro(db_path) as c:
            rows = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                             "ORDER BY name").fetchall()
        return [r[0] for r in rows if is_project_table(r[0])]
    except Exception:
        return []


def table_columns(conn: sqlite3.Connection, table: str) -> List[str]:
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]


def _numeric(s: pd.Series) -> pd.Series:
    if s.dtype == object:
        s = s.astype(str).str.strip().replace({"": None, "None": None, "nan": None})
    n = pd.to_numeric(s, errors="coerce")
    return n.mask(n.isin(SENTINEL_VALUES))


def numeric_columns(conn: sqlite3.Connection, table: str, sample: int = 200) -> List[str]:
    """Columns (not metadata) where most of the newest *sample* values are numbers."""
    cols = [c for c in table_columns(conn, table) if c.lower() not in META_COLS]
    if not cols:
        return []
    try:
        df = pd.read_sql_query(f'SELECT * FROM "{table}" ORDER BY rowid DESC LIMIT {int(sample)}', conn)
    except Exception:
        return []
    out = []
    for c in cols:
        if c not in df.columns:
            continue
        s = df[c].astype(str).str.strip()
        s = s[(s != "") & (s.str.lower() != "none")]
        if s.empty:
            continue
        if pd.to_numeric(s, errors="coerce").notna().mean() >= 0.8:
            out.append(c)
    return out


class TableData:
    """One project's readings: parsed time + numeric battery columns + cleaned lat/lon."""

    def __init__(self, table: str):
        self.table = table
        self.time_col: Optional[str] = None
        self.times = pd.Series(dtype="datetime64[ns]")     # all readings (for availability)
        self.frame = pd.DataFrame()                       # time + battery + lat/lon, numeric
        self.battery_cols: List[str] = []
        self.has_position = False

    @classmethod
    def load(cls, conn: sqlite3.Connection, table: str) -> "TableData":
        td = cls(table)
        cols = table_columns(conn, table)
        td.time_col = project_context.choose_time_column(cols)
        if not td.time_col:
            return td
        td.battery_cols = [c for c in cols if is_battery_column(c) and c.lower() not in META_COLS]
        ll = find_latlon_columns(cols)
        want = [td.time_col] + td.battery_cols + (list(ll) if ll else [])
        sel = ", ".join(f'"{c}"' for c in dict.fromkeys(want))
        raw = pd.read_sql_query(f'SELECT {sel} FROM "{table}"', conn)
        t = parse_series_to_local_naive(raw[td.time_col])
        frame = pd.DataFrame({"time": t})
        for c in td.battery_cols:
            frame[c] = _numeric(raw[c]).where(lambda v: (v > 0) & (v < 100))
        if ll:
            lat, lon = clean_latlon(raw[ll[0]], raw[ll[1]])
            frame["lat"] = lat.values
            frame["lon"] = lon.values
            td.has_position = bool(frame[["lat", "lon"]].dropna().shape[0])
        frame = frame.dropna(subset=["time"]).sort_values("time", kind="stable").reset_index(drop=True)
        td.frame = frame
        td.times = frame["time"]
        return td

    def window(self, start, end) -> pd.DataFrame:
        if self.frame.empty:
            return self.frame
        m = pd.Series(True, index=self.frame.index)
        if start is not None:
            m &= self.frame["time"] >= start
        if end is not None:
            m &= self.frame["time"] <= end
        return self.frame.loc[m]


def short_name(table: str, group: str) -> str:
    """'Inbox_Logger_Data_SEAI_L1' in group 'SEAI' -> 'L1'."""
    key = str(group).replace(" > ", "_").replace(" ", "_")
    i = table.lower().rfind(key.lower() + "_") if key and group != project_context.ALL_GROUP else -1
    if i >= 0:
        rest = table[i + len(key) + 1:]
        return rest or table
    return table.replace("Inbox_Logger_Data_", "").replace("Inbox_", "")


# ====================================================================== chart helpers
def _theme(fig, axes):
    c = alert_chart_colors()
    fig.set_facecolor(c["fig_bg"])
    for ax in axes:
        ax.set_facecolor(c["ax_bg"])
        for sp in ax.spines.values():
            sp.set_color(c["spine"])
        ax.tick_params(colors=c["tick"], labelsize=8)
        ax.grid(True, color=c["grid"], lw=0.5)
        ax.yaxis.label.set_color(c["label"])
        ax.xaxis.label.set_color(c["label"])
        ax.title.set_color(c["title"])
    return c


def _legend(ax, c, **kw):
    if not ax.get_legend_handles_labels()[0]:
        return
    leg = ax.legend(fontsize=7, framealpha=0.85, **kw)
    leg.get_frame().set_facecolor(c["legend_bg"])
    leg.get_frame().set_edgecolor(c["legend_edge"])
    for t in leg.get_texts():
        t.set_color(c["label"])


def _date_axis(ax):
    loc = mdates.AutoDateLocator()
    ax.xaxis.set_major_locator(loc)
    ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(loc))


def _empty(ax, c, text):
    ax.text(0.5, 0.5, text, ha="center", va="center", color=c["tick"], transform=ax.transAxes)


class ChartPanel(QWidget):
    """Figure + matplotlib toolbar (zoom / pan / save image), in a scroll area: a chart with many
    projects gets taller instead of squashing them (set_content_height), and "⛶ Full size" shows
    it in a maximised window."""

    def __init__(self, parent=None, height: float = 4.0):
        super().__init__(parent)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._body = QWidget(self)
        bl = QVBoxLayout(self._body)
        bl.setContentsMargins(0, 0, 0, 0)
        self.fig = Figure(figsize=(9, height), tight_layout=True)
        self.canvas = FigureCanvas(self.fig)
        self.toolbar = NavigationToolbar(self.canvas, self._body)
        self.toolbar.addSeparator()
        self.btn_full = QToolButton(self.toolbar)
        self.btn_full.setText("⛶ Full size")
        self.btn_full.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_full.setToolTip("Show this chart in a full-size window (Esc or close to return)")
        self.btn_full.clicked.connect(self.toggle_full_size)
        self.toolbar.addWidget(self.btn_full)
        self.scroll = QScrollArea(self._body)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.canvas)
        bl.addWidget(self.toolbar)
        bl.addWidget(self.scroll, 1)
        self._lay.addWidget(self._body)
        self._full: Optional[QDialog] = None

    def set_content_height(self, px: int = 0) -> None:
        """Minimum chart height in pixels (0 = fit the panel). Taller than the panel -> it scrolls."""
        self.canvas.setMinimumHeight(max(0, int(px)))

    def toggle_full_size(self):
        if self._full is not None:
            self._full.close()
            return
        dlg = QDialog(self.window())
        dlg.setWindowTitle(self.fig._suptitle.get_text() if getattr(self.fig, "_suptitle", None) else "Chart")
        dl = QVBoxLayout(dlg)
        dl.setContentsMargins(6, 6, 6, 6)
        self._lay.removeWidget(self._body)
        dl.addWidget(self._body)
        self.btn_full.setText("✕ Close full size")
        self._full = dlg

        def back(*_a):
            dl.removeWidget(self._body)
            self._body.setParent(self)
            self._lay.addWidget(self._body)
            self._body.show()
            self.btn_full.setText("⛶ Full size")
            self._full = None
            self.draw()

        dlg.finished.connect(back)
        dlg.showMaximized()
        self.draw()

    def draw(self):
        try:
            self.fig.tight_layout()
        except Exception:
            pass
        self.canvas.draw_idle()


# ====================================================================== page
class GroupPage(QWidget):
    """Summary + combined charts for one folder group (or all projects)."""

    def __init__(self, db_path: str, group: str, tables: Sequence[str],
                 auto_build: Optional[Callable[[List[str]], Tuple[int, int]]] = None,
                 open_project: Optional[Callable[[str], None]] = None, parent=None):
        super().__init__(parent)
        self.db_path = db_path
        self.group = group
        self.tables: List[str] = list(tables)
        self._auto_build = auto_build
        self._open_project = open_project
        self._data: Dict[str, TableData] = {}
        self._dirty = True
        self._compare_cols: Dict[str, List[str]] = {}

        st = project_context.page_state(group)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        # ---- header
        top = QHBoxLayout()
        n = len(self.tables)
        self.lbl_title = QLabel(f"<b style='font-size:14px'>{group}</b>  ·  {n} project{'s' if n != 1 else ''}")
        top.addWidget(self.lbl_title)
        top.addStretch(1)
        per = QHBoxLayout()          # second row: period (keeps the buttons readable on narrow screens)
        per.addWidget(QLabel("Period:"))
        self.cb_range = QComboBox()
        self.cb_range.addItems([r[0] for r in RANGES])
        self.cb_range.setCurrentText(st.get("range", "7 days"))
        per.addWidget(self.cb_range)
        self.dt_from = QDateTimeEdit()
        self.dt_to = QDateTimeEdit()
        for w in (self.dt_from, self.dt_to):
            w.setCalendarPopup(True)
            w.setDisplayFormat("yyyy-MM-dd HH:mm")
        now = QDateTime.currentDateTime()
        self.dt_to.setDateTime(now)
        self.dt_from.setDateTime(now.addDays(-7))
        if st.get("custom_from"):
            self.dt_from.setDateTime(QDateTime.fromString(st["custom_from"], "yyyy-MM-dd HH:mm"))
        if st.get("custom_to"):
            self.dt_to.setDateTime(QDateTime.fromString(st["custom_to"], "yyyy-MM-dd HH:mm"))
        per.addWidget(self.dt_from)
        per.addWidget(QLabel("→"))
        per.addWidget(self.dt_to)
        per.addStretch(1)
        self.btn_refresh = QPushButton("⟳ Refresh")
        self.btn_refresh.setToolTip("Re-read this group's data from the database")
        top.addWidget(self.btn_refresh)
        self.btn_auto = QPushButton("Auto-build project charts")
        self.btn_auto.setToolTip("Add battery, availability and position charts to the 'Project overview' of each "
                                 "project in this group whose overview is still empty.")
        self.btn_auto.setEnabled(auto_build is not None)
        top.addWidget(self.btn_auto)
        self.btn_export = QPushButton("Export data…")
        top.addWidget(self.btn_export)
        root.addLayout(top)
        root.addLayout(per)

        split = QSplitter(Qt.Orientation.Vertical, self)
        root.addWidget(split, 1)

        # ---- members table
        self.table = QTableWidget(0, 0, self)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.cellDoubleClicked.connect(self._on_member_double_clicked)
        self.table.setToolTip("Double-click a project to open its page.")
        split.addWidget(self.table)

        # ---- charts
        self.tabs = QTabWidget(self)
        split.addWidget(self.tabs)
        split.setSizes([200, 520])

        # Battery
        bw = QWidget()
        bl = QVBoxLayout(bw)
        bl.setContentsMargins(0, 4, 0, 0)
        brow = QHBoxLayout()
        self.chk_batt_panels = QCheckBox("One panel per project")
        self.chk_batt_panels.setChecked(bool(st.get("battery_panels", False)))
        self.cb_batt_cols = QComboBox()
        self.cb_batt_cols.addItems(["All battery / voltage columns", "First battery column of each project"])
        self.cb_batt_cols.setCurrentIndex(int(st.get("battery_cols", 0)))
        brow.addWidget(self.cb_batt_cols)
        brow.addWidget(self.chk_batt_panels)
        brow.addStretch(1)
        bl.addLayout(brow)
        self.batt_panel = ChartPanel(bw)
        bl.addWidget(self.batt_panel, 1)
        self.tabs.addTab(bw, "⚡ Battery voltages")

        # Availability
        self.avail_panel = ChartPanel(self, height=5.0)
        self.tabs.addTab(self.avail_panel, "📶 Data availability")

        # Positions
        pw = QWidget()
        pl = QVBoxLayout(pw)
        pl.setContentsMargins(0, 4, 0, 0)
        prow = QHBoxLayout()
        self.chk_tracks = QCheckBox("Show tracks (all positions in the period)")
        self.chk_tracks.setChecked(bool(st.get("tracks", True)))
        prow.addWidget(self.chk_tracks)
        prow.addStretch(1)
        pl.addLayout(prow)
        self.pos_panel = ChartPanel(pw, height=5.0)
        pl.addWidget(self.pos_panel, 1)
        self.tabs.addTab(pw, "📍 Positions")

        # Compare
        cw = QWidget()
        cl = QHBoxLayout(cw)
        cl.setContentsMargins(0, 4, 0, 0)
        left = QVBoxLayout()
        self.ed_filter = QLineEdit()
        self.ed_filter.setPlaceholderText("Filter columns…")
        left.addWidget(self.ed_filter)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Project / column"])
        self.tree.setMinimumWidth(240)
        left.addWidget(self.tree, 1)
        crow = QHBoxLayout()
        self.cb_cmp_layout = QComboBox()
        self.cb_cmp_layout.addItems(["One chart", "One panel per column name", "One panel per series"])
        self.cb_cmp_layout.setCurrentIndex(int(st.get("compare_layout", 0)))
        crow.addWidget(self.cb_cmp_layout)
        self.btn_cmp_clear = QPushButton("Clear")
        crow.addWidget(self.btn_cmp_clear)
        left.addLayout(crow)
        lw = QWidget()
        lw.setLayout(left)
        self.cmp_panel = ChartPanel(cw, height=5.0)
        csplit = QSplitter(Qt.Orientation.Horizontal)
        csplit.addWidget(lw)
        csplit.addWidget(self.cmp_panel)
        csplit.setSizes([260, 800])
        cl.addWidget(csplit)
        self.tabs.addTab(cw, "📈 Compare")
        self._compare_sel: List[str] = list(st.get("compare") or [])

        # ---- signals
        self.cb_range.currentIndexChanged.connect(self._on_range_changed)
        self.dt_from.dateTimeChanged.connect(self._on_custom_changed)
        self.dt_to.dateTimeChanged.connect(self._on_custom_changed)
        self.btn_refresh.clicked.connect(self.reload)
        self.btn_auto.clicked.connect(self._on_auto_build)
        self.btn_export.clicked.connect(self._on_export)
        self.chk_batt_panels.toggled.connect(self._on_option_changed)
        self.cb_batt_cols.currentIndexChanged.connect(self._on_option_changed)
        self.chk_tracks.toggled.connect(self._on_option_changed)
        self.cb_cmp_layout.currentIndexChanged.connect(self._on_option_changed)
        self.tabs.currentChanged.connect(lambda _i: self._render_current_tab())
        self.tree.itemChanged.connect(self._on_tree_changed)
        self.ed_filter.textChanged.connect(self._filter_tree)
        self.btn_cmp_clear.clicked.connect(self._clear_compare)
        self._sync_custom_enabled()

    # ------------------------------------------------------------------ lifecycle
    def showEvent(self, e):
        super().showEvent(e)
        if self._dirty:
            QTimer.singleShot(0, self.reload)

    def mark_dirty(self):
        """Called after a parser run: reload now when visible, else on next show."""
        self._dirty = True
        if self.isVisible():
            self.reload()

    def reload(self):
        self._dirty = False
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            data: Dict[str, TableData] = {}
            try:
                with _connect_ro(self.db_path) as conn:
                    for t in self.tables:
                        try:
                            data[t] = TableData.load(conn, t)
                        except Exception:
                            data[t] = TableData(t)
            except Exception as e:
                self.lbl_title.setToolTip(f"Could not read the database: {e}")
            self._data = data
            if not self._compare_cols:
                self._build_tree()
            self._render_all()
        finally:
            QApplication.restoreOverrideCursor()

    # ------------------------------------------------------------------ state
    def export_state(self) -> Dict:
        return {
            "range": self.cb_range.currentText(),
            "custom_from": self.dt_from.dateTime().toString("yyyy-MM-dd HH:mm"),
            "custom_to": self.dt_to.dateTime().toString("yyyy-MM-dd HH:mm"),
            "battery_panels": self.chk_batt_panels.isChecked(),
            "battery_cols": self.cb_batt_cols.currentIndex(),
            "tracks": self.chk_tracks.isChecked(),
            "compare": list(self._compare_sel),
            "compare_layout": self.cb_cmp_layout.currentIndex(),
        }

    def _save_state(self):
        project_context.set_page_state(self.group, self.export_state())

    # ------------------------------------------------------------------ period
    def period(self) -> Tuple[Optional[pd.Timestamp], Optional[pd.Timestamp]]:
        name = self.cb_range.currentText()
        now = pd.Timestamp.now(tz=local_zone()).tz_localize(None)
        if name == "Custom":
            return (pd.Timestamp(self.dt_from.dateTime().toPyDateTime()),
                    pd.Timestamp(self.dt_to.dateTime().toPyDateTime()))
        if name == "Since parsing began":
            return None, now
        td = dict(RANGES).get(name) or pd.Timedelta(days=7)
        return now - td, now

    def period_text(self) -> str:
        s, e = self.period()
        if s is None:
            return "since parsing began"
        return f"{s:%Y-%m-%d %H:%M} → {e:%Y-%m-%d %H:%M}"

    def _sync_custom_enabled(self):
        custom = self.cb_range.currentText() == "Custom"
        self.dt_from.setEnabled(custom)
        self.dt_to.setEnabled(custom)

    def _on_range_changed(self, *_):
        self._sync_custom_enabled()
        self._save_state()
        self._render_all()

    def _on_custom_changed(self, *_):
        if self.cb_range.currentText() == "Custom":
            self._save_state()
            self._render_all()

    def _on_option_changed(self, *_):
        self._save_state()
        self._render_current_tab()

    # ------------------------------------------------------------------ render
    def _render_all(self):
        self._render_members()
        self._rendered_tabs = set()
        self._render_current_tab()

    def _render_current_tab(self):
        i = self.tabs.currentIndex()
        try:
            [self._render_battery, self._render_availability, self._render_positions, self._render_compare][i]()
        except Exception as e:  # never let a chart error break the page
            self.lbl_title.setToolTip(f"Chart error: {e}")

    def _availability(self, td: TableData, start, end) -> Optional[av.Availability]:
        if td.times.empty:
            return None
        iv, src = av.interval_for(td.table, td.times)
        return av.compute(td.times, start=start, end=end, interval_s=iv, interval_source=src)

    def _render_members(self):
        start, end = self.period()
        headers = ["Project", "Last data", "Since last", "Availability (period)", "Availability (since start)",
                   "Expected every", "Latest battery", "Latest position"]
        self.table.clear()
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(self.tables))
        now = pd.Timestamp.now(tz=local_zone()).tz_localize(None)
        for r, t in enumerate(self.tables):
            td = self._data.get(t) or TableData(t)
            it = QTableWidgetItem(short_name(t, self.group))
            it.setToolTip(t)
            it.setData(Qt.ItemDataRole.UserRole, t)
            self.table.setItem(r, 0, it)
            last = td.times.max() if not td.times.empty else None
            self.table.setItem(r, 1, QTableWidgetItem(f"{last:%Y-%m-%d %H:%M}" if last is not None else "—"))
            since = _fmt_since(now - last) if last is not None else "—"
            self.table.setItem(r, 2, QTableWidgetItem(since))

            a_p = self._availability(td, start, end)
            a_all = self._availability(td, None, None)
            for col, a in ((3, a_p), (4, a_all)):
                cell = QTableWidgetItem(a.text() if a else "—")
                if a:
                    lvl = av.level_for_pct(a.pct)
                    cell.setBackground(QBrush(QColor(av.LEVEL_FILL[lvl])))
                    cell.setForeground(QBrush(QColor(av.LEVEL_TEXT[lvl])))
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    cell.setToolTip(a.tooltip() + "\nGreen >= 85 %, amber >= 75 %, red below.")
                self.table.setItem(r, col, cell)
            iv_txt = av.fmt_interval(a_all.interval_s) if a_all else "—"
            if a_all and a_all.interval_source == "auto":
                iv_txt += " (auto)"
            self.table.setItem(r, 5, QTableWidgetItem(iv_txt))

            batt = []
            for c in td.battery_cols:
                s = td.frame[c].dropna() if c in td.frame.columns else pd.Series(dtype=float)
                if not s.empty:
                    batt.append(f"{c} {s.iloc[-1]:.2f} V")
            self.table.setItem(r, 6, QTableWidgetItem("  ·  ".join(batt) if batt else "—"))

            pos = "—"
            if td.has_position:
                p = td.frame[["time", "lat", "lon"]].dropna()
                if not p.empty:
                    row = p.iloc[-1]
                    pos = f"{row['lat']:.5f}, {row['lon']:.5f}  ({row['time']:%m-%d %H:%M})"
            self.table.setItem(r, 7, QTableWidgetItem(pos))
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setStretchLastSection(True)

    def _render_battery(self):
        start, end = self.period()
        p = self.batt_panel
        p.fig.clear()
        series = []
        for t in self.tables:
            td = self._data.get(t)
            if not td or not td.battery_cols:
                continue
            w = td.window(start, end)
            cols = td.battery_cols if self.cb_batt_cols.currentIndex() == 0 else td.battery_cols[:1]
            for c in cols:
                s = w[["time", c]].dropna()
                if not s.empty:
                    series.append((t, c, s))
        if self.chk_batt_panels.isChecked() and series:
            projects = list(dict.fromkeys(t for t, _c, _s in series))
            p.set_content_height(len(projects) * 190 + 80 if len(projects) > 2 else 0)
            axes = p.fig.subplots(len(projects), 1, sharex=True, squeeze=False)[:, 0]
            c = _theme(p.fig, axes)
            for ax, t in zip(axes, projects):
                for tt, col, s in series:
                    if tt == t:
                        ax.plot(s["time"], s[col], lw=1.2, label=col)
                ax.set_ylabel(short_name(t, self.group), fontsize=8)
                _legend(ax, c, loc="upper left", ncol=4)
            _date_axis(axes[-1])
        else:
            # a long legend needs room: grow with the number of series
            p.set_content_height(420 + 16 * ((len(series) + 2) // 3) if len(series) > 9 else 0)
            ax = p.fig.add_subplot(111)
            c = _theme(p.fig, [ax])
            if not series:
                _empty(ax, c, "No battery / voltage columns with data in this period")
            for t, col, s in series:
                ax.plot(s["time"], s[col], lw=1.2, label=f"{short_name(t, self.group)} · {col}")
            ax.set_ylabel("Volts", fontsize=8)
            if series:
                _date_axis(ax)
                _legend(ax, c, loc="upper left", ncol=3 if len(series) > 8 else 2)
        p.fig.suptitle(f"{self.group}: battery voltages, {self.period_text()}", fontsize=9,
                       color=alert_chart_colors()["title"])
        p.draw()

    def _render_availability(self):
        start, end = self.period()
        p = self.avail_panel
        p.fig.clear()
        gs = p.fig.add_gridspec(2, 1, height_ratios=[1, 1.3])
        ax1 = p.fig.add_subplot(gs[0])
        ax2 = p.fig.add_subplot(gs[1])
        c = _theme(p.fig, [ax1, ax2])

        names, pcts, daily_rows = [], [], []
        for t in self.tables:
            td = self._data.get(t)
            if not td or td.times.empty:
                continue
            a = self._availability(td, start, end)
            if not a:
                continue
            names.append(short_name(t, self.group))
            pcts.append(a.pct)
            d = av.daily(td.times, start=start if start is not None else None, end=end, interval_s=a.interval_s)
            daily_rows.append(d.rename(names[-1]))
        if not names:
            _empty(ax1, c, "No data")
            _empty(ax2, c, "")
            p.draw()
            return
        p.set_content_height(160 + 2 * 24 * len(names) if len(names) > 6 else 0)
        y = np.arange(len(names))
        ax1.barh(y, pcts, color=[LEVEL_CSS[av.level_for_pct(v)] for v in pcts])
        ax1.set_yticks(y, names, fontsize=8)
        ax1.invert_yaxis()
        ax1.set_xlim(0, 105)
        ax1.set_xlabel("% of expected readings", fontsize=8)
        for yi, v in zip(y, pcts):
            ax1.text(min(v + 1, 96), yi, f"{v:.0f}%", va="center", fontsize=8, color=c["label"])
        ax1.set_title(f"Availability, {self.period_text()}", fontsize=9)

        mat = pd.concat(daily_rows, axis=1).sort_index() if daily_rows else pd.DataFrame()
        if mat.empty:
            _empty(ax2, c, "No daily data")
        else:
            from matplotlib.colors import LinearSegmentedColormap
            cmap = LinearSegmentedColormap.from_list("avail", ["#e03131", "#f59f00", "#2f9e44"])
            cmap.set_bad(c["ax_bg"])
            days = mat.index
            x0, x1 = mdates.date2num(days[0]), mdates.date2num(days[-1] + pd.Timedelta(days=1))
            im = ax2.imshow(mat.T.values, aspect="auto", cmap=cmap, vmin=0, vmax=100, interpolation="nearest",
                            extent=[x0, x1, len(mat.columns) - 0.5, -0.5])
            ax2.set_yticks(range(len(mat.columns)), list(mat.columns), fontsize=8)
            ax2.xaxis_date()
            _date_axis(ax2)
            ax2.grid(False)
            ax2.set_title("Daily availability (%)", fontsize=9)
            cb = p.fig.colorbar(im, ax=ax2, fraction=0.03, pad=0.01)
            cb.ax.tick_params(colors=c["tick"], labelsize=7)
        p.draw()

    def _render_positions(self):
        start, end = self.period()
        p = self.pos_panel
        p.fig.clear()
        ax = p.fig.add_subplot(111)
        c = _theme(p.fig, [ax])
        lats = []
        any_pos = False
        for t in self.tables:
            td = self._data.get(t)
            if not td or not td.has_position:
                continue
            w = td.window(start, end)[["time", "lat", "lon"]].dropna()
            if w.empty:
                continue
            any_pos = True
            name = short_name(t, self.group)
            if self.chk_tracks.isChecked():
                line, = ax.plot(w["lon"], w["lat"], "-o", ms=2, lw=0.6, alpha=0.6)
                color = line.get_color()
            else:
                color = None
            last = w.iloc[-1]
            sc = ax.scatter([last["lon"]], [last["lat"]], s=60, edgecolor="white", linewidth=1, zorder=5,
                            color=color, label=f"{name} ({last['time']:%m-%d %H:%M})")
            ax.annotate(name, (last["lon"], last["lat"]), textcoords="offset points", xytext=(6, 4),
                        fontsize=8, color=c["label"])
            lats.extend(w["lat"].tolist())
        if not any_pos:
            _empty(ax, c, "No GPS positions in this period")
        else:
            mlat = float(np.nanmean(lats))
            ax.set_aspect(1.0 / max(np.cos(np.radians(mlat)), 0.1), adjustable="datalim")
            ax.set_xlabel("Longitude", fontsize=8)
            ax.set_ylabel("Latitude", fontsize=8)
            _legend(ax, c, loc="best")
        ax.set_title(f"{self.group}: positions, {self.period_text()} (large dot = latest fix)", fontsize=9)
        p.draw()

    # ------------------------------------------------------------------ compare
    def _build_tree(self):
        self.tree.blockSignals(True)
        self.tree.clear()
        try:
            all_tables = list_tables(self.db_path)
            order = list(self.tables) + [t for t in all_tables if t not in self.tables]
            with _connect_ro(self.db_path) as conn:
                for t in order:
                    try:
                        self._compare_cols[t] = numeric_columns(conn, t)
                    except Exception:
                        self._compare_cols[t] = []
            sel = set(self._compare_sel)
            for t in order:
                cols = self._compare_cols.get(t) or []
                if not cols:
                    continue
                top = QTreeWidgetItem([t if t not in self.tables else f"★ {t}"])
                top.setData(0, Qt.ItemDataRole.UserRole, t)
                top.setFlags(top.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                for col in cols:
                    ch = QTreeWidgetItem([col])
                    key = f"{t}::{col}"
                    ch.setData(0, Qt.ItemDataRole.UserRole, key)
                    ch.setFlags(ch.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    ch.setCheckState(0, Qt.CheckState.Checked if key in sel else Qt.CheckState.Unchecked)
                    top.addChild(ch)
                self.tree.addTopLevelItem(top)
                top.setExpanded(t in self.tables or any(k.startswith(t + "::") for k in sel))
        finally:
            self.tree.blockSignals(False)

    def _filter_tree(self, text: str):
        text = (text or "").strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            tname = str(top.data(0, Qt.ItemDataRole.UserRole)).lower()
            any_vis = False
            for j in range(top.childCount()):
                ch = top.child(j)
                vis = not text or text in ch.text(0).lower() or text in tname
                ch.setHidden(not vis)
                any_vis |= vis
            top.setHidden(not any_vis)
            if text and any_vis:
                top.setExpanded(True)

    def _on_tree_changed(self, item: QTreeWidgetItem, _col: int):
        key = item.data(0, Qt.ItemDataRole.UserRole)
        if not key or "::" not in str(key):
            return
        if item.checkState(0) == Qt.CheckState.Checked:
            if key not in self._compare_sel:
                self._compare_sel.append(key)
        else:
            self._compare_sel = [k for k in self._compare_sel if k != key]
        self._save_state()
        if self.tabs.currentIndex() == 3:
            self._render_compare()

    def _clear_compare(self):
        self._compare_sel = []
        self._build_tree()
        self._save_state()
        self._render_compare()

    def compare_frames(self, start, end) -> List[Tuple[str, str, pd.DataFrame]]:
        """[(table, column, frame[time, value])] for the selected compare series in the period."""
        out = []
        by_table: Dict[str, List[str]] = {}
        for key in self._compare_sel:
            t, _, col = key.partition("::")
            by_table.setdefault(t, []).append(col)
        if not by_table:
            return out
        with _connect_ro(self.db_path) as conn:
            for t, cols in by_table.items():
                try:
                    have = table_columns(conn, t)
                    tcol = project_context.choose_time_column(have)
                    cols = [c for c in cols if c in have]
                    if not tcol or not cols:
                        continue
                    sel = ", ".join(f'"{c}"' for c in [tcol] + cols)
                    raw = pd.read_sql_query(f'SELECT {sel} FROM "{t}"', conn)
                    tt = parse_series_to_local_naive(raw[tcol])
                    for c in cols:
                        f = pd.DataFrame({"time": tt, "value": _numeric(raw[c])}).dropna()
                        if start is not None:
                            f = f[f["time"] >= start]
                        if end is not None:
                            f = f[f["time"] <= end]
                        out.append((t, c, f.sort_values("time")))
                except Exception:
                    continue
        return out

    def _render_compare(self):
        start, end = self.period()
        p = self.cmp_panel
        p.fig.clear()
        frames = self.compare_frames(start, end)
        mode = self.cb_cmp_layout.currentIndex()
        if not frames:
            ax = p.fig.add_subplot(111)
            c = _theme(p.fig, [ax])
            _empty(ax, c, "Tick columns on the left (from any project) to compare them here")
            p.draw()
            return
        if mode == 0:
            groups = {"": frames}
        elif mode == 1:
            groups = {}
            for f in frames:
                groups.setdefault(f[1], []).append(f)
        else:
            groups = {f"{short_name(f[0], self.group)} · {f[1]}": [f] for f in frames}
        p.set_content_height(len(groups) * 190 + 80 if len(groups) > 2 else 0)
        axes = p.fig.subplots(len(groups), 1, sharex=True, squeeze=False)[:, 0]
        c = _theme(p.fig, axes)
        for ax, (gname, items) in zip(axes, groups.items()):
            for t, col, f in items:
                ax.plot(f["time"], f["value"], lw=1.2, label=f"{short_name(t, self.group)} · {col}")
            if gname:
                ax.set_ylabel(gname, fontsize=8)
            _legend(ax, c, loc="upper left", ncol=2)
        _date_axis(axes[-1])
        p.fig.suptitle(f"Compare, {self.period_text()}", fontsize=9, color=c["title"])
        p.draw()

    # ------------------------------------------------------------------ actions
    def _on_member_double_clicked(self, row: int, _col: int):
        it = self.table.item(row, 0)
        if it and self._open_project:
            self._open_project(str(it.data(Qt.ItemDataRole.UserRole)))

    def _on_auto_build(self):
        if not self._auto_build:
            return
        built, skipped = self._auto_build(list(self.tables))
        QMessageBox.information(
            self, "Auto-build project charts",
            f"Added charts to {built} project overview{'s' if built != 1 else ''}."
            + (f"\n{skipped} already had charts and were left as they are." if skipped else "")
            + "\n\nSave the project to keep them.")

    def _on_export(self):
        dlg = ExportDialog(self.db_path, self.group, self.tables, list_tables(self.db_path),
                           self.period_text(), self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        opts = dlg.options()
        start, end = self.period() if opts["period_only"] else (None, None)
        try:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            written = export_tables(self.db_path, opts["tables"], self.group, start, end, opts["scope"],
                                    opts["format"], opts["path"], opts["resample_min"])
        except Exception as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Export data", f"Export failed:\n{e}")
            return
        QApplication.restoreOverrideCursor()
        QMessageBox.information(self, "Export data", "Written:\n" + "\n".join(written[:12])
                                + (f"\n… and {len(written) - 12} more" if len(written) > 12 else ""))


def _fmt_since(td: pd.Timedelta) -> str:
    s = int(max(0, td.total_seconds()))
    d, r = divmod(s, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    return f"{d}d {h:02}h" if d else f"{h:02}:{m:02}"


# ====================================================================== export
def _read_for_export(conn, table: str, scope: str) -> pd.DataFrame:
    cols = table_columns(conn, table)
    tcol = project_context.choose_time_column(cols)
    if not tcol:
        return pd.DataFrame()
    if scope == "key":
        ll = find_latlon_columns(cols)
        keep = [tcol] + [c for c in cols if is_battery_column(c) and c.lower() not in META_COLS] + (list(ll) if ll else [])
    else:
        keep = [c for c in cols if c.lower() not in {"id"}]
    keep = list(dict.fromkeys(keep))
    raw = pd.read_sql_query(f'SELECT {", ".join(chr(34) + c + chr(34) for c in keep)} FROM "{table}"', conn)
    raw.insert(0, "time", parse_series_to_local_naive(raw[tcol]))
    if tcol != "time":
        raw = raw.drop(columns=[tcol])
    return raw.dropna(subset=["time"]).sort_values("time", kind="stable")


def export_tables(db_path: str, tables: Sequence[str], group: str, start, end, scope: str, fmt: str,
                  path: str, resample_min: int = 15) -> List[str]:
    """Write the tables' data for [start, end]. fmt: long | wide | per_project | excel. Returns files written."""
    frames: Dict[str, pd.DataFrame] = {}
    groups = project_context.table_groups(list_tables(db_path))
    g_of = {t: g for g, ts in groups.items() for t in ts}
    with _connect_ro(db_path) as conn:
        for t in tables:
            df = _read_for_export(conn, t, scope)
            if start is not None:
                df = df[df["time"] >= start]
            if end is not None:
                df = df[df["time"] <= end]
            frames[t] = df
    written: List[str] = []
    if fmt == "long":
        parts = []
        for t, df in frames.items():
            d = df.copy()
            d.insert(1, "group", g_of.get(t, ""))
            d.insert(2, "project", t)
            parts.append(d)
        out = pd.concat(parts, ignore_index=True, sort=False).sort_values(["time", "project"]) if parts else pd.DataFrame()
        out.to_csv(path, index=False, date_format="%Y-%m-%d %H:%M:%S")
        written.append(path)
    elif fmt == "wide":
        rule = f"{max(1, int(resample_min))}min"
        cols = []
        for t, df in frames.items():
            num = df.set_index("time").apply(_numeric)
            num = num.dropna(axis=1, how="all")
            if num.empty:
                continue
            num = num.resample(rule).mean()
            num.columns = [f"{short_name(t, group)}:{c}" for c in num.columns]
            cols.append(num)
        out = pd.concat(cols, axis=1).sort_index() if cols else pd.DataFrame()
        out.index.name = "time"
        out.to_csv(path, date_format="%Y-%m-%d %H:%M:%S")
        written.append(path)
    elif fmt == "per_project":
        os.makedirs(path, exist_ok=True)
        for t, df in frames.items():
            p = os.path.join(path, f"{t}.csv")
            df.to_csv(p, index=False, date_format="%Y-%m-%d %H:%M:%S")
            written.append(p)
    elif fmt == "excel":
        with pd.ExcelWriter(path) as xw:
            summ = []
            for t, df in frames.items():
                iv, src = av.interval_for(t, df["time"]) if not df.empty else (None, "auto")
                a = av.compute(df["time"], start=start, end=end, interval_s=iv, interval_source=src) if iv else None
                summ.append({"project": t, "group": g_of.get(t, ""), "rows": len(df),
                             "first": df["time"].min() if not df.empty else None,
                             "last": df["time"].max() if not df.empty else None,
                             "availability_%": round(a.pct, 1) if a else None,
                             "expected_every": av.fmt_interval(a.interval_s) if a else ""})
            pd.DataFrame(summ).to_excel(xw, sheet_name="Summary", index=False)
            used = set()
            for t, df in frames.items():
                name = short_name(t, group)[:31] or "sheet"
                base, k = name, 2
                while name in used:
                    name = f"{base[:28]}_{k}"
                    k += 1
                used.add(name)
                df.to_excel(xw, sheet_name=name, index=False)
        written.append(path)
    return written


def excel_available() -> bool:
    try:
        import openpyxl  # noqa: F401
        return True
    except Exception:
        return False


class ExportDialog(QDialog):
    def __init__(self, db_path: str, group: str, members: Sequence[str], all_tables: Sequence[str],
                 period_text: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Export data — {group}")
        self.resize(520, 560)
        self._group = group
        lay = QVBoxLayout(self)

        box = QGroupBox("Projects")
        bl = QVBoxLayout(box)
        self.lst = QListWidget()
        for t in list(members) + [t for t in all_tables if t not in members]:
            it = QListWidgetItem(t)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if t in members else Qt.CheckState.Unchecked)
            self.lst.addItem(it)
        bl.addWidget(self.lst)
        lay.addWidget(box, 1)

        f = QFormLayout()
        self.rb_key = QRadioButton("Time, battery / voltage and position columns")
        self.rb_all = QRadioButton("All columns")
        self.rb_key.setChecked(True)
        g1 = QButtonGroup(self)
        g1.addButton(self.rb_key)
        g1.addButton(self.rb_all)
        cw = QWidget()
        cl = QVBoxLayout(cw)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.addWidget(self.rb_key)
        cl.addWidget(self.rb_all)
        f.addRow("Columns", cw)

        self.rb_period = QRadioButton(f"Page period ({period_text})")
        self.rb_alldata = QRadioButton("All data")
        self.rb_period.setChecked(True)
        g2 = QButtonGroup(self)
        g2.addButton(self.rb_period)
        g2.addButton(self.rb_alldata)
        pw = QWidget()
        pl = QVBoxLayout(pw)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.addWidget(self.rb_period)
        pl.addWidget(self.rb_alldata)
        f.addRow("Period", pw)

        self.cb_fmt = QComboBox()
        self.cb_fmt.addItem("One combined CSV (a row per reading, with project column)", "long")
        self.cb_fmt.addItem("Time-aligned CSV (averaged to a common interval, a column per project·column)", "wide")
        self.cb_fmt.addItem("One CSV per project (into a folder)", "per_project")
        if excel_available():
            self.cb_fmt.addItem("Excel workbook (Summary sheet + a sheet per project)", "excel")
        f.addRow("Format", self.cb_fmt)
        self.sp_resample = QSpinBox()
        self.sp_resample.setRange(1, 1440)
        self.sp_resample.setValue(15)
        self.sp_resample.setSuffix(" min")
        f.addRow("Common interval", self.sp_resample)
        lay.addLayout(f)
        self.cb_fmt.currentIndexChanged.connect(lambda _i: self.sp_resample.setEnabled(self.cb_fmt.currentData() == "wide"))
        self.sp_resample.setEnabled(False)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Export…")
        bb.accepted.connect(self._choose_and_accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._path = ""

    def _tables(self) -> List[str]:
        return [self.lst.item(i).text() for i in range(self.lst.count())
                if self.lst.item(i).checkState() == Qt.CheckState.Checked]

    def _choose_and_accept(self):
        if not self._tables():
            QMessageBox.warning(self, "Export data", "Tick at least one project.")
            return
        fmt = self.cb_fmt.currentData()
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in self._group)
        stamp = pd.Timestamp.now().strftime("%Y%m%d_%H%M")
        start_dir = os.environ.get("BUOY_EXPORTS_DIR") or os.path.expanduser("~")
        if fmt == "per_project":
            p = QFileDialog.getExistingDirectory(self, "Folder for the CSV files", start_dir)
            if p:
                p = os.path.join(p, f"{safe}_{stamp}")
        elif fmt == "excel":
            p, _ = QFileDialog.getSaveFileName(self, "Save workbook", os.path.join(start_dir, f"{safe}_{stamp}.xlsx"),
                                               "Excel (*.xlsx)")
        else:
            p, _ = QFileDialog.getSaveFileName(self, "Save CSV", os.path.join(start_dir, f"{safe}_{stamp}.csv"),
                                               "CSV (*.csv)")
        if not p:
            return
        self._path = p
        self.accept()

    def options(self) -> Dict:
        return {
            "tables": self._tables(),
            "scope": "key" if self.rb_key.isChecked() else "all",
            "period_only": self.rb_period.isChecked(),
            "format": self.cb_fmt.currentData(),
            "path": self._path,
            "resample_min": self.sp_resample.value(),
        }


# ====================================================================== group editor
class GroupEditorDialog(QDialog):
    """Edit which group each project belongs to (blank = automatic, from the Outlook folder)."""

    def __init__(self, tables: Sequence[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Project groups")
        self.resize(640, 520)
        lay = QVBoxLayout(self)
        hint = QLabel("Projects are grouped by the Outlook folder above the buoy's folder "
                      "(Inbox › Logger Data › <b>SEAI</b> › L1). Type a group name to move a project to another "
                      "group; clear it to go back to the automatic group.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        auto = project_context.auto_groups(tables)
        ov = project_context.overrides()
        self.tbl = QTableWidget(len(tables), 3, self)
        self.tbl.setHorizontalHeaderLabels(["Project", "Automatic group", "Group (override)"])
        self.tbl.verticalHeader().setVisible(False)
        for r, t in enumerate(tables):
            a = QTableWidgetItem(t)
            a.setFlags(a.flags() & ~Qt.ItemFlag.ItemIsEditable)
            b = QTableWidgetItem(auto.get(t, ""))
            b.setFlags(b.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.tbl.setItem(r, 0, a)
            self.tbl.setItem(r, 1, b)
            self.tbl.setItem(r, 2, QTableWidgetItem(ov.get(t, "")))
        self.tbl.resizeColumnsToContents()
        self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.tbl, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def result_overrides(self) -> Dict[str, str]:
        out = {}
        for r in range(self.tbl.rowCount()):
            t = self.tbl.item(r, 0).text()
            v = (self.tbl.item(r, 2).text() if self.tbl.item(r, 2) else "").strip()
            if v and v != self.tbl.item(r, 1).text():
                out[t] = v
        return out

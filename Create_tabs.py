# Create_tabs.py
import datetime
import pandas as pd
from typing import Optional
import os, time, sqlite3, traceback


from PyQt6.QtCore import Qt, QTime, QDateTime, QTimer, QDate, QPoint
from PyQt6.QtGui import QTextCharFormat, QBrush, QColor, QIcon, QPixmap, QPainter, QPen, QFont
from PyQt6.QtWidgets import (
    QWidget, QLabel, QDateEdit, QSlider, QMessageBox,
    QScrollArea, QVBoxLayout, QTabWidget, QGroupBox, QGridLayout,
    QToolButton, QInputDialog, QFrame, QStackedLayout, QSizePolicy,
    QStackedWidget, QSplitter, QHBoxLayout, QListWidget, QListWidgetItem
)
import uuid


from utils.alerts.alerts_tab import AlertsTab
from utils.alerts.evaluator import load_specs
from utils.chart_board import ChartBoard

# Import alert sub-modules so their @register decorators run and REGISTRY is populated.
# utils/alerts/__init__.py already does this, but an explicit import here ensures it
# happens even if only Create_tabs is imported directly.
from utils.alerts import distance_alert, threshold_alert, stale_alert, REGISTRY  # noqa: F401

from utils.time_settings import local_zone, parse_series_to_local_naive
from utils.constants import is_project_table, is_battery_column, find_latlon_columns
from utils import availability as _av
from utils import project_context




def _make_summary_page(parent, db_path: str, alerts_provider):
    """Instantiate SummaryPage; fall back to the minimal SummaryTab on failure."""
    try:
        from utils.summary_page import SummaryPage
        return SummaryPage(db_path=db_path, alerts_provider=alerts_provider, parent=parent)
    except Exception as e:
        print(f"[SummaryPage] falling back to SummaryTab: {e!r}")
        return SummaryTab(db_path)


# ---- memory window: project pages keep only the most recent data in memory -------------------
_WINDOW_PREF_COLS = ["received_time", "timestamp", "datetime", "time", "date"]
_ISO_PREFIX = __import__("re").compile(r"^\d{4}-\d{2}-\d{2}")
FULL_RELOAD_EVERY_S = 6 * 3600     # incremental refresh in between


def memory_days() -> int:
    """Days of data a project page keeps in memory (0 = all). Settings > Data."""
    try:
        from PyQt6.QtCore import QSettings
        v = int(QSettings("BuoyTools", "DBViewer").value("data/memory_days", 90))
        return max(0, v)
    except Exception:
        return 90


def _window_column(conn: sqlite3.Connection, table: str) -> Optional[str]:
    """The time column a window query can use: a preferred name whose stored values are ISO
    (yyyy-mm-dd …), so text comparison is time order. None = load everything."""
    try:
        cols = {r[1].lower(): r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
        for n in _WINDOW_PREF_COLS:
            c = cols.get(n)
            if not c:
                continue
            vals = [r[0] for r in conn.execute(
                f'SELECT "{c}" FROM "{table}" WHERE "{c}" IS NOT NULL ORDER BY rowid DESC LIMIT 3')]
            vals += [r[0] for r in conn.execute(
                f'SELECT "{c}" FROM "{table}" WHERE "{c}" IS NOT NULL ORDER BY rowid ASC LIMIT 3')]
            if vals and all(_ISO_PREFIX.match(str(v)) for v in vals):
                return c
            return None   # the column the page will use is not ISO: no window
    except Exception:
        return None
    return None


def _connect_sqlite_robust(db_path: str, retries: int = 5, base_sleep: float = 0.2) -> sqlite3.Connection:
    """
    Connect to SQLite with short retries to dodge transient Windows races:
    - [Errno 22] Invalid argument
    - database is locked / busy / unable to open
    """
    abs_path = os.path.abspath(db_path)
    last_err = None
    for attempt in range(1, int(retries) + 1):
        try:
            return sqlite3.connect(abs_path, timeout=10)
        except (sqlite3.OperationalError, OSError) as e:
            last_err = e
            msg = str(e).lower()
            # transient cases worth retrying
            if (isinstance(e, OSError) and getattr(e, "errno", None) == 22) or \
               ("locked" in msg) or ("busy" in msg) or ("unable to open" in msg):
                time.sleep(base_sleep * attempt)  # backoff
                continue
            raise
    # out of retries
    raise last_err or RuntimeError("SQLite connect failed")




def _local_tzinfo():
    return local_zone()

# -------- Overlay panel (semi-invisible arrows + center “＋”) ----------
_AVAIL_CSS = {"green": "#2f9e44", "amber": "#f59f00", "red": "#e03131", "unknown": "#868e96"}


def _avail_pill_css(a) -> str:
    """Availability label as a filled traffic-light pill (green >= 85 %, amber >= 75 %, red below)."""
    lvl = _av.level_for_pct(a.pct if a else None)
    return (f"font-weight:600; background:{_av.LEVEL_FILL[lvl]}; color:{_av.LEVEL_TEXT[lvl]};"
            " border-radius:4px; padding:1px 6px;")


class _BoardOverlay(QWidget):
    """
    Edge hover controls to add/move panels on a ChartBoard.
    Shows a big center “＋” only when the board is empty.
    """
    def __init__(
        self,
        on_add_chart_center,
        on_add_edge: dict,
        on_move_edge: dict,
        parent=None,
    ):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        self.on_add_chart_center = on_add_chart_center
        self.on_add_edge = on_add_edge
        self.on_move_edge = on_move_edge

        self._last_zone: str | None = None
        self._hide_armed = False


        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(120)
        self._hide_timer.timeout.connect(self._hide_all_now)

        self.center_plus = QToolButton(self)
        self.center_plus.setText("＋")
        self.center_plus.setToolTip("Add chart")
        self.center_plus.setCursor(Qt.CursorShape.PointingHandCursor)
        self.center_plus.clicked.connect(lambda: self.on_add_chart_center() if self.on_add_chart_center else None)
        self.center_plus.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)

        self.edge_widgets = {}

        def mk_edge_pair(edge: str, arrow_type: Qt.ArrowType):
            move_btn = QToolButton(self)
            move_btn.setArrowType(arrow_type)
            move_btn.setFixedSize(28, 28)
            move_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            move_btn.setVisible(False)
            move_btn.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)
            add_btn = QToolButton(self)
            add_btn.setText("＋")
            add_btn.setFixedSize(22, 22)
            add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            add_btn.setVisible(False)
            add_btn.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation, True)

            move_btn.clicked.connect(lambda e=None, d=edge: self.on_move_edge.get(d, lambda: None)())
            add_btn.clicked.connect(lambda e=None, d=edge: self.on_add_edge.get(d, lambda: None)())

            self.edge_widgets[edge] = {"move": move_btn, "add": add_btn}

        mk_edge_pair("up", Qt.ArrowType.UpArrow)
        mk_edge_pair("down", Qt.ArrowType.DownArrow)
        mk_edge_pair("left", Qt.ArrowType.LeftArrow)
        mk_edge_pair("right", Qt.ArrowType.RightArrow)

    def set_empty(self, is_empty: bool):
        self.center_plus.setVisible(bool(is_empty))

    def resizeEvent(self, _):
        r = self.rect()
        cx, cy = r.center().x(), r.center().y()
        self.center_plus.setGeometry(cx - 20, cy - 20, 40, 40)

        pad = 6
        up = self.edge_widgets["up"];    up["move"].move(cx - 28, r.top() + pad);           up["add"].move(cx + 4,  r.top() + pad + 3)
        down = self.edge_widgets["down"];down["move"].move(cx - 28, r.bottom() - 28 - pad); down["add"].move(cx + 4, r.bottom() - 28 - pad + 3)
        left = self.edge_widgets["left"];left["move"].move(r.left() + pad, cy - 28);        left["add"].move(r.left() + pad + 3, cy + 4)
        right = self.edge_widgets["right"]; right["move"].move(r.right() - 28 - pad, cy - 28); right["add"].move(r.right() - 28 - pad + 3, cy + 4)

    def enterEvent(self, e):
        self._hide_timer.stop()
        self._hide_armed = False
        self._update_zone_from_pos(e.position().toPoint())

    def mouseMoveEvent(self, e):
        p = e.position().toPoint()
        if self._point_in_widget(self.center_plus, p):
            return
        for edge in self.edge_widgets.values():
            if self._point_in_widget(edge["move"], p) or self._point_in_widget(edge["add"], p):
                return
        self._update_zone_from_pos(p)

    def leaveEvent(self, _):
        self._hide_armed = True
        self._hide_timer.start()

    def _hide_all_now(self):
        if not self._hide_armed:
            return
        for edge in self.edge_widgets.values():
            if edge["move"].isVisible(): edge["move"].setVisible(False)
            if edge["add"].isVisible():  edge["add"].setVisible(False)
        self._last_zone = None
        self._hide_armed = False
        self.update()

    @staticmethod
    def _point_in_widget(w: QWidget, p) -> bool:
        return bool(w and w.isVisible() and w.geometry().contains(p))

    def _update_zone_from_pos(self, pos):
        r = self.rect()
        margin = 40
        zone = None
        if pos.y() < margin: zone = "up"
        elif pos.y() > r.height() - margin: zone = "down"
        elif pos.x() < margin: zone = "left"
        elif pos.x() > r.width() - margin: zone = "right"

        if zone == self._last_zone:
            return
        self._last_zone = zone

        for k, pair in self.edge_widgets.items():
            want = (k == zone)
            if pair["move"].isVisible() != want: pair["move"].setVisible(want)
            if pair["add"].isVisible()  != want: pair["add"].setVisible(want)
        self.update()


# ---------------- Utility helpers ----------------

def _find_column_case(df: pd.DataFrame, candidates: list[str]) -> Optional[str]:
    lower = {c.lower(): c for c in df.columns}
    for name in candidates:
        if name in lower:
            return lower[name]
    return None

def _last_known_lat_lon(df: pd.DataFrame, dt_col: Optional[str]) -> tuple[Optional[float], Optional[float]]:
    if df.empty:
        return None, None
    lat_name = _find_column_case(df, ["lat", "latitude", "lat_dd", "lat_deg"])
    lon_name = _find_column_case(df, ["lon", "longitude", "long", "lon_dd", "lon_deg"])
    if not lat_name or not lon_name:
        return None, None
    dff = df.copy()
    if dt_col and dt_col in dff.columns:
        try:
            dff = dff.sort_values(by=dt_col, kind="stable")
        except Exception:
            pass
    dff = dff.dropna(subset=[lat_name, lon_name])
    if dff.empty:
        return None, None
    row = dff.iloc[-1]
    try:
        return float(row[lat_name]), float(row[lon_name])
    except Exception:
        return None, None

def _list_user_tables(db_path: str) -> list[str]:
    try:
        with _connect_sqlite_robust(db_path) as conn:
            cur = conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
            return [r[0] for r in cur.fetchall() if is_project_table(r[0])]
    except Exception:
        return []



# ---------------- TableTab (per-project) ----------------
class TableTab(QWidget):
    """
    Per-table workspace:
      - Project overview (summary + configurable ChartBoard)
      - Charts (filters + configurable ChartBoard)
      - Alerts
      - trailing “＋” to add custom tabs (filters + board)
    """
    def __init__(self, db_path: str, table_name: str):
        super().__init__()
        self.db_path = db_path
        self.table_name = table_name

        self.inner_tabs: QTabWidget | None = None
        self.start_date_edit: QDateEdit | None = None
        self.end_date_edit: QDateEdit | None = None
        self.start_time_slider: QSlider | None = None
        self.end_time_slider: QSlider | None = None
        self.start_time_label: QLabel | None = None
        self.end_time_label: QLabel | None = None

        self.ov_start_val: QLabel | None = None
        self.ov_now_val: QLabel | None = None
        self.ov_last_val: QLabel | None = None

        self.overview_board: ChartBoard | None = None
        self.charts_board: ChartBoard | None = None
        self.ov_avail_val: QLabel | None = None
        self._avail_labels: list[QLabel] = []
        self._avail_overview_at = 0.0
        self.extra_tabs: list[tuple[str, ChartBoard]] = []

        self.timer: QTimer | None = None

        # Memory window (see memory_days): only recent rows live in self.df; full-history timestamps
        # (for availability / first-data labels) are kept separately as one datetime column.
        days = memory_days()
        self._loaded_since: Optional[pd.Timestamp] = (
            pd.Timestamp.now().normalize() - pd.Timedelta(days=days) if days else None)
        self._windowed = False
        self._user_extended = False
        self._hist_times: Optional[pd.Series] = None
        self._last_full_reload = time.time()
        self._last_trim = time.time()

        self.df = self.load_data()
        self.datetime_col: str | None = None
        self._src_datetime_col: str | None = None  # NEW: true SQLite datetime column name
        self._last_loaded_dt: Optional[pd.Timestamp] = None  # NEW: marker for incremental ingest

        self.start_datetime = None
        self.end_datetime = None

        self._detect_datetime_column()
        if self.datetime_col and self.datetime_col in self.df.columns:
            col = parse_series_to_local_naive(self.df[self.datetime_col]).dropna()
            if not col.empty:
                self.start_datetime = col.min()
                self.end_datetime = col.max()

        # NEW: initialize last-loaded marker
        try:
            if self.datetime_col and self.datetime_col in self.df.columns:
                s = self.df[self.datetime_col].dropna()
                if not s.empty:
                    self._last_loaded_dt = pd.Timestamp(s.max())
        except Exception:
            self._last_loaded_dt = None

        self.init_ui()
        self.destroyed.connect(self._cleanup)

    @staticmethod
    def _alive(obj) -> bool:
        if obj is None:
            return False
        try:
            _ = obj.parent()
            return True
        except Exception:
            return False

    def _parse_dt_flex_best(self, s: pd.Series) -> pd.Series:
        # only convert tz-aware ones to local, and return tz-naive local datetimes.
        return parse_series_to_local_naive(s)

    def _choose_best_datetime_column(self) -> tuple[Optional[str], Optional[pd.Series]]:
        """
        Pick a datetime column, preferring common names (timestamp/received_time/datetime/time/date).
        Treat naive strings as local Irish time; only convert tz-aware ones.
        """
        if self.df.empty:
            return None, None

        cols = list(self.df.columns)
        lower = {c.lower(): c for c in cols}
        preferred_names = ["received_time", "timestamp", "datetime", "time", "date"]
        preferred = [lower[n] for n in preferred_names if n in lower]

        # Build trial order: preferred first, then already-datetime dtypes, then the rest.
        rest = [c for c in cols if c not in preferred]
        dt_dtypes = [c for c in rest if pd.api.types.is_datetime64_any_dtype(self.df[c])]
        remaining = [c for c in rest if c not in dt_dtypes]
        trial = preferred + dt_dtypes + remaining

        best_col = None
        best_series = None
        best_ok = -1
        best_is_preferred = False
        pref_set = set(preferred)

        # Fast path: a preferred column (e.g. received_time) that parses for most rows wins
        # outright. Parsing every other column as dates took ~4 s per table on each refresh.
        n_rows = len(self.df)
        for c in preferred:
            s = self.df[c]
            parsed = s if pd.api.types.is_datetime64_any_dtype(s) else parse_series_to_local_naive(s)
            ok = int(pd.Series(parsed).notna().sum())
            if n_rows and ok >= 0.5 * n_rows:
                return c, pd.to_datetime(parsed, errors="coerce")
            if ok > best_ok:
                best_ok, best_col, best_series, best_is_preferred = ok, c, parsed, True

        for c in trial:
            if c in pref_set:
                continue
            s = self.df[c]
            parsed = s if pd.api.types.is_datetime64_any_dtype(s) else parse_series_to_local_naive(s)
            ok = int(pd.Series(parsed).notna().sum())
            is_pref = c in pref_set

            # Prefer more parsed values; on ties, prefer preferred-name columns
            if ok > best_ok or (ok == best_ok and is_pref and not best_is_preferred):
                best_ok = ok
                best_col = c
                best_series = parsed
                best_is_preferred = is_pref

        if best_series is None or best_ok <= 0:
            return None, None

        # Ensure plain tz-naive local datetimes
        try:
            best_series = pd.to_datetime(best_series, errors="coerce")
        except Exception:
            pass
        return best_col, best_series

    def load_data(self) -> pd.DataFrame:
        """Rows since self._loaded_since (all rows when there is no usable time column, the window is
        off, or the window holds no rows). Never shows a dialog: unattended runs must not block."""
        since = getattr(self, "_loaded_since", None)
        try:
            conn = _connect_sqlite_robust(self.db_path)
            try:
                df = None
                self._windowed = False
                col = _window_column(conn, self.table_name) if since is not None else None
                if col:
                    df = pd.read_sql_query(f'SELECT * FROM "{self.table_name}" WHERE "{col}" >= ?', conn,
                                           params=[since.strftime("%Y-%m-%d %H:%M:%S")])
                    if len(df) >= 2:
                        self._windowed = True
                    else:
                        df = None          # nothing recent (e.g. a retired buoy): show all it has
                if df is None:
                    df = pd.read_sql_query(f'SELECT * FROM "{self.table_name}"', conn)
            finally:
                conn.close()
            return df
        except Exception as e:
            print(f"[TableTab] could not load {self.table_name}: {e!r}")
            return pd.DataFrame()

    def _history_times(self) -> pd.Series:
        """Every timestamp of the table (not just the in-memory window), cached; one column only."""
        if self._hist_times is None:
            ts = pd.Series(dtype="datetime64[ns]")
            if self.datetime_col and self.datetime_col in self.df.columns:
                ts = self.df[self.datetime_col].dropna()
            if self._windowed and self._src_datetime_col:
                try:
                    with _connect_sqlite_robust(self.db_path) as conn:
                        raw = pd.read_sql_query(f'SELECT "{self._src_datetime_col}" AS t FROM "{self.table_name}"',
                                                conn)["t"]
                    ts = pd.Series(parse_series_to_local_naive(raw)).dropna()
                except Exception:
                    pass
            self._hist_times = ts.sort_values().reset_index(drop=True)
        return self._hist_times

    def refresh_incremental(self) -> None:
        """After a parser run: add only the new rows (cheap). A full (windowed) reload every few hours
        keeps the page in step with any other change and slides the window forward."""
        if (time.time() - self._last_full_reload > FULL_RELOAD_EVERY_S or not self._src_datetime_col
                or self._last_loaded_dt is None or self.df is None or self.df.empty):
            self.reload_df_light()
            return
        self.ingest_new_rows()

    def _trim_window(self) -> None:
        """Drop in-memory rows older than the window (at most hourly; not after the user picked older dates)."""
        days = memory_days()
        if not self._windowed or self._user_extended or not days or time.time() - self._last_trim < 3600:
            return
        self._last_trim = time.time()
        cut = pd.Timestamp.now().normalize() - pd.Timedelta(days=days)
        if self.datetime_col in self.df.columns:
            col = self.df[self.datetime_col]
            if col.notna().any() and col.min() < cut - pd.Timedelta(days=1):
                self.df = self.df[col.isna() | (col >= cut)].reset_index(drop=True)
                self._loaded_since = cut

    def _extend_window_to(self, start) -> None:
        """The user picked a start date before the loaded window: load from there."""
        try:
            start = pd.Timestamp(start)
        except Exception:
            return
        if self._loaded_since is None or not self._windowed or start >= self._loaded_since:
            return
        self._loaded_since = start.normalize() - pd.Timedelta(days=1)
        self._user_extended = True
        self.reload_df_light()

    # NEW: Incremental ingest of ONLY new rows (fast + avoids reloading old data)
    def ingest_new_rows(self) -> bool:
        """
        Append ONLY new rows since the last-loaded datetime into self.df.
        Returns True if new rows were appended.
        """
        if not self._src_datetime_col:
            return False
        if self._last_loaded_dt is None or pd.isna(self._last_loaded_dt):
            return False

        try:
            with _connect_sqlite_robust(self.db_path) as conn:
                q = (
                    f'SELECT * FROM "{self.table_name}" '
                    f'WHERE "{self._src_datetime_col}" IS NOT NULL AND "{self._src_datetime_col}" > ? '
                    f'ORDER BY "{self._src_datetime_col}" ASC'
                )
                # Note: param uses string form; works well when the column is stored as ISO-like text.
                df_new = pd.read_sql_query(q, conn, params=[str(self._last_loaded_dt)])
        except Exception:
            return False

        if df_new is None or df_new.empty:
            return False

        # Build the working datetime column for the new rows
        try:
            df_new["__dt_iso"] = parse_series_to_local_naive(df_new[self._src_datetime_col])
        except Exception:
            df_new["__dt_iso"] = pd.to_datetime(df_new.get(self._src_datetime_col), errors="coerce")

        # Merge + keep ordering stable
        try:
            self.df = pd.concat([self.df, df_new], ignore_index=True)
            if "__dt_iso" in self.df.columns:
                self.df = self.df.sort_values(by="__dt_iso", kind="stable").reset_index(drop=True)

            mx = self.df["__dt_iso"].dropna() if "__dt_iso" in self.df.columns else pd.Series(dtype="datetime64[ns]")
            if not mx.empty:
                self._last_loaded_dt = pd.Timestamp(mx.max())
            if self._hist_times is not None and "__dt_iso" in df_new.columns:
                self._hist_times = pd.concat([self._hist_times, df_new["__dt_iso"].dropna()], ignore_index=True)
            self._trim_window()
        except Exception:
            return False

        # Light UI refresh (no teardown)
        try:
            self._refresh_overview()
        except Exception:
            pass
        try:
            for b in (self.overview_board, self.charts_board):
                if b:
                    b.refresh_all()
        except Exception:
            pass
        try:
            if hasattr(self, "alerts_tab") and hasattr(self.alerts_tab, "refresh"):
                self.alerts_tab.refresh()
        except Exception:
            pass

        return True

    def init_ui(self):
        outer_layout = QVBoxLayout(self)
        self.inner_tabs = QTabWidget(self)

        # ===== Project overview =====
        overview_tab = QWidget(self)
        overview_v = QVBoxLayout(overview_tab)

        dates = QGridLayout()
        self.ov_start_val = QLabel("—")
        self.ov_now_val = QLabel("—")
        self.ov_last_val = QLabel("—")
        self.ov_since_val = QLabel("—")

        dates.addWidget(QLabel("Start date:"), 0, 0);
        dates.addWidget(self.ov_start_val, 0, 1)
        # Removed the explicit UTC offset label here
        dates.addWidget(QLabel("Current date:"), 0, 2);
        dates.addWidget(self.ov_now_val, 0, 3)

        dates.addWidget(QLabel("Last data received:"), 1, 0);
        dates.addWidget(self.ov_last_val, 1, 1)
        dates.addWidget(QLabel("Time since last email/avg:"), 1, 2);
        dates.addWidget(self.ov_since_val, 1, 3)

        self.ov_avail_val = QLabel("—")
        dates.addWidget(QLabel("Data availability (since start):"), 2, 0)
        dates.addWidget(self.ov_avail_val, 2, 1)
        btn_auto = QToolButton(overview_tab)
        btn_auto.setText("Auto-build charts")
        btn_auto.setToolTip("Add battery voltage, data availability and position charts to this overview "
                            "(only when it is empty).")
        btn_auto.clicked.connect(self._on_auto_build_clicked)
        dates.addWidget(btn_auto, 2, 3, alignment=Qt.AlignmentFlag.AlignRight)

        overview_v.addLayout(dates)

        ov_container, self.overview_board, self._overview_overlay = self._build_board_with_overlay()
        overview_v.addWidget(ov_container, 1)

        # ===== Charts =====
        charts_tab = QWidget(self)
        charts_v = QVBoxLayout(charts_tab)

        filters = self._build_filters_widget(charts_tab)
        charts_v.addWidget(filters)

        charts_container, self.charts_board, self._charts_overlay = self._build_board_with_overlay()
        charts_v.addWidget(charts_container, 1)

        # Alerts engine (hidden — not added as a visible tab; managed via Summary page)
        self.alerts_tab = AlertsTab(self, self.db_path, logger=None)

        self.inner_tabs.addTab(overview_tab, "Project overview")
        self.inner_tabs.addTab(charts_tab, "Charts")

        # Trailing “＋” tab
        self.plus_tab = QWidget(self)
        self.inner_tabs.addTab(self.plus_tab, "＋")
        self.inner_tabs.currentChanged.connect(self._maybe_add_new_tab)

        outer_layout.addWidget(self.inner_tabs)
        self.setLayout(outer_layout)

        self.init_timer()
        self.update_time_labels()
        self._refresh_overview()
        self.shade_calendar_dates()
        self._update_availability()

    def _build_board_with_overlay(self):
        container = QWidget()
        stack = QStackedLayout(container)
        stack.setStackingMode(QStackedLayout.StackingMode.StackAll)

        host = QWidget()
        host_v = QVBoxLayout(host)
        host_v.setContentsMargins(0, 0, 0, 0)

        board = None
        try:
            board = ChartBoard(
                get_df=lambda: self.filter_df_by_datetime(),
                columns=list(self.df.columns),
                get_df_full=lambda: self.df,
                parent=host,
            )
            if hasattr(board, "disable_builtin_empty_message"):
                board.disable_builtin_empty_message()
            # let the chart board shrink freely
            board.setMinimumSize(0, 0)
            board.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            host_v.addWidget(board)
        except Exception as e:
            err = QLabel(f"ChartBoard failed to load:\n{e}")
            host_v.addWidget(err)

        overlay = _BoardOverlay(
            on_add_chart_center=(lambda: board._add_chart_dialog()) if board else None,
            on_add_edge={
                "up": (lambda: board.add_panel("up")) if board else None,
                "down": (lambda: board.add_panel("down")) if board else None,
                "left": (lambda: board.add_panel("left")) if board else None,
                "right": (lambda: board.add_panel("right")) if board else None,
            },
            on_move_edge={
                "left": (lambda: board.move_focused("left")) if board else None,
                "right": (lambda: board.move_focused("right")) if board else None,
                "up": (lambda: board.move_focused("up")) if board else None,
                "down": (lambda: board.move_focused("down")) if board else None,
            },
        )
        overlay.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        overlay.setMinimumHeight(100)  # was 280; allow the page to get smaller

        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.NoFrame)
        fvl = QVBoxLayout(frame)
        fvl.setContentsMargins(0, 0, 0, 0)
        fvl.addWidget(overlay)

        stack.addWidget(host)
        stack.addWidget(frame)

        self._sync_overlay_visibility(board, stack, overlay)
        if board and hasattr(board, "changed"):
            board.changed.connect(lambda: self._sync_overlay_visibility(board, stack, overlay))

        container.setMinimumSize(0, 0)
        container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        return container, board, overlay

    def _sync_overlay_visibility(self, board: ChartBoard | None, _stack: QStackedLayout,
                                 overlay: _BoardOverlay | None = None):
        try:
            if not board:
                if overlay: overlay.set_empty(True)
                return
            state = board.export_state()
            has_any = False
            if isinstance(state, dict):
                if "charts" in state and isinstance(state["charts"], list):
                    has_any = len(state["charts"]) > 0
                elif "rows" in state and isinstance(state["rows"], list):
                    has_any = any(len(r.get("charts", [])) > 0 for r in state["rows"])
            if overlay: overlay.set_empty(not has_any)
        except Exception:
            if overlay: overlay.set_empty(True)

    def _build_filters_widget(self, parent: QWidget):
        box = QGroupBox("Filters", parent)
        h = QHBoxLayout(box)

        self.start_date_edit = QDateEdit(parent); self.start_date_edit.setCalendarPopup(True)
        self.end_date_edit   = QDateEdit(parent); self.end_date_edit.setCalendarPopup(True)

        if self.start_datetime is not None and pd.notna(self.start_datetime):
            sd = QDate(self.start_datetime.year, self.start_datetime.month, self.start_datetime.day)
            self.start_date_edit.setDate(sd)
        if self.end_datetime is not None and pd.notna(self.end_datetime):
            ed = QDate(self.end_datetime.year, self.end_datetime.month, self.end_datetime.day)
            self.end_date_edit.setDate(ed)

        self.start_time_slider = QSlider(Qt.Orientation.Horizontal, parent)
        self.start_time_slider.setRange(0, 86399); self.start_time_slider.setValue(0)
        self.end_time_slider = QSlider(Qt.Orientation.Horizontal, parent)
        self.end_time_slider.setRange(0, 86399); self.end_time_slider.setValue(86399)
        self.start_time_label = QLabel("00:00:00", parent)
        self.end_time_label = QLabel("23:59:59", parent)

        h.addWidget(QLabel("Start Date:", parent)); h.addWidget(self.start_date_edit)
        h.addWidget(QLabel("Start Time:", parent)); h.addWidget(self.start_time_slider); h.addWidget(self.start_time_label)
        h.addSpacing(12)
        h.addWidget(QLabel("End Date:", parent)); h.addWidget(self.end_date_edit)
        h.addWidget(QLabel("End Time:", parent)); h.addWidget(self.end_time_slider); h.addWidget(self.end_time_label)
        h.addSpacing(12)
        avail = QLabel("Availability: —", parent)
        avail.setToolTip("Readings received / expected between the start and end above "
                         "(from the first reading, up to now).")
        h.addWidget(avail)
        self._avail_labels.append(avail)

        self.start_date_edit.dateChanged.connect(self.on_date_time_changed)
        self.end_date_edit.dateChanged.connect(self.on_date_time_changed)
        self.start_time_slider.valueChanged.connect(self.on_time_slider_changed)
        self.end_time_slider.valueChanged.connect(self.on_time_slider_changed)
        return box

    def _maybe_add_new_tab(self, index: int):
        if self.inner_tabs is None:
            return
        if index != self.inner_tabs.count() - 1:
            return
        name, ok = QInputDialog.getText(self, "New tab", "Tab name:")
        if not ok or not name.strip():
            self.inner_tabs.setCurrentIndex(0)
            return
        tab_name = name.strip()

        tab = QWidget(self)
        v = QVBoxLayout(tab)
        filters_box = self._build_filters_widget(tab)
        v.addWidget(filters_box)
        container, board, _overlay = self._build_board_with_overlay()
        v.addWidget(container, 1)

        if board:
            self.extra_tabs.append((tab_name, board))

        plus_idx = self.inner_tabs.count() - 1
        self.inner_tabs.insertTab(plus_idx, tab, tab_name)
        self.inner_tabs.setCurrentIndex(plus_idx)

    def _cleanup(self, *_):
        if self.timer is not None:
            try:
                self.timer.stop()
            except Exception:
                pass
            self.timer = None

        for w in (self.start_date_edit, self.end_date_edit, self.start_time_slider, self.end_time_slider):
            if self._alive(w):
                try:
                    w.disconnect()
                except Exception:
                    pass

        self.start_date_edit = None
        self.end_date_edit = None
        self.start_time_slider = None
        self.end_time_slider = None
        self.start_time_label = None
        self.end_time_label = None
        self.ov_start_val = None
        self.ov_now_val = None
        self.ov_last_val = None
        self.ov_since_val = None
        self.overview_board = None
        self.charts_board = None
        self.inner_tabs = None

    def _detect_datetime_column(self):
        name, parsed = self._choose_best_datetime_column()
        if name is None or parsed is None or parsed.notna().sum() == 0:
            self.datetime_col = None
            self._src_datetime_col = None
            self._last_loaded_dt = None
            return

        self._src_datetime_col = name  # NEW
        self.df["__dt_iso"] = parsed
        self.datetime_col = "__dt_iso"

        try:
            non_na = parsed.dropna()
            if not non_na.empty:
                self.start_datetime = non_na.min()
                self.end_datetime = non_na.max()
                self._last_loaded_dt = pd.Timestamp(non_na.max())
        except Exception:
            pass

    def init_timer(self):
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._refresh_overview)
        # Only run the timer when the tab is actually visible
        if self.isVisible():
            self.timer.start()

    def reload_df_light(self):
        """
        Reload this table's DataFrame and refresh UI widgets/boards
        without tearing down/recreating the tab.
        """
        days = memory_days()
        if not self._user_extended:
            self._loaded_since = pd.Timestamp.now().normalize() - pd.Timedelta(days=days) if days else None
        self._last_full_reload = time.time()
        self._hist_times = None
        try:
            new_df = self.load_data()
        except Exception:
            new_df = pd.DataFrame()

        self.df = new_df if isinstance(new_df, pd.DataFrame) else pd.DataFrame()

        # Re-detect datetime column + date bounds (used by filters/labels)
        self._detect_datetime_column()

        # Refresh overview labels + calendars
        try:
            self.update_time_labels()
        except Exception:
            pass
        try:
            self._refresh_overview()
        except Exception:
            pass
        try:
            self.shade_calendar_dates()
        except Exception:
            pass
        self._update_availability()

        # Refresh boards if present
        for b in (self.overview_board, self.charts_board):
            try:
                if b:
                    b.refresh_all()
            except Exception:
                pass

        # Nudge Alerts tab if it exposes a refresh hook
        try:
            if hasattr(self, "alerts_tab") and hasattr(self.alerts_tab, "refresh"):
                self.alerts_tab.refresh()
        except Exception:
            pass

    def showEvent(self, e):
        super().showEvent(e)
        try:
            if self.timer and not self.timer.isActive():
                self.timer.start()
        except Exception:
            pass

    def hideEvent(self, e):
        super().hideEvent(e)
        try:
            if self.timer and self.timer.isActive():
                self.timer.stop()
        except Exception:
            pass

    @staticmethod
    def _format_timedelta(td: Optional[datetime.timedelta]) -> str:
        if td is None:
            return "—"
        total = int(td.total_seconds())
        if total < 0:
            total = 0
        days, rem = divmod(total, 86400)
        hours, rem = divmod(rem, 3600)
        minutes, seconds = divmod(rem, 60)
        if days > 0:
            return f"{days}d {hours:02}:{minutes:02}:{seconds:02}"
        return f"{hours:02}:{minutes:02}:{seconds:02}"

    def _to_local_naive_dt(self, ts_like) -> datetime.datetime:
        ts = pd.Timestamp(ts_like)
        # If tz-aware, convert to local then drop tz info
        if ts.tzinfo is not None or getattr(ts, "tz", None) is not None:
            try:
                ts = ts.tz_convert(_local_tzinfo())
            except Exception:
                try:
                    ts = ts.tz_localize("UTC").tz_convert(_local_tzinfo())
                except Exception:
                    pass
            try:
                ts = ts.tz_localize(None)
            except Exception:
                pass
        return ts.to_pydatetime()

    def _refresh_overview(self):
        if not (self._alive(self.ov_start_val) and self._alive(self.ov_now_val) and self._alive(self.ov_last_val)):
            return

        # Pull times
        if self.datetime_col and self.datetime_col in self.df.columns:
            times = self.df[self.datetime_col].dropna()
        else:
            times = pd.Series(dtype="datetime64[ns]")

        now_local = datetime.datetime.now()
        self.ov_now_val.setText(now_local.strftime("%Y-%m-%d %H:%M:%S"))

        if not times.empty:
            try:
                hist = self._history_times() if self._windowed else times
                first_py = self._to_local_naive_dt(hist.min() if not hist.empty else times.min())
                last_py = self._to_local_naive_dt(times.max())
            except Exception:
                # Fallback: treat as naive
                first_py = pd.Timestamp(times.min()).to_pydatetime()
                last_py = pd.Timestamp(times.max()).to_pydatetime()

            self.ov_start_val.setText(first_py.strftime("%Y-%m-%d %H:%M:%S"))
            self.ov_last_val.setText(last_py.strftime("%Y-%m-%d %H:%M:%S"))

            # Safe subtraction (both are local & naive)
            since_td = now_local - last_py

            # Average gap between samples (if we have ≥2 points)
            avg_td = None
            try:
                diffs = times.sort_values().diff().dropna()
                if not diffs.empty:
                    mean_td = diffs.mean()
                    # pandas Timedelta -> python timedelta
                    avg_td = (mean_td.to_pytimedelta()
                              if hasattr(mean_td, "to_pytimedelta")
                              else datetime.timedelta(seconds=float(mean_td.total_seconds())))
            except Exception:
                avg_td = None

            if self._alive(self.ov_since_val):
                self.ov_since_val.setText(f"{self._format_timedelta(since_td)} / {self._format_timedelta(avg_td)}")
            if time.time() - self._avail_overview_at > 60:
                self._update_availability(window=False)
        else:
            self.ov_start_val.setText("—")
            self.ov_last_val.setText("—")
            if self._alive(self.ov_since_val):
                self.ov_since_val.setText("— / —")

    def on_date_time_changed(self):
        if not (self._alive(self.start_date_edit) and self._alive(self.end_date_edit)):
            return
        try:
            self._extend_window_to(self.get_datetime_from_widgets()[0])
        except Exception:
            pass
        self.update_time_labels()
        self._update_availability(overview=False)
        for b in (self.charts_board, self.overview_board):
            if b:
                try: b.refresh_all()
                except Exception: pass

    def on_time_slider_changed(self):
        if not (self._alive(self.start_time_slider) and self._alive(self.end_time_slider)):
            return
        self.update_time_labels()
        self._update_availability(overview=False)
        for b in (self.charts_board, self.overview_board):
            if b:
                try: b.refresh_all()
                except Exception: pass

    def update_time_labels(self):
        if not (self._alive(self.start_time_slider) and self._alive(self.end_time_slider)):
            return
        start_secs = self.start_time_slider.value()
        end_secs = self.end_time_slider.value()
        if end_secs < start_secs and self._alive(self.end_time_slider):
            self.end_time_slider.setValue(start_secs)
            end_secs = start_secs
        if self._alive(self.start_time_label):
            self.start_time_label.setText(QTime(0, 0).addSecs(start_secs).toString("HH:mm:ss"))
        if self._alive(self.end_time_label):
            self.end_time_label.setText(QTime(0, 0).addSecs(end_secs).toString("HH:mm:ss"))

    def get_datetime_from_widgets(self):
        if self._alive(self.start_date_edit):
            start_date = self.start_date_edit.date()
        else:
            start_date = QDate.currentDate()
        if self._alive(self.end_date_edit):
            end_date = self.end_date_edit.date()
        else:
            end_date = QDate.currentDate()

        start_secs = self.start_time_slider.value() if self._alive(self.start_time_slider) else 0
        end_secs = self.end_time_slider.value() if self._alive(self.end_time_slider) else 86399
        start_dt = QDateTime(start_date, QTime(0, 0).addSecs(start_secs))
        end_dt = QDateTime(end_date, QTime(0, 0).addSecs(end_secs))
        return start_dt.toPyDateTime(), end_dt.toPyDateTime()

    def filter_df_by_datetime(self) -> pd.DataFrame:
        if self.df.empty or not self.datetime_col or self.datetime_col not in self.df.columns:
            return self.df
        start_dt, end_dt = self.get_datetime_from_widgets()
        col = self.df[self.datetime_col]
        mask = col.between(start_dt, end_dt, inclusive="both")
        return self.df.loc[mask].copy()

    def shade_calendar_dates(self):
        if not (self._alive(self.start_date_edit) and self._alive(self.end_date_edit)):
            return
        if not self.datetime_col or self.df.empty or self.datetime_col not in self.df.columns:
            return

        dt = self.df[self.datetime_col].dropna()
        if dt.empty:
            return

        data_dates = set(dt.dt.date)
        fmt_no_data = QTextCharFormat(); fmt_no_data.setBackground(QBrush(QColor(200, 200, 200)))
        fmt_with_data = QTextCharFormat(); fmt_with_data.setBackground(QBrush(QColor(144, 238, 144)))

        min_date = min(data_dates); max_date = max(data_dates)
        current_date = min_date
        while current_date <= max_date:
            qd = QDate(current_date.year, current_date.month, current_date.day)
            fmt = fmt_with_data if current_date in data_dates else fmt_no_data
            try:
                self.start_date_edit.calendarWidget().setDateTextFormat(qd, fmt)
                self.end_date_edit.calendarWidget().setDateTextFormat(qd, fmt)
            except Exception:
                break
            current_date += datetime.timedelta(days=1)

    # ---------------- Data availability ----------------
    def availability(self, start=None, end=None):
        """utils.availability.Availability for [start, end] (None = since the first reading / up to now)."""
        if self.df is None or self.df.empty or not self.datetime_col or self.datetime_col not in self.df.columns:
            return None
        ts = self._history_times()
        iv, src = _av.interval_for(self.table_name, ts)
        return _av.compute(ts, start=start, end=end, interval_s=iv, interval_source=src)

    def _update_availability(self, overview: bool = True, window: bool = True):
        try:
            if window:
                labels = [l for l in self._avail_labels if self._alive(l)]
                self._avail_labels = labels
                if labels:
                    s, e = self.get_datetime_from_widgets()
                    a = self.availability(s, e)
                    for l in labels:
                        l.setText(f"Availability: {a.text()}" if a else "Availability: —")
                        l.setToolTip(a.tooltip() if a else "Not enough data to work out the expected interval.")
                        l.setStyleSheet(_avail_pill_css(a))
            if overview and self._alive(self.ov_avail_val):
                a = self.availability()
                self._avail_overview_at = time.time()
                self.ov_avail_val.setText(
                    f"{a.text()}  ({a.received:,}/{a.expected:,}, every {_av.fmt_interval(a.interval_s)})" if a else "—")
                self.ov_avail_val.setToolTip(a.tooltip() if a else "")
                self.ov_avail_val.setStyleSheet(_avail_pill_css(a))
        except Exception:
            pass

    # ---------------- Auto-build charts ----------------
    def auto_build_charts(self) -> bool:
        """Fill an EMPTY Project overview with battery, availability and position charts. True if built."""
        board = self.overview_board
        if board is None or board.has_charts():
            return False
        from utils.charts import ChartSpec, REGISTRY
        cols = list(self.df.columns)
        meta = {"id", "subject", "sender", "received_time", "__dt_iso"}
        row1 = []
        batt = [c for c in cols if is_battery_column(c) and c.lower() not in meta]
        if batt and "__dt_iso" in cols and "XY" in REGISTRY:
            p = REGISTRY["XY"].default_payload(cols, lambda: self.df)
            base = dict(p["series"][0])
            p["title"] = "Battery voltages"
            p["x_col"] = "__dt_iso"
            p["series"] = [dict(base, y_col=c, label=c) for c in batt]
            p["y_left_label"] = "V"
            p["nan_sentinels"] = [0.0, 9999.0, -9999.0]
            row1.append(ChartSpec(id=str(uuid.uuid4()), chart_kind="XY", title="Battery voltages", payload=p))
        if "Availability" in REGISTRY:
            p = REGISTRY["Availability"].default_payload(cols, lambda: self.df)
            row1.append(ChartSpec(id=str(uuid.uuid4()), chart_kind="Availability", title="Data availability",
                                  payload=p))
        board.add_specs_row(row1)
        ll = find_latlon_columns(cols)
        if ll and "GIS" in REGISTRY:
            p = REGISTRY["GIS"].default_payload(cols, lambda: self.df)
            p["lat_col"], p["lon_col"] = ll[0], ll[1]
            p["title"] = "Position"
            try:
                lat = pd.to_numeric(self.df[ll[0]], errors="coerce").abs()
                lat = lat[(lat > 0) & (lat < 9000)]
                if not lat.empty and float(lat.median()) > 90:
                    p["coord_input_format"] = "DM"      # NMEA ddmm.mmmm
            except Exception:
                pass
            board.add_specs_row([ChartSpec(id=str(uuid.uuid4()), chart_kind="GIS", title="Position", payload=p)])
        try:
            self._sync_overlay_visibility(board, None, getattr(self, "_overview_overlay", None))
        except Exception:
            pass
        return board.has_charts()

    def _on_auto_build_clicked(self):
        if self.overview_board is not None and self.overview_board.has_charts():
            QMessageBox.information(self, "Auto-build charts",
                                    "This overview already has charts. Remove them first to auto-build.")
            return
        self.auto_build_charts()

    # Persistence (per-tab boards)
    def export_charts_settings(self) -> dict:
        payload = {"overview": {}, "charts": {}, "extra": []}
        try:
            if self.overview_board: payload["overview"] = self.overview_board.export_state()
        except Exception: pass
        try:
            if self.charts_board: payload["charts"] = self.charts_board.export_state()
        except Exception: pass
        for name, board in getattr(self, "extra_tabs", []):
            try: payload["extra"].append({"name": name, "state": board.export_state()})
            except Exception: pass
        return payload

    def import_charts_settings(self, data: dict):
        if not data: return
        if isinstance(data, dict) and ("rows" in data or "row_sizes" in data) and "charts" not in data:
            try:
                if self.charts_board: self.charts_board.import_state(data)
            except Exception: pass
            return

        ov = data.get("overview"); ch = data.get("charts"); extra = data.get("extra") or []
        try:
            if ov is not None and self.overview_board: self.overview_board.import_state(ov)
        except Exception: pass
        try:
            if ch is not None and self.charts_board: self.charts_board.import_state(ch)
        except Exception: pass

        for item in extra:
            try:
                tab_name = (item.get("name") or "Custom").strip() or "Custom"
                state = item.get("state") or {}
                tab = QWidget(self); v = QVBoxLayout(tab)
                filters_box = self._build_filters_widget(tab); v.addWidget(filters_box)
                container, board, _overlay = self._build_board_with_overlay(); v.addWidget(container, 1)
                if board:
                    try: board.import_state(state)
                    except Exception: pass
                    self.extra_tabs.append((tab_name, board))
                plus_idx = self.inner_tabs.count() - 1
                self.inner_tabs.insertTab(plus_idx, tab, tab_name)
            except Exception:
                continue


# ---------------- SummaryTab (all projects in one dashboard) ----------------
class SummaryTab(QWidget):
    """
    Slim Summary:
      • Global date/time filters
      • Scrollable grid of per-project dashboard cards (First/Last/Count/Last Lat-Lon)

    Removed:
      – header 'Start/Current/Last' row
      – editable projects table
      – unified ChartBoard

    Notes:
      – Reads only likely datetime + lat/lon columns per table.
      – Rebuilds cards when filters change (debounced).
      – Entire page is in a QScrollArea (fully scrollable).
    """

    def __init__(self, db_path: str):
        super().__init__()
        self.db_path = db_path

        # filter widgets
        self.start_date_edit: QDateEdit | None = None
        self.end_date_edit: QDateEdit | None = None
        self.start_time_slider: QSlider | None = None
        self.end_time_slider: QSlider | None = None
        self.start_time_label: QLabel | None = None
        self.end_time_label: QLabel | None = None

        # cards container
        self.cards_box: QGroupBox | None = None
        self.cards_layout: QGridLayout | None = None

        # debounce for rebuilds
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(150)
        self._debounce.timeout.connect(self._rebuild_cards)

        # build UI
        self._init_ui()

    # NEW: public refresh hook used by ProjectsView DB watcher
    def refresh(self):
        try:
            self._rebuild_cards()
        except Exception:
            pass

    # ---------- UI ----------
    def _init_ui(self):
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        # Filters only
        filters_box = self._build_filters_widget(content)
        root.addWidget(filters_box)

        # Cards grid
        self.cards_box = QGroupBox("Project dashboards", content)
        self.cards_layout = QGridLayout(self.cards_box)
        self.cards_layout.setHorizontalSpacing(16)
        self.cards_layout.setVerticalSpacing(12)
        root.addWidget(self.cards_box, 1)
        root.addStretch(1)

        scroll.setWidget(content)

        outer = QVBoxLayout(self)
        outer.addWidget(scroll)

        # initial build
        self._rebuild_cards()
        self._shade_calendar_dates()

    def _build_filters_widget(self, parent: QWidget):
        box = QGroupBox("Filters", parent)
        h = QHBoxLayout(box)

        self.start_date_edit = QDateEdit(parent); self.start_date_edit.setCalendarPopup(True)
        self.end_date_edit   = QDateEdit(parent); self.end_date_edit.setCalendarPopup(True)

        today = QDate.currentDate()
        self.start_date_edit.setDate(today)
        self.end_date_edit.setDate(today)

        self.start_time_slider = QSlider(Qt.Orientation.Horizontal, parent)
        self.start_time_slider.setRange(0, 86399); self.start_time_slider.setValue(0)
        self.end_time_slider = QSlider(Qt.Orientation.Horizontal, parent)
        self.end_time_slider.setRange(0, 86399); self.end_time_slider.setValue(86399)
        self.start_time_label = QLabel("00:00:00", parent)
        self.end_time_label = QLabel("23:59:59", parent)

        h.addWidget(QLabel("Start Date:", parent)); h.addWidget(self.start_date_edit)
        h.addWidget(QLabel("Start Time:", parent)); h.addWidget(self.start_time_slider); h.addWidget(self.start_time_label)
        h.addSpacing(12)
        h.addWidget(QLabel("End Date:", parent)); h.addWidget(self.end_date_edit)
        h.addWidget(QLabel("End Time:", parent)); h.addWidget(self.end_time_slider); h.addWidget(self.end_time_label)

        self.start_date_edit.dateChanged.connect(self._filters_changed)
        self.end_date_edit.dateChanged.connect(self._filters_changed)
        self.start_time_slider.valueChanged.connect(self._filters_changed)
        self.end_time_slider.valueChanged.connect(self._filters_changed)
        return box

    def _filters_changed(self, *_):
        self._update_time_labels()
        self._debounce.start()

    def _update_time_labels(self):
        if not self.start_time_slider or not self.end_time_slider: return
        start_secs = self.start_time_slider.value()
        end_secs = self.end_time_slider.value()
        if end_secs < start_secs:
            self.end_time_slider.setValue(start_secs)
            end_secs = start_secs
        if self.start_time_label:
            self.start_time_label.setText(QTime(0, 0).addSecs(start_secs).toString("HH:mm:ss"))
        if self.end_time_label:
            self.end_time_label.setText(QTime(0, 0).addSecs(end_secs).toString("HH:mm:ss"))

    def _get_widget_dt_range(self):
        sd = self.start_date_edit.date() if self.start_date_edit else QDate.currentDate()
        ed = self.end_date_edit.date() if self.end_date_edit else QDate.currentDate()
        ss = self.start_time_slider.value() if self.start_time_slider else 0
        es = self.end_time_slider.value() if self.end_time_slider else 86399
        start_dt = QDateTime(sd, QTime(0, 0).addSecs(ss)).toPyDateTime()
        end_dt   = QDateTime(ed, QTime(0, 0).addSecs(es)).toPyDateTime()
        return start_dt, end_dt

    # ---------- Cards ----------
    def _rebuild_cards(self):
        if not self.cards_layout: return
        while self.cards_layout.count():
            it = self.cards_layout.takeAt(0)
            w = it.widget()
            if w: w.deleteLater()

        start_dt, end_dt = self._get_widget_dt_range()
        row = col = 0
        max_cols = 2

        for t in _list_user_tables(self.db_path):
            card = self._make_project_card(t, start_dt, end_dt)
            self.cards_layout.addWidget(card, row, col)
            col += 1
            if col >= max_cols:
                col = 0; row += 1

    def _make_project_card(self, table_name: str, start_dt, end_dt) -> QGroupBox:
        df = self._read_minimal_df(table_name)
        start_s = end_s = "—"; count = 0; lat = lon = None

        if not df.empty:
            name, parsed = self._choose_best_datetime_column_for_df(df)
            if name is not None and parsed is not None:
                dff = df.copy()
                dff["__dt_iso_tmp"] = parsed
                dff = dff.dropna(subset=["__dt_iso_tmp"])
                if not dff.empty:
                    mask = dff["__dt_iso_tmp"].between(start_dt, end_dt, inclusive="both")
                    dff = dff.loc[mask]
                    if not dff.empty:
                        count = int(dff.shape[0])
                        start_s = dff["__dt_iso_tmp"].min().strftime("%Y-%m-%d %H:%M:%S")
                        end_s   = dff["__dt_iso_tmp"].max().strftime("%Y-%m-%d %H:%M:%S")
                        lat, lon = _last_known_lat_lon(dff, "__dt_iso_tmp")

        box = QGroupBox(table_name, self)
        g = QGridLayout(box)
        def add_row(r, label, value):
            g.addWidget(QLabel(label), r, 0)
            v = QLabel(value); v.setStyleSheet("font-weight:600;")
            g.addWidget(v, r, 1)

        add_row(0, "First:",  start_s)
        add_row(1, "Last:",   end_s)
        add_row(2, "Count:",  f"{count}")
        add_row(3, "Lat/Lon:", "" if lat is None or lon is None else f"{lat:.5f}, {lon:.5f}")
        return box

    def _read_minimal_df(self, table_name: str) -> pd.DataFrame:
        cand_dt  = ["received_time", "timestamp", "datetime", "time", "date"]
        cand_lat = ["lat", "latitude", "lat_dd", "lat_deg"]
        cand_lon = ["lon", "longitude", "long", "lon_dd", "lon_deg"]

        try:
            conn = _connect_sqlite_robust(self.db_path)
            cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table_name}")').fetchall()]
            lower = {c.lower(): c for c in cols}

            sel = []
            for c in cand_dt:
                if c in lower: sel.append(lower[c]); break
            for c in cand_lat:
                if c in lower: sel.append(lower[c]); break
            for c in cand_lon:
                if c in lower: sel.append(lower[c]); break
            if not sel:
                sel = cols[:1]

            sql = f'SELECT {", ".join(f"""\"{c}\"""" for c in sel)} FROM "{table_name}"'
            df = pd.read_sql_query(sql, conn)
            conn.close()
            return df
        except Exception:
            return pd.DataFrame()

    # ---- date parsing helpers (reused) ----
    def _parse_dt_flex_best(self, s: pd.Series) -> pd.Series:
        raw = s.astype("string", copy=False)
        cands = []
        try:
            cands.append(pd.to_datetime(raw, errors="coerce", utc=True))
        except Exception:
            pass
        try:
            cands.append(pd.to_datetime(raw, errors="coerce", dayfirst=True, utc=True))
        except Exception:
            pass
        try:
            cands.append(pd.to_datetime(raw, errors="coerce", dayfirst=True, utc=True, format="mixed"))
        except Exception:
            cands.append(pd.to_datetime(raw, errors="coerce", dayfirst=True, utc=True))
        for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M",
                    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                    "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M"):
            try:
                cands.append(pd.to_datetime(raw, format=fmt, errors="coerce", utc=True))
            except Exception:
                pass

        def score(x: pd.Series) -> int:
            return int(x.notna().sum())

        best = max(cands, key=score)

        try:
            best = best.dt.tz_convert(_local_tzinfo()).dt.tz_localize(None)
        except Exception:
            try:
                best = best.dt.tz_localize(None)
            except Exception:
                pass

        return pd.to_datetime(best, errors="coerce")

    def _choose_best_datetime_column_for_df(self, df: pd.DataFrame) -> tuple[Optional[str], Optional[pd.Series]]:
        if df.empty: return None, None
        preferred = ["received_time", "timestamp", "datetime", "time", "date"]
        cols = list(df.columns)
        trial = []
        if cols: trial.append(cols[0])
        lower_map = {c.lower(): c for c in cols}
        for name in preferred:
            if name in lower_map and lower_map[name] not in trial:
                trial.append(lower_map[name])
        trial += [c for c in cols if pd.api.types.is_datetime64_any_dtype(df[c]) and c not in trial]
        trial += [c for c in cols if c not in trial]

        best_col = None
        best_series = None
        best_ok = -1
        for c in trial:
            s = df[c]
            parsed = s if pd.api.types.is_datetime64_any_dtype(s) else self._parse_dt_flex_best(s)
            ok = int(parsed.notna().sum())
            if ok > best_ok:
                best_ok = ok; best_col = c; best_series = parsed
        if best_series is None or best_ok <= 0:
            return None, None
        return best_col, best_series

    def _shade_calendar_dates(self):
        # Optional: mark today just so calendars aren't blank
        try:
            fmt_with_data = QTextCharFormat(); fmt_with_data.setBackground(QBrush(QColor(144, 238, 144)))
            today = QDate.currentDate()
            if self.start_date_edit: self.start_date_edit.calendarWidget().setDateTextFormat(today, fmt_with_data)
            if self.end_date_edit:   self.end_date_edit.calendarWidget().setDateTextFormat(today, fmt_with_data)
        except Exception:
            pass


# ---------------- ProjectsView (vertical list + pages, horizontal labels) ----------------

class ProjectsView(QWidget):
    def __init__(self, db_path: str):
        super().__init__()
        self.db_path = os.path.abspath(db_path)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setHandleWidth(10)
        root.addWidget(self.splitter)

        # Left panel
        left_panel = QWidget(self)
        left_v = QVBoxLayout(left_panel)
        left_v.setContentsMargins(8, 8, 8, 8)
        left_v.setSpacing(6)

        head_row = QHBoxLayout()
        header = QLabel("Projects", left_panel)
        header.setStyleSheet("font-weight: 600;")
        head_row.addWidget(header)
        head_row.addStretch(1)
        self.btn_groups = QToolButton(left_panel)
        self.btn_groups.setText("Groups…")
        self.btn_groups.setToolTip("Projects are grouped by their Outlook folder (e.g. SEAI, Magnora). "
                                   "Click to move a project to another group.")
        self.btn_groups.clicked.connect(self._edit_groups)
        head_row.addWidget(self.btn_groups)
        left_v.addLayout(head_row)

        self.list = QListWidget(left_panel)
        self.list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.list.setUniformItemSizes(False)
        self.list.setWordWrap(True)
        self.list.setAlternatingRowColors(False)   # section headers + groups read better without stripes
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setMinimumWidth(1)
        left_v.addWidget(self.list, 1)

        left_panel.setMinimumWidth(80)
        left_panel.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Expanding)

        # Right side (pages)
        self.pages = QStackedWidget(self)
        self.pages.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.pages.setMinimumSize(1, 1)

        self.splitter.addWidget(left_panel)
        self.splitter.addWidget(self.pages)
        self.splitter.setChildrenCollapsible(True)
        self.splitter.setCollapsible(0, True)
        self.splitter.setCollapsible(1, True)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([280, 1000])

        # Long names & init
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.list.setTextElideMode(Qt.TextElideMode.ElideNone)

        self.summary_page = None
        self.group_pages: dict = {}
        self._item_pages: dict = {}

        # ⬇️ Build pages now (after widgets exist)
        # in ProjectsView.__init__
        try:
            self._rebuild_with_retry()
        except Exception as e:
            tb = traceback.format_exc(limit=8)
            # Keep the original error; don’t force errno 22
            raise RuntimeError(
                f"ProjectsView initial build failed ({type(e).__name__}): {e}\n{tb}"
            ) from e

        self.list.currentRowChanged.connect(self._on_list_row)
        self.list.itemClicked.connect(self._on_item_clicked)
        self._select_first()

        self.setLayout(root)

        self._flags_timer = QTimer(self)
        self._flags_timer.setInterval(5000)
        self._flags_timer.timeout.connect(self._refresh_project_flags)
        self._flags_timer.start()
        self._refresh_project_flags()
        self._count_flagged_fn = self._resolve_count_flagged()

        # NEW: DB mtime watcher -> incremental ingest only new datapoints
        self._db_mtime = 0.0
        self._db_watch = QTimer(self)
        self._db_watch.setInterval(1500)  # "live" without thrashing
        self._db_watch.timeout.connect(self._on_db_watch_tick)
        self._db_watch.start()

    def _on_db_watch_tick(self):
        try:
            m = os.path.getmtime(self.db_path)
        except Exception:
            return

        if m <= float(self._db_mtime or 0.0):
            return

        self._db_mtime = float(m)

        # Per-table incremental ingest
        for _name, tab in self.iter_tables():
            try:
                if hasattr(tab, "ingest_new_rows"):
                    tab.ingest_new_rows()
            except Exception:
                pass
        self._mark_groups_dirty()

        # Summary refresh (if supported)
        try:
            if getattr(self, "summary_page", None):
                if hasattr(self.summary_page, "refresh"):
                    self.summary_page.refresh()
                elif hasattr(self.summary_page, "_rebuild_cards"):
                    self.summary_page._rebuild_cards()
        except Exception:
            pass

        # Flag badges
        try:
            self._refresh_project_flags()
        except Exception:
            pass

    # keep a compatibility wrapper
    def _rebuild(self):
        self._rebuild_with_retry()

    def _rebuild_with_retry(self, attempts: int = 6, delay_s: float = 0.2) -> None:
        last_err = None
        for i in range(int(attempts)):
            try:
                self._rebuild_once()
                return
            except (sqlite3.OperationalError, OSError) as e:
                msg = str(e).lower()
                transient = (getattr(e, "errno", None) == 22) or \
                            ("locked" in msg) or ("busy" in msg) or ("unable to open" in msg)
                if not transient:
                    raise  # not transient → bubble up *now*
                last_err = e
                time.sleep(delay_s * (i + 1))
        raise last_err

    def refresh_data_light(self):
        """
        Reload data for all existing tabs/pages without rebuilding the UI.
        Keeps tab switching instant and avoids widget churn.
        """
        # Per-table pages: only new rows (a full windowed reload every few hours, see refresh_incremental)
        for _name, tab in self.iter_tables():
            try:
                tab.refresh_incremental()
            except Exception:
                pass
        self._mark_groups_dirty()

        # Summary page (if it exposes a rebuild method)
        try:
            if getattr(self, "summary_page", None):
                if hasattr(self.summary_page, "_rebuild_cards"):
                    self.summary_page._rebuild_cards()
                elif hasattr(self.summary_page, "reload"):  # older API
                    self.summary_page.reload()
        except Exception:
            pass

    def _project_api(self):
        """
        Bridge used by SummaryPage tiles to pull info from Alerts/Charts.
        """
        from utils.alerts.store import count_flagged, read_last_status
        # We keep read_last_status flexible: it may return a string or (status, observed)

        class _API:
            def __init__(self, outer):
                self.outer = outer

            # helpers
            def _tab(self, table: str):
                for name, page in self.outer.iter_tables():
                    if name == table:
                        return page
                return None

            # ---- Alerts ----
            def list_alerts(self, table: str):
                tab = self._tab(table)
                if not tab:
                    return []
                try:
                    specs = load_specs(tab.db_path, table)
                except Exception:
                    specs = []
                return [
                    {
                        "id": (s.id or s.name or s.kind),
                        "name": (s.name or s.kind or s.id or "Alert"),
                        "kind": s.kind,
                    }
                    for s in specs
                ]

            # ---- Alerts dropdown data (all alerts, with persisted status) ----
            def get_alerts_table(self, table: str):
                """
                Return a list of dicts for ALL alerts in a table:
                {id, name, kind, status, summary, active}
                Status is read from the persisted state DB (written by the evaluation timer).
                """
                tab = self._tab(table)
                if not tab:
                    return []
                try:
                    specs = load_specs(tab.db_path, table)
                except Exception:
                    specs = []

                out = []
                for s in specs:
                    aid = s.id or s.name or s.kind
                    try:
                        raw = read_last_status(tab.db_path, table, str(aid))
                        status_str = (raw or "unknown").upper()
                    except Exception:
                        status_str = "unknown"
                    out.append({
                        "id": aid,
                        "name": s.name or s.kind or aid or "Alert",
                        "kind": s.kind,
                        "status": status_str,
                        "summary": "",
                        "active": status_str not in ("GREEN", "OFF", "unknown"),
                    })
                return out

            # ---- Open viewers/editors for a given alert id ----
            def view_alert_by_id(self, table: str, alert_id: str):
                tab = self._tab(table)
                if not tab:
                    return
                try:
                    specs = load_specs(tab.db_path, table)
                except Exception:
                    return
                spec = next(
                    (s for s in specs if s.id == alert_id or s.name == alert_id), None
                )
                if not spec:
                    return
                handler = REGISTRY.get(spec.kind)
                if handler and hasattr(handler, "create_viewer"):
                    try:
                        dlg = handler.create_viewer(spec, tab, tab)
                        if hasattr(dlg, "exec"):
                            dlg.exec()
                    except Exception:
                        pass

            def configure_alert_by_id(self, table: str, alert_id: str):
                tab = self._tab(table)
                if not tab:
                    return
                try:
                    specs = load_specs(tab.db_path, table)
                except Exception:
                    return
                spec = next(
                    (s for s in specs if s.id == alert_id or s.name == alert_id), None
                )
                if not spec:
                    return
                handler = REGISTRY.get(spec.kind)
                if handler and hasattr(handler, "create_editor"):
                    try:
                        dlg = handler.create_editor(spec, tab, tab)
                        if hasattr(dlg, "exec"):
                            dlg.exec()
                    except Exception:
                        pass



            # inside class _API in _project_api()
            def alert_status(self, table: str, key: str):
                tab = self._tab(table)
                if not tab:
                    return {"status": "unknown", "observed": None, "summary": ""}

                try:
                    specs = load_specs(tab.db_path, table)
                except Exception:
                    specs = []

                # find alert spec by id (preferred) then by name/kind as a soft fallback
                spec = next((s for s in specs if getattr(s, "id", None) == key), None)
                if spec is None:
                    spec = next((s for s in specs if (s.name or s.kind or "") == key), None)
                if spec is None:
                    return {"status": "unknown", "observed": None, "summary": ""}

                try:
                    raw = read_last_status(tab.db_path, table, str(spec.id or spec.name or spec.kind))
                    status_str = (raw or "unknown").upper()
                    return {
                        "status": status_str,
                        "observed": None,
                        "summary": "",
                        "active": status_str not in ("GREEN", "OFF", "unknown"),
                    }
                except Exception:
                    return {"status": "unknown", "observed": None, "summary": ""}

            def count_flagged(self, table: str) -> int:
                try:
                    return int(count_flagged(self.outer.db_path, table) or 0)
                except Exception:
                    return 0



            # ---- Charts ----
            def list_charts(self, table: str):
                tab = self._tab(table)
                if not tab: return []
                board = getattr(tab, "charts_board", None)
                if not board or not hasattr(board, "export_state"):
                    return []
                try:
                    st = board.export_state() or {}
                    items = []
                    if "charts" in st and isinstance(st["charts"], list):
                        for i, c in enumerate(st["charts"]):
                            title = (c.get("title") or c.get("y") or f"Chart {i + 1}")
                            items.append({"id": f"flat/{i}", "title": str(title)})
                    elif "rows" in st and isinstance(st["rows"], list):
                        for r_i, row in enumerate(st["rows"]):
                            for c_i, c in enumerate(row.get("charts", []) or []):
                                title = (c.get("title") or c.get("y") or f"Chart {r_i + 1}.{c_i + 1}")
                                items.append({"id": f"r{r_i}/c{c_i}", "title": str(title)})
                    return items
                except Exception:
                    return []

        return _API(self)

    def reload(self, db_path: str | None = None):
        if db_path:
            self.db_path = db_path
        self._rebuild()

    def iter_tables(self):
        """(table name, TableTab) for every project page (group pages are skipped)."""
        for i in range(1, self.pages.count()):
            w = self.pages.widget(i)
            if not isinstance(w, TableTab):
                continue
            yield w.table_name, w

    def iter_group_pages(self):
        for i in range(1, self.pages.count()):
            w = self.pages.widget(i)
            if type(w).__name__ == "GroupPage":
                yield w.group, w

    def current_table_name(self) -> Optional[str]:
        w = self.pages.currentWidget()
        return w.table_name if isinstance(w, TableTab) else None

    def _select_first(self):
        for i in range(self.list.count()):
            if self._item_kind(self.list.item(i))[0] not in ("header", ""):
                self.list.setCurrentRow(i)
                return

    def _mark_groups_dirty(self):
        for _g, page in self.iter_group_pages():
            try:
                page.mark_dirty()
            except Exception:
                pass

    def select_table(self, table: str):
        """Open a project's own page (alerts, charts, data). It is shown as a temporary entry
        under its group; selecting anything else removes the entry again."""
        page = next((w for n, w in self.iter_tables() if n == table), None)
        if page is None:
            return
        group = project_context.group_of(table, _list_user_tables(self.db_path))
        self.list.blockSignals(True)
        try:
            self._drop_project_item()
            row = next((i for i in range(self.list.count())
                        if self._item_kind(self.list.item(i)) == ("group", group)), self.list.count() - 1)
            from utils.group_page import short_name
            it = QListWidgetItem(f"      ↳ {short_name(table, group)}")
            it.setToolTip(f"{table} — click the group above to go back")
            it.setData(self._ROLE_KIND, ("project", table))
            self.list.insertItem(row + 1, it)
            self._item_pages[("project", table)] = page
            self.list.setCurrentRow(row + 1)
        finally:
            self.list.blockSignals(False)
        self.pages.setCurrentWidget(page)
        self._refresh_project_flags()

    def auto_build_charts(self, tables: list[str]) -> tuple[int, int]:
        """Auto-build overview charts on the given projects. Returns (built, already had charts)."""
        built = skipped = 0
        want = set(tables)
        for name, tab in self.iter_tables():
            if name not in want:
                continue
            if tab.overview_board is not None and tab.overview_board.has_charts():
                skipped += 1
                continue
            try:
                if tab.auto_build_charts():
                    built += 1
            except Exception:
                pass
        return built, skipped

    def export_group_state(self) -> dict:
        for g, page in self.iter_group_pages():
            try:
                project_context.set_page_state(g, page.export_state())
            except Exception:
                pass
        return project_context.groups_payload()

    def _edit_groups(self):
        from utils.group_page import GroupEditorDialog
        tables = _list_user_tables(self.db_path)
        dlg = GroupEditorDialog(tables, self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        project_context.set_overrides(dlg.result_overrides())
        self.rebuild_preserving()

    def rebuild_preserving(self):
        """Rebuild the list/pages (e.g. after a group change) keeping each project's charts and alerts."""
        charts, alerts = {}, {}
        for name, tab in self.iter_tables():
            try:
                charts[name] = tab.export_charts_settings()
            except Exception:
                pass
            try:
                if getattr(tab, "alerts_tab", None):
                    alerts[name] = tab.alerts_tab.export_settings()
            except Exception:
                pass
        self.export_group_state()
        summary_state = None
        try:
            summary_state = self.summary_page.export_state() if self.summary_page else None
        except Exception:
            summary_state = None
        current = self.current_table_name()
        self._rebuild()
        for name, tab in self.iter_tables():
            try:
                if name in alerts:
                    tab.alerts_tab.import_settings(alerts[name])
            except Exception:
                pass
            try:
                if name in charts:
                    tab.import_charts_settings(charts[name])
            except Exception:
                pass
        try:
            if summary_state and hasattr(self.summary_page, "import_state"):
                self.summary_page.import_state(summary_state)
        except Exception:
            pass
        if current:
            self.select_table(current)

    def _resolve_count_flagged(self):
        """Return utils.alerts.store.count_flagged or a no-op fallback."""
        try:
            from utils.alerts.store import count_flagged
            return count_flagged
        except Exception:
            return lambda *_a, **_k: 0

    def _count_flagged(self, table: str) -> int:
        try:
            return int(self._count_flagged_fn(self.db_path, table) or 0)
        except Exception:
            return 0

    def _flag_icon(self, red) -> QIcon:
        """Flag icon: True / 'red' = red, 'amber' = amber, anything else = grey (no issues)."""
        # draw a tiny flag (pole + triangle)
        pm = QPixmap(18, 14)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # pole
        p.setPen(QPen(QColor("#495057"), 2))
        p.drawLine(3, 3, 3, 12)

        # flag triangle
        if red is True or red == "red":
            color = QColor("#f03e3e")
        elif red == "amber":
            color = QColor("#f59f00")
        else:
            color = QColor("#adb5bd")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        pts = [QPoint(4, 3), QPoint(13, 7), QPoint(4, 10)]
        p.drawPolygon(*pts)

        p.end()
        return QIcon(pm)

    # ------------------------------------------------------------------ list: sections
    # Monitoring:  Summary, then one page per folder group (database tables).
    # Production:  Summary of TXT exports, then one page per folder group with TXT exports.
    # The per-project pages (TableTab) stay in the page stack and open from a group page.
    _ROLE_KIND = Qt.ItemDataRole.UserRole

    def _item_kind(self, item):
        d = item.data(self._ROLE_KIND) if item is not None else None
        return tuple(d) if d else ("", "")

    def _add_header(self, text: str):
        it = QListWidgetItem(text)
        f = QFont()
        f.setBold(True)
        f.setPointSizeF(max(7.0, f.pointSizeF() * 0.9))
        f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 110)
        it.setFont(f)
        it.setFlags(Qt.ItemFlag.ItemIsEnabled)          # not selectable
        it.setData(self._ROLE_KIND, ("header", text))
        it.setForeground(QColor("#8a94a6"))
        self.list.addItem(it)
        return it

    def _add_entry(self, text: str, kind: str, name: str, page: QWidget, bold: bool = False):
        it = QListWidgetItem(text)
        it.setData(self._ROLE_KIND, (kind, name))
        if bold:
            f = QFont()
            f.setBold(True)
            it.setFont(f)
        self.list.addItem(it)
        if self.pages.indexOf(page) < 0:
            self.pages.addWidget(page)
        self._item_pages[(kind, name)] = page
        return it

    def _on_list_row(self, row: int):
        it = self.list.item(row) if row >= 0 else None
        kind, name = self._item_kind(it)
        if kind == "header":
            return
        if kind != "project":
            self._drop_project_item()
        page = self._item_pages.get((kind, name))
        if page is not None:
            self.pages.setCurrentWidget(page)

    def _on_item_clicked(self, it):
        # clicking the selected group again goes back from a project page to the group page
        self._on_list_row(self.list.row(it))

    def _drop_project_item(self):
        for i in range(self.list.count() - 1, -1, -1):
            if self._item_kind(self.list.item(i))[0] == "project":
                self.list.takeItem(i)

    def show_widget(self, page: QWidget):
        """Show a page (and select its list entry, if it has one)."""
        for i in range(self.list.count()):
            if self._item_pages.get(self._item_kind(self.list.item(i))) is page:
                self.list.setCurrentRow(i)
                break
        self.pages.setCurrentWidget(page)

    def _refresh_project_flags(self):
        try:
            tables = _list_user_tables(self.db_path)
        except Exception:
            tables = []

        # Per-table counts
        counts = {}
        total = 0
        for t in tables:
            try:
                c = self._count_flagged(t)
            except Exception:
                c = 0
            counts[t] = c
            total += c

        groups = project_context.table_groups(tables)
        for i in range(self.list.count()):
            item = self.list.item(i)
            kind, name = self._item_kind(item)
            if kind == "summary":
                item.setIcon(self._flag_icon(total > 0))
                tip_lines = [f"{t}: {n}" for t, n in counts.items()]
                item.setToolTip(f"Monitoring summary — total flagged: {total}\n" + "\n".join(tip_lines))
            elif kind == "group":
                members = groups.get(name, [])
                c = sum(counts.get(t, 0) for t in members)
                item.setIcon(self._flag_icon(c > 0))
                item.setToolTip(f"Group {name}: {len(members)} project{'s' if len(members) != 1 else ''}, "
                                f"{c} flagged alert{'s' if c != 1 else ''}. "
                                "Double-click a project on the page to open its own page.")
            elif kind == "project":
                c = counts.get(name, 0)
                item.setIcon(self._flag_icon(c > 0))
                item.setToolTip(f"{name} — {c} flagged alert{'s' if c != 1 else ''}")
        self._refresh_export_flags()

        # Keep the Summary page's big flagged badge in sync with the sidebar counts
        try:
            if getattr(self, "summary_page", None):
                self.summary_page._refresh_badge()
        except Exception:
            pass

    def _refresh_export_flags(self, force: bool = False):
        """Traffic-light flags of the Production entries (cached; recomputed at most once a minute)."""
        try:
            from utils import export_monitor
        except Exception:
            return
        try:
            status = export_monitor.health_by_group(max_age_s=0 if force else 60)
        except Exception:
            return
        for i in range(self.list.count()):
            item = self.list.item(i)
            kind, name = self._item_kind(item)
            if kind not in ("exports", "pgroup"):
                continue
            lvl, issues = status.get(name if kind == "pgroup" else "", ("green", []))
            item.setIcon(self._flag_icon(lvl))
            head = "TXT exports, all groups" if kind == "exports" else f"TXT exports of {name}"
            item.setToolTip(head + " (last 24 h): " + ("no issues" if not issues else
                            f"{len(issues)} issue{'s' if len(issues) != 1 else ''}\n" + "\n".join(issues[:15])))
        # a parser started / stopped writing TXT files for a group: rebuild the list
        try:
            want = export_monitor.production_groups()
            have = sorted(n for (k, n) in self._item_pages if k == "pgroup")
            # rebuild once per change (never loop if a page cannot be built)
            if want != have and want != getattr(self, "_prod_rebuilt_for", None) \
                    and not getattr(self, "_rebuilding", False):
                self._prod_rebuilt_for = want
                QTimer.singleShot(0, self.rebuild_preserving)
        except Exception:
            pass

    def _rebuild_once(self):
        self._rebuilding = True
        try:
            self._rebuild_sections()
        finally:
            self._rebuilding = False
        self._refresh_project_flags()

    def _rebuild_sections(self):
        self.list.clear()
        while self.pages.count():
            w = self.pages.widget(0)
            self.pages.removeWidget(w)
            w.deleteLater()
        self._item_pages = {}

        from utils.group_page import GroupPage
        tables = _list_user_tables(self.db_path)
        self.group_pages = {}
        groups = project_context.table_groups(tables)

        # ---- Monitoring (database)
        self._add_header("MONITORING")
        try:
            self.summary_page = _make_summary_page(self, self.db_path, self._project_api())
        except Exception as e:
            print(f"[ProjectsView] Summary construction failed, using fallback SummaryTab: {e!r}")
            self.summary_page = SummaryTab(self.db_path)
        self._add_entry("Summary", "summary", "Summary", self.summary_page)
        try:
            self.summary_page.open_group = lambda g: (self.group_pages.get(g) is not None
                                                      and self.show_widget(self.group_pages[g]))
        except Exception:
            pass

        for g, members in groups.items():
            page = GroupPage(self.db_path, g, members, auto_build=self.auto_build_charts,
                             open_project=self.select_table)
            self.group_pages[g] = page
            self._add_entry(f"▦ {g}  ({len(members)})", "group", g, page, bold=True)
            for t in members:
                self.pages.addWidget(TableTab(db_path=self.db_path, table_name=t))

        # ---- Production (TXT exports)
        try:
            from utils import export_monitor
            if export_monitor.has_sources():
                self._add_header("PRODUCTION")
                self._add_entry("Summary", "exports", "", export_monitor.ExportMonitorPage(self))
                for g in export_monitor.production_groups():
                    self._add_entry(f"▦ {g}", "pgroup", g, export_monitor.ExportMonitorPage(self, group=g),
                                    bold=True)
        except Exception as e:
            print(f"[ProjectsView] Production section failed: {e!r}")

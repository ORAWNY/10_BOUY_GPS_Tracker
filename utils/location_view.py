"""
utils/location_view.py
======================
Buoy location: the Summary page's 📍 Location column and its map window.

* Latitude / longitude columns are found from the header names the email
  parser's header mapping produced (Lat/Lon/Latitude/GPS_Lat/X/Y …), see
  utils.constants.find_latlon_columns. Values in decimal degrees or NMEA
  ddmm.mmmm are both understood (utils.geo_utils.clean_latlon).
* The watch circle (centre + amber/red radius) is stored as the table's
  "Distance" alert, so the normal alert engine evaluates it and e-mails when
  e-mail is switched on. Summary pills are computed here from the latest fix.
"""
from __future__ import annotations

import sqlite3
import uuid as _uuid
from typing import List, Optional, Tuple

import pandas as pd
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QLineEdit, QPushButton, QComboBox,
    QSpinBox, QCheckBox, QGroupBox, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QMessageBox, QSplitter, QWidget, QToolButton,
)

from utils.alerts import AlertSpec
from utils.alerts.evaluator import load_specs, save_specs
from utils.constants import find_latlon_columns, is_lat_column, is_lon_column
from utils.geo_utils import clean_latlon, haversine_m
from utils.time_settings import parse_series_to_local_naive

DEFAULT_AMBER_M = 300.0
DEFAULT_RED_M = 500.0
DEFAULT_READINGS = 50


# ----------------------------------------------------------------------------- data
def _columns(conn: sqlite3.Connection, table: str) -> List[str]:
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]


def recent_positions(conn: sqlite3.Connection, table: str, lat_col: str, lon_col: str,
                     dt_col: Optional[str], n: int = DEFAULT_READINGS) -> pd.DataFrame:
    """Last *n* VALID positions (oldest first): columns time, Lat, Lon."""
    order = f'"{dt_col}"' if dt_col else "rowid"
    tcol = f'"{dt_col}"' if dt_col else "NULL"
    # read a few more rows than needed: fill values (-9999) are dropped after cleaning
    lim = max(int(n) * 4, int(n) + 50) if n else 1_000_000
    df = pd.read_sql_query(
        f'SELECT {tcol} AS time, "{lat_col}" AS lat_raw, "{lon_col}" AS lon_raw FROM "{table}" '
        f'WHERE "{lat_col}" IS NOT NULL AND "{lon_col}" IS NOT NULL ORDER BY {order} DESC LIMIT {lim}', conn)
    if df.empty:
        return pd.DataFrame(columns=["time", "Lat", "Lon"])
    df = df.iloc[::-1].reset_index(drop=True)
    lat, lon = clean_latlon(df["lat_raw"], df["lon_raw"])
    out = pd.DataFrame({"time": parse_series_to_local_naive(df["time"]) if dt_col else pd.NaT,
                        "Lat": lat, "Lon": lon}).dropna(subset=["Lat", "Lon"])
    return out.tail(n).reset_index(drop=True) if n else out.reset_index(drop=True)


def position_columns(spec: Optional[AlertSpec], cols: List[str]) -> Optional[Tuple[str, str]]:
    """Lat/lon columns: the alert's own when they exist and look like coordinates (or were picked in the
    Location window), else found from the header names. Old alerts created with placeholder columns
    (e.g. id/subject) fall back to detection."""
    p = (spec.payload or {}) if spec else {}
    lat, lon = str(p.get("lat_col") or ""), str(p.get("lon_col") or "")
    if lat in cols and lon in cols and (p.get("is_location") or (is_lat_column(lat) and is_lon_column(lon))):
        return lat, lon
    return find_latlon_columns(cols)


def is_location_spec(spec: AlertSpec) -> bool:
    return spec.kind == "Distance" and bool((spec.payload or {}).get("is_location", False))


def find_location_spec(specs: List[AlertSpec]) -> Optional[AlertSpec]:
    """The watch-circle alert of a table: the one marked is_location, else the first Distance alert
    (existing Distance alerts are reused, not duplicated)."""
    return next((s for s in specs if is_location_spec(s)), None) or \
        next((s for s in specs if s.kind == "Distance"), None)


def new_location_spec(lat_col: str, lon_col: str) -> AlertSpec:
    """Watch-circle alert with no centre yet (e-mail off)."""
    return AlertSpec(
        id=str(_uuid.uuid4()), kind="Distance", name="Location — watch circle", enabled=False, recipients=[],
        payload={
            "is_location": True, "lat_col": lat_col, "lon_col": lon_col, "scope": "recent",
            "deploy_mode": "manual", "deploy_lat": "", "deploy_lon": "",
            "amber_threshold_m": DEFAULT_AMBER_M, "red_threshold_m": DEFAULT_RED_M,
            "interval_min": 15, "email_cooldown_min": 240, "email_on_escalation": False,
            "email_on_recovery": False, "initialized": False, "last_status_str": "",
            "last_emailed_status_str": "", "was_enabled": False, "recipients": [],
        },
    )


MODE_LABEL = {"first_day": "average of the first day", "first_week": "average of the first week",
              "first_month": "average of the first month"}


def computed_centre(conn: sqlite3.Connection, table: str, lat_col: str, lon_col: str,
                    dt_col: Optional[str], mode: str) -> Optional[Tuple[float, float]]:
    """Centre for alerts whose deployment point is the average of the first day/week/month."""
    from utils.alerts.distance_alert import _mean_latlon
    window = {"first_day": "day", "first_week": "week", "first_month": "month"}.get(mode)
    if not window:
        return None
    tsel = f'"{dt_col}"' if dt_col else "NULL"
    df = pd.read_sql_query(f'SELECT {tsel} AS t, "{lat_col}" AS la, "{lon_col}" AS lo FROM "{table}"', conn)
    return _mean_latlon(df, "la", "lo", "t" if dt_col else None, window)


def circle_of(spec: Optional[AlertSpec], conn: Optional[sqlite3.Connection] = None, table: str = "",
              cols: Optional[Tuple[str, str]] = None, dt_col: Optional[str] = None
              ) -> Optional[Tuple[float, float, float, float]]:
    """(centre lat, centre lon, amber m, red m) when a watch circle is set, else None.
    Computed centres (first day/week/month) need *conn*, *table* and *cols*."""
    if spec is None:
        return None
    p = spec.payload or {}
    mode = str(p.get("deploy_mode", "manual"))
    if mode != "manual":
        if conn is None or not cols:
            return None
        try:
            c = computed_centre(conn, table, cols[0], cols[1], dt_col, mode)
        except Exception:
            c = None
        if c is None:
            return None
        lat, lon = c
    else:
        try:
            lat, lon = float(p.get("deploy_lat")), float(p.get("deploy_lon"))
        except (TypeError, ValueError):
            return None
    try:
        amber = float(p.get("amber_threshold_m", DEFAULT_AMBER_M))
        red = float(p.get("red_threshold_m", DEFAULT_RED_M))
    except (TypeError, ValueError):
        amber, red = DEFAULT_AMBER_M, DEFAULT_RED_M
    return lat, lon, min(amber, red), max(amber, red)


def level_for(dist_m: float, amber: float, red: float) -> str:
    if dist_m >= red:
        return "red"
    if dist_m >= amber:
        return "amber"
    return "green"


def fmt_dist(m: float) -> str:
    return f"{m / 1000:.2f} km" if m >= 1000 else f"{m:.0f} m"


def _ago(td) -> str:
    s = max(0.0, td.total_seconds())
    if s >= 86400:
        return f"{s / 86400:.0f}d" if s >= 2 * 86400 else f"{s / 3600:.0f}h"
    return f"{s / 3600:.0f}h" if s >= 3600 else f"{s / 60:.0f} min"


def _latest_row(conn: sqlite3.Connection, table: str, dt_col: Optional[str], lat_col: str):
    """(time, raw latitude) of the newest row, with or without a GPS fix; (NaT, None) if unknown."""
    if not dt_col:
        return pd.NaT, None
    try:
        row = conn.execute(f'SELECT "{dt_col}", "{lat_col}" FROM "{table}" '
                           f'ORDER BY "{dt_col}" DESC LIMIT 1').fetchone()
        if not row:
            return pd.NaT, None
        return parse_series_to_local_naive(pd.Series([row[0]])).iloc[0], row[1]
    except Exception:
        return pd.NaT, None


# Rows searched for the last good fix when the newest rows report no fix (-9999 / 0 / blank)
_LAST_FIX_SEARCH = 2000


def readings_without_fix(conn: sqlite3.Connection, table: str, lat_col: str, lon_col: str,
                         dt_col: Optional[str], after) -> pd.DataFrame:
    """Readings newer than *after* (the last good fix) — they carry no usable position.
    Columns time, lat_raw, lon_raw, newest first. Empty when the newest reading has a fix."""
    if not dt_col:
        return pd.DataFrame(columns=["time", "lat_raw", "lon_raw"])
    df = pd.read_sql_query(f'SELECT "{dt_col}" AS time, "{lat_col}" AS lat_raw, "{lon_col}" AS lon_raw '
                           f'FROM "{table}" ORDER BY "{dt_col}" DESC LIMIT {_LAST_FIX_SEARCH}', conn)
    if df.empty:
        return df
    df["time"] = parse_series_to_local_naive(df["time"])
    if after is not None and pd.notna(after):
        df = df[df["time"] > after]
    return df.reset_index(drop=True)


def location_badge(db_path: str, table: str, dt_col: Optional[str]) -> List[tuple]:
    """Summary pill for *table*: [(text, level, enabled, note, spec_id)] or [] (no position columns).

    Registers a watch-circle alert (no centre, e-mail off) the first time position columns are found.
    """
    try:
        specs = load_specs(db_path, table)
    except Exception:
        specs = []
    spec = find_location_spec(specs)
    with sqlite3.connect(db_path, timeout=5) as conn:
        cols = _columns(conn, table)
        pair = position_columns(spec, cols)
        if not pair:
            return []
        if spec is None:
            spec = new_location_spec(pair[0], pair[1])
            specs.append(spec)
            try:
                save_specs(db_path, table, specs)
            except Exception:
                pass
        pos = recent_positions(conn, table, pair[0], pair[1], dt_col, n=1)
        if pos.empty:  # newest rows have no fix: look further back for the last good one
            pos = recent_positions(conn, table, pair[0], pair[1], dt_col, n=_LAST_FIX_SEARCH).tail(1)
        newest, newest_lat = _latest_row(conn, table, dt_col, pair[0])
        circle = circle_of(spec, conn, table, pair, dt_col)
    sid = str(spec.id)
    if pos.empty:
        return [("No GPS fix", "unknown", True,
                 f"The buoy is reporting no position (e.g. -9999) in {pair[0]}/{pair[1]} "
                 f"for all recent readings.", sid)]
    lat, lon = float(pos["Lat"].iloc[-1]), float(pos["Lon"].iloc[-1])
    when = pos["time"].iloc[-1]
    when_s = f" at {when:%Y-%m-%d %H:%M}" if pd.notna(when) else ""
    # Latest reading has no fix -> say so; never show an old position as if it were current
    if pd.notna(when) and pd.notna(newest) and newest > when:
        where = ""
        if circle is not None:
            where = f", {fmt_dist(haversine_m(circle[0], circle[1], lat, lon))} from the watch-circle centre"
        last = f"Last good fix{when_s} ({lat:.4f}, {lon:.4f}{where})."
        if newest_lat is None or str(newest_lat).strip() == "":
            # column empty, not a -9999 fill value: the data is probably landing in other columns
            return [(f"No position {_ago(newest - when)}", "amber", True,
                     f"The newest rows have nothing in {pair[0]}/{pair[1]}. If the logger's message "
                     f"format or the header mapping changed, check Configure headers. {last}", sid)]
        return [(f"No fix {_ago(newest - when)}", "amber", True,
                 f"The buoy is reporting no position ({newest_lat}) in its latest readings. "
                 f"{last} Check the buoy's GPS.", sid)]
    if circle is None:
        return [(f"{lat:.4f}, {lon:.4f}", "off", True,
                 f"Latest position{when_s}. No watch circle yet — click to set one.", sid)]
    d = haversine_m(circle[0], circle[1], lat, lon)
    lvl = level_for(d, circle[2], circle[3])
    return [(fmt_dist(d), lvl, True,
             f"{fmt_dist(d)} from the watch-circle centre{when_s} (amber {circle[2]:.0f} m, red {circle[3]:.0f} m)"
             + ("" if spec.enabled else " · alert off"), sid)]


def last_fix(db_path: str, table: str, dt_col: Optional[str]):
    """(lat, lon, time) of the newest valid position of *table*, or None (no position columns / no fix).
    Read-only: unlike location_badge it never creates a watch-circle alert."""
    try:
        try:
            specs = load_specs(db_path, table)
        except Exception:
            specs = []
        with sqlite3.connect(db_path, timeout=5) as conn:
            pair = position_columns(find_location_spec(specs), _columns(conn, table))
            if not pair:
                return None
            pos = recent_positions(conn, table, pair[0], pair[1], dt_col, n=1)
            if pos.empty:
                pos = recent_positions(conn, table, pair[0], pair[1], dt_col, n=_LAST_FIX_SEARCH).tail(1)
        if pos.empty:
            return None
        return float(pos["Lat"].iloc[-1]), float(pos["Lon"].iloc[-1]), pos["time"].iloc[-1]
    except Exception:
        return None


# ----------------------------------------------------------------------------- window
class LocationDialog(QDialog):
    """Map of the last N positions with the watch circle; the user sets the circle here."""

    def __init__(self, db_path: str, table: str, dt_col: Optional[str], parent=None):
        super().__init__(parent)
        from utils.local_gis_viewer import LocalGISViewer  # lazy: cartopy is heavy
        from utils.Email_parser import ui_theme

        self.db_path, self.table, self.dt_col = db_path, table, dt_col
        self._c = ui_theme.colors()
        self.setWindowTitle(f"Location — {table}")
        self.resize(1400, 860)
        self.setSizeGripEnabled(True)

        try:
            self.specs = load_specs(db_path, table)
        except Exception:
            self.specs = []
        self.spec = find_location_spec(self.specs)
        with sqlite3.connect(db_path, timeout=10) as conn:
            self.cols = _columns(conn, table)
            lat_col, lon_col = position_columns(self.spec, self.cols) or ("", "")
            mode = str((self.spec.payload or {}).get("deploy_mode", "manual")) if self.spec else "manual"
            circle = circle_of(self.spec, conn, table, (lat_col, lon_col), dt_col) if lat_col else None
        if self.spec is None:
            self.spec = new_location_spec(lat_col or "", lon_col or "")
            self.specs.append(self.spec)
        self.df = pd.DataFrame(columns=["time", "Lat", "Lon"])

        root = QVBoxLayout(self)
        # --- top bar
        top = QHBoxLayout()
        top.addWidget(QLabel("Latitude column:"))
        self.cb_lat = QComboBox()
        self.cb_lat.addItems(self.cols)
        self.cb_lat.setCurrentText(lat_col or "")
        top.addWidget(self.cb_lat)
        top.addWidget(QLabel("Longitude column:"))
        self.cb_lon = QComboBox()
        self.cb_lon.addItems(self.cols)
        self.cb_lon.setCurrentText(lon_col or "")
        top.addWidget(self.cb_lon)
        top.addSpacing(16)
        top.addWidget(QLabel("Show the last"))
        self.sp_n = QSpinBox()
        self.sp_n.setRange(5, 100000)
        self.sp_n.setValue(DEFAULT_READINGS)
        self.sp_n.setSuffix(" readings")
        top.addWidget(self.sp_n)
        btn_reload = QToolButton()
        btn_reload.setText("↻ Reload")
        btn_reload.clicked.connect(self._load)
        top.addWidget(btn_reload)
        top.addStretch(1)
        root.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)
        amber, red = (circle[2], circle[3]) if circle else (DEFAULT_AMBER_M, DEFAULT_RED_M)
        self.viewer = LocalGISViewer(pd.DataFrame(columns=["Lat", "Lon"]), table_name=table,
                                     radius1=int(amber), radius2=int(red), show_centroid=False,
                                     heatmap_enabled=False, parent=self)
        self.viewer.set_base_name("Positions")
        split.addWidget(self.viewer)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        g = QGroupBox("Watch circle")
        f = QFormLayout(g)
        self.ed_lat = QLineEdit()
        self.ed_lon = QLineEdit()
        for e in (self.ed_lat, self.ed_lon):
            e.setPlaceholderText("decimal degrees")
            e.editingFinished.connect(self._redraw)
        row = QHBoxLayout()
        row.addWidget(self.ed_lat)
        row.addWidget(self.ed_lon)
        f.addRow("Centre (lat, lon):", row)
        b_latest = QPushButton("Use latest position")
        b_mean = QPushButton("Use average of shown")
        b_latest.clicked.connect(lambda: self._set_centre("latest"))
        b_mean.clicked.connect(lambda: self._set_centre("mean"))
        row2 = QHBoxLayout()
        row2.addWidget(b_latest)
        row2.addWidget(b_mean)
        f.addRow("", row2)
        self.sp_amber = QSpinBox()
        self.sp_red = QSpinBox()
        for s, v in ((self.sp_amber, amber), (self.sp_red, red)):
            s.setRange(1, 1_000_000)
            s.setSuffix(" m")
            s.setValue(int(round(v)))
            s.valueChanged.connect(lambda _=None: self._redraw())
        f.addRow("Amber radius:", self.sp_amber)
        f.addRow("Red radius:", self.sp_red)
        self.chk_email = QCheckBox("Alert on (status in Alerts; e-mail to the recipients below)")
        self.chk_email.setChecked(bool(self.spec.enabled))
        self.ed_recip = QLineEdit(", ".join(self.spec.recipients or (self.spec.payload or {}).get("recipients", [])))
        self.ed_recip.setPlaceholderText("optional: name@company.com, … (no recipients = no e-mail)")
        f.addRow(self.chk_email)
        f.addRow("Recipients:", self.ed_recip)
        self.lbl_now = QLabel("")
        self.lbl_now.setWordWrap(True)
        self.lbl_now.setTextFormat(Qt.TextFormat.RichText)
        f.addRow(self.lbl_now)
        rv.addWidget(g)

        self.tbl = QTableWidget(0, 5)
        self.tbl.setHorizontalHeaderLabels(["Time", "Lat", "Lon", "From centre", "Status"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setStretchLastSection(True)
        rv.addWidget(self.tbl, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        root.addWidget(split, 1)

        btns = QHBoxLayout()
        self.lbl_hint = QLabel("The circle is saved as this buoy's Distance alert (also listed under Alerts).")
        self.lbl_hint.setStyleSheet(f"color:{self._c['hint']};")
        btns.addWidget(self.lbl_hint, 1)
        b_save = QPushButton("Save")
        b_close = QPushButton("Close")
        b_save.clicked.connect(self._save)
        b_close.clicked.connect(self.reject)
        btns.addWidget(b_save)
        btns.addWidget(b_close)
        root.addLayout(btns)

        if circle:
            self.ed_lat.setText(f"{circle[0]:.6f}")
            self.ed_lon.setText(f"{circle[1]:.6f}")
        if mode in MODE_LABEL:
            self.lbl_hint.setText(f"The saved circle is centred on the {MODE_LABEL[mode]}"
                                  + (" (shown above)" if circle else "")
                                  + ". Saving here fixes the centre to the values above.")
        self.cb_lat.currentTextChanged.connect(lambda _=None: self._load())
        self.cb_lon.currentTextChanged.connect(lambda _=None: self._load())
        self.sp_n.editingFinished.connect(self._load)
        self._load()

    # -------------------------------------------------------------------------
    def _centre(self) -> Optional[Tuple[float, float]]:
        try:
            lat, lon = float(self.ed_lat.text()), float(self.ed_lon.text())
        except ValueError:
            return None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        return lat, lon

    def _load(self):
        lat_c, lon_c = self.cb_lat.currentText(), self.cb_lon.currentText()
        if not lat_c or not lon_c:
            self.df = pd.DataFrame(columns=["time", "Lat", "Lon"])
        else:
            try:
                with sqlite3.connect(self.db_path, timeout=10) as conn:
                    self.df = recent_positions(conn, self.table, lat_c, lon_c, self.dt_col, n=self.sp_n.value())
                    if self.df.empty:  # newest readings have no fix: show the last good ones
                        self.df = recent_positions(conn, self.table, lat_c, lon_c, self.dt_col,
                                                   n=_LAST_FIX_SEARCH).tail(self.sp_n.value()).reset_index(drop=True)
                    last = self.df["time"].iloc[-1] if not self.df.empty else None
                    self.nofix = readings_without_fix(conn, self.table, lat_c, lon_c, self.dt_col, last)
            except Exception as e:
                QMessageBox.warning(self, "Location", f"Could not read positions:\n{e}")
                self.df = pd.DataFrame(columns=["time", "Lat", "Lon"])
                self.nofix = pd.DataFrame(columns=["time", "lat_raw", "lon_raw"])
        if self._centre() is None and not self.df.empty and not self.ed_lat.text().strip():
            self.lbl_now.setText(f"<span style='color:{self._c['amber']}'>No watch circle yet.</span> "
                                 "Use the latest position or the average as the centre, set the radii, then Save.")
        self._redraw()

    def _set_centre(self, how: str):
        if self.df.empty:
            return
        if how == "latest":
            lat, lon = self.df["Lat"].iloc[-1], self.df["Lon"].iloc[-1]
        else:
            lat, lon = self.df["Lat"].mean(), self.df["Lon"].mean()
        self.ed_lat.setText(f"{float(lat):.6f}")
        self.ed_lon.setText(f"{float(lon):.6f}")
        self._redraw()

    def _redraw(self):
        c = self._centre()
        amber, red = sorted((float(self.sp_amber.value()), float(self.sp_red.value())))
        df = self.df
        dists: List[Optional[float]] = []
        if c is not None:
            dists = [haversine_m(c[0], c[1], float(a), float(b)) for a, b in zip(df["Lat"], df["Lon"])]
        self.viewer.set_center(*(c if c else (None, None)))
        self.viewer.set_show_radii(c is not None)
        self.viewer.set_status_radii(None, amber, red)
        self.viewer.set_data(df[["Lat", "Lon"]].assign(received_time=df["time"]) if not df.empty
                             else pd.DataFrame(columns=["Lat", "Lon"]))
        self.viewer.fit_to_view()

        # Readings after the last good fix are listed first, marked NO FIX (max 20 rows)
        nofix = getattr(self, "nofix", None)
        nofix = nofix if nofix is not None else pd.DataFrame(columns=["time", "lat_raw", "lon_raw"])
        shown_nf = nofix.head(20)
        off = len(shown_nf)
        self.tbl.setRowCount(len(df) + off)
        for i, row in shown_nf.iterrows():
            t = row["time"]
            vals = [f"{t:%Y-%m-%d %H:%M:%S}" if pd.notna(t) else "—",
                    str(row["lat_raw"] if row["lat_raw"] not in (None, "") else "(empty)"),
                    str(row["lon_raw"] if row["lon_raw"] not in (None, "") else "(empty)"), "—"]
            for j, v in enumerate(vals):
                self.tbl.setItem(i, j, QTableWidgetItem(v))
            it = QTableWidgetItem("NO FIX")
            it.setForeground(Qt.GlobalColor.white)
            it.setBackground(QColor("#868e96"))
            self.tbl.setItem(i, 4, it)

        colors = {"green": "#2f9e44", "amber": "#f59f00", "red": "#e03131"}
        for i, (r_i, row) in enumerate(df.iloc[::-1].iterrows(), start=off):
            t = row["time"]
            self.tbl.setItem(i, 0, QTableWidgetItem(f"{t:%Y-%m-%d %H:%M:%S}" if pd.notna(t) else "—"))
            self.tbl.setItem(i, 1, QTableWidgetItem(f"{row['Lat']:.6f}"))
            self.tbl.setItem(i, 2, QTableWidgetItem(f"{row['Lon']:.6f}"))
            if dists:
                d = dists[r_i]
                lvl = level_for(d, amber, red)
                self.tbl.setItem(i, 3, QTableWidgetItem(fmt_dist(d)))
                it = QTableWidgetItem(lvl.upper())
                it.setForeground(Qt.GlobalColor.white)
                it.setBackground(QColor(colors[lvl]))
                self.tbl.setItem(i, 4, it)
            else:
                self.tbl.setItem(i, 3, QTableWidgetItem("—"))
                self.tbl.setItem(i, 4, QTableWidgetItem("—"))

        if df.empty:
            self.lbl_now.setText(f"<span style='color:{self._c['amber']}'>No valid positions in "
                                 f"{self.cb_lat.currentText()} / {self.cb_lon.currentText()}.</span>")
        elif not nofix.empty:
            last_t = df["time"].iloc[-1]
            newest_t = nofix["time"].iloc[0]
            raw = nofix["lat_raw"].iloc[0]
            why = ("the position columns are empty — check Configure headers"
                   if raw is None or str(raw).strip() == "" else f"the buoy sends {raw} — check its GPS")
            since = f"{last_t:%Y-%m-%d %H:%M}" if pd.notna(last_t) else "?"
            ago = f" ({_ago(newest_t - last_t)})" if pd.notna(last_t) and pd.notna(newest_t) else ""
            where = f" It was {fmt_dist(dists[-1])} from the centre." if dists else ""
            self.lbl_now.setText(f"<b style='color:{self._c['amber']}'>No GPS fix since {since}{ago}</b>: "
                                 f"{len(nofix)} newer readings have no position; {why}. "
                                 f"The map shows the last good fixes.{where}")
        elif dists:
            d = dists[-1]
            lvl = level_for(d, amber, red)
            inside = sum(1 for x in dists if x < amber)
            self.lbl_now.setText(f"Latest position is <b style='color:{colors[lvl]}'>{fmt_dist(d)}</b> from the "
                                 f"centre ({lvl.upper()}). {inside} of {len(dists)} shown readings are inside amber.")

    def _save(self):
        c = self._centre()
        if c is None:
            QMessageBox.warning(self, "Watch circle", "Set the centre first (latitude, longitude in decimal "
                                                      "degrees), e.g. with 'Use latest position'.")
            return
        lat_c, lon_c = self.cb_lat.currentText(), self.cb_lon.currentText()
        if not lat_c or not lon_c:
            QMessageBox.warning(self, "Watch circle", "Choose the latitude and longitude columns.")
            return
        amber, red = sorted((float(self.sp_amber.value()), float(self.sp_red.value())))
        recips = [x.strip() for x in self.ed_recip.text().replace(";", ",").split(",") if x.strip()]
        p = self.spec.payload = dict(self.spec.payload or {})
        p.update({
            "is_location": True, "lat_col": lat_c, "lon_col": lon_c, "scope": "recent",
            "deploy_mode": "manual", "deploy_lat": c[0], "deploy_lon": c[1],
            "amber_threshold_m": amber, "red_threshold_m": red, "recipients": recips,
            # re-arm quietly: no e-mail for the state the buoy is already in
            "initialized": False, "last_status_str": "", "last_emailed_status_str": "",
            "was_enabled": bool(self.chk_email.isChecked()),
        })
        self.spec.recipients = recips
        self.spec.enabled = bool(self.chk_email.isChecked())
        if self.spec not in self.specs:
            self.specs.append(self.spec)
        try:
            save_specs(self.db_path, self.table, self.specs)
        except Exception as e:
            QMessageBox.critical(self, "Watch circle", f"Could not save:\n{e}")
            return
        self.accept()

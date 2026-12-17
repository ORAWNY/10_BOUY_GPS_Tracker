"""
utils/export_monitor.py
=======================
"TXT exports" page: monitors the files the email parsers write (TXT output), the way the
project pages monitor database tables.

Data comes from two places:
- the parser's state DB table ``export_log`` (one row per file written for one email,
  written by email_parser_core since Dec 2026): folder, export type, data time, write
  time, lines, empty email, FTP result;
- the output folder on disk, for files written before the log existed (type and data
  time from the file name, write time from the file date).

Per parser / email folder / export type (file-name prefix, e.g. SBC1 -> MA and MW) it
shows the last export, its age, files in the period, availability % (utils.availability,
expected interval auto-detected or set per type), export delay, empty emails and FTP
failures, plus a chart and the list of recent files for the selected row.
"""
from __future__ import annotations

import os
import sqlite3
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QColor, QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMessageBox,
    QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from utils import availability as av
from utils import project_context

# ------------------------------------------------------------------ hooks (set by gui.py)
_hooks: Dict[str, Optional[Callable]] = {"sources": None, "save": None}


def set_hooks(sources: Optional[Callable[[], List[Tuple[str, Any]]]] = None,
              save: Optional[Callable[[], None]] = None) -> None:
    """sources() -> [(parser name, EmailParserConfig)]; save() saves the project."""
    _hooks["sources"] = sources
    _hooks["save"] = save


def file_sources() -> List[Tuple[str, Any]]:
    """The project's parsers that write TXT files."""
    fn = _hooks.get("sources")
    if not fn:
        return []
    try:
        out = []
        for name, cfg in fn() or []:
            if (getattr(cfg, "output_format", "") or "").lower() == "txt":
                out.append((str(name or getattr(cfg, "parser_name", "") or "parser"), cfg))
        return out
    except Exception:
        return []


def has_sources() -> bool:
    return bool(file_sources())


def interval_key(parser: str, ftype: str) -> str:
    return f"export:{parser}:{ftype}"


def folder_groups(sources: Sequence[Tuple[str, Any]]) -> Tuple[Dict[Tuple[str, str], str], Dict[str, set]]:
    """({(parser, folder key): group}, {parser: {groups}}) using the Projects folder groups."""
    from utils.Email_parser import email_parser_core as core
    fmap: Dict[Tuple[str, str], str] = {}
    pmap: Dict[str, set] = {}
    for name, cfg in sources:
        for p in (getattr(cfg, "folder_paths", None) or []):
            if not p:
                continue
            try:
                g = project_context.group_of(project_context.table_name_from_path(p))
                fmap[(name, core.folder_key(cfg, p))] = g
                pmap.setdefault(name, set()).add(g)
            except Exception:
                pass
    return fmap, pmap


def group_for(parser: str, folder: str, fmap, pmap) -> str:
    g = fmap.get((parser, folder))
    if g:
        return g
    gs = pmap.get(parser) or set()
    return next(iter(gs)) if len(gs) == 1 else ""


def production_groups() -> List[str]:
    """Folder groups that have at least one email folder exported as TXT."""
    _f, pmap = folder_groups(file_sources())
    return sorted({g for gs in pmap.values() for g in gs})


_health_cache: Dict[str, Any] = {"t": 0.0, "val": {}}


def health_by_group(max_age_s: float = 60.0) -> Dict[str, Tuple[str, List[str]]]:
    """{group: (level, [issues])} for the last 24 h; key '' = all groups. Level is the
    worst row: 'red' (no export for > 3 intervals, folder silent or availability < 75 %),
    'amber' (late or availability < 85 %), else 'green'. Cached for *max_age_s*."""
    import time as _time
    if _health_cache["val"] and _time.time() - _health_cache["t"] < max_age_s:
        return _health_cache["val"]
    srcs = file_sources()
    now = pd.Timestamp.now()
    df, folders = load(srcs, now - pd.Timedelta(days=2))
    rows = summarize(df, folders, now - pd.Timedelta(days=1), now)
    fmap, pmap = folder_groups(srcs)
    rank = {"green": 0, "unknown": 0, "amber": 1, "red": 2, "none": 2}
    out: Dict[str, Tuple[str, List[str]]] = {}

    def add(key, lvl, issue):
        cur, issues = out.get(key, ("green", []))
        if rank.get(lvl, 0) > rank.get(cur, 0):
            cur = "red" if lvl in ("red", "none") else lvl
        if issue:
            issues = issues + [issue]
        out[key] = (cur, issues)

    for r in rows:
        g = group_for(r["parser"], r["folder"], fmap, pmap)
        lvl = r["level"]
        issue = ""
        if lvl in ("red", "amber", "none"):
            where = f"{(r['folder'] or '?').split(' > ')[-1]} {r['type'] if r['type'] != '—' else ''}".strip()
            if lvl == "none":
                issue = f"{where}: no files exported"
            else:
                bits = []
                if r["age_s"] is not None and r["interval_s"] and r["age_s"] > 1.5 * r["interval_s"]:
                    bits.append(f"last file {fmt_age(r['age_s'])} ago")
                if r["avail"] is not None and r["avail"].pct < av.GREEN_MIN_PCT:
                    bits.append(f"availability {r['avail'].text()}")
                issue = f"{where}: " + (", ".join(bits) or "late")
        for key in ({g, ""} if g else {""}):
            add(key, lvl, issue)
    _health_cache.update(t=_time.time(), val=out)
    return out


# ------------------------------------------------------------------ data
COLS = ["parser", "folder", "type", "file", "data_time", "written", "received", "lines", "empty",
        "ftp", "origin"]


def _read_log(db_path: str, since: str) -> pd.DataFrame:
    if not db_path or not os.path.isfile(db_path):
        return pd.DataFrame()
    try:
        uri = "file:" + db_path.replace("\\", "/") + "?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=5) as c:
            has = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='export_log'").fetchone()
            if not has:
                return pd.DataFrame()
            df = pd.read_sql_query(
                "SELECT folder, file_type AS type, file_name AS file, data_time, written, "
                "received_time AS received, lines, empty, ftp FROM export_log "
                "WHERE data_time >= ? OR written >= ?", c, params=(since, since))
            folders = c.execute("SELECT file_type, folder, COUNT(*) FROM export_log "
                                "GROUP BY file_type, folder").fetchall()
            names = {r[0] for r in c.execute("SELECT DISTINCT file_name FROM export_log")}
    except Exception:
        return pd.DataFrame()
    df.attrs["type_folders"] = folders
    df.attrs["names"] = names
    return df


def _scan_dir(out_dir: str, since_ts: pd.Timestamp, skip_names: set) -> pd.DataFrame:
    from utils.Email_parser import email_parser_core as core
    rows = []
    if not out_dir or not os.path.isdir(out_dir):
        return pd.DataFrame()
    try:
        with os.scandir(out_dir) as it:
            for e in it:
                if not e.name.lower().endswith(".txt") or e.name in skip_names:
                    continue
                try:
                    if not e.is_file(follow_symlinks=False):
                        continue
                    mt = e.stat(follow_symlinks=False).st_mtime
                except OSError:
                    continue
                ftype, dt = core.split_output_name(e.name)
                written = pd.Timestamp.fromtimestamp(mt)
                when = pd.Timestamp(dt) if dt else written
                if when < since_ts and written < since_ts:
                    continue
                rows.append({"type": ftype, "file": e.name,
                             "data_time": dt or written.strftime("%Y-%m-%d %H:%M:%S"),
                             "written": written.strftime("%Y-%m-%d %H:%M:%S"), "received": "",
                             "lines": np.nan, "empty": 0, "ftp": "", "folder": ""})
    except OSError:
        return pd.DataFrame()
    return pd.DataFrame(rows)


def load(sources: Sequence[Tuple[str, Any]], since: pd.Timestamp) -> Tuple[pd.DataFrame, Dict[str, List[str]]]:
    """All exports since *since* -> (DataFrame with COLS, {parser: [configured folder keys]})."""
    from utils.Email_parser import email_parser_core as core
    since_s = since.strftime("%Y-%m-%d %H:%M:%S")
    frames = []
    folders: Dict[str, List[str]] = {}
    for name, cfg in sources:
        try:
            keys = [core.folder_key(cfg, p) for p in (getattr(cfg, "folder_paths", None) or []) if p]
        except Exception:
            keys = []
        log = _read_log(core.state_db_path(cfg), since_s)
        logged = log.attrs.get("type_folders", [])
        # Folders are only reported as silent once the parser keeps an export log
        folders[name] = keys if logged else []
        # Files on disk from before the log: folder by the log, else a folder named like the type (L1 -> …> L1)
        type_folder: Dict[str, str] = {}
        best: Dict[str, int] = {}
        for t, f, n in logged:
            if f and n > best.get(t, 0):
                type_folder[t], best[t] = f, n
        by_leaf = {k.split(" > ")[-1].strip().lower(): k for k in keys}
        if not log.empty:
            log["origin"] = "log"
            frames.append(log.assign(parser=name))
        if getattr(cfg, "use_local_output", True) and getattr(cfg, "output_dir", ""):
            disk = _scan_dir(cfg.output_dir, since, log.attrs.get("names", set()))
            if not disk.empty:
                disk["folder"] = disk["type"].map(
                    lambda t: type_folder.get(t) or by_leaf.get(str(t).lower(), ""))
                disk["origin"] = "disk"
                frames.append(disk.assign(parser=name))
    if not frames:
        return pd.DataFrame(columns=COLS), folders
    df = pd.concat(frames, ignore_index=True)
    for c in ("data_time", "written", "received"):
        df[c] = pd.to_datetime(df[c], errors="coerce")
    df["folder"] = df["folder"].fillna("")
    df["empty"] = pd.to_numeric(df["empty"], errors="coerce").fillna(0).astype(int)
    df["ftp"] = df["ftp"].fillna("")
    return df[COLS], folders


def summarize(df: pd.DataFrame, folders: Dict[str, List[str]], start: pd.Timestamp,
              now: pd.Timestamp) -> List[Dict[str, Any]]:
    """One dict per parser / folder / export type (+ configured folders with no exports)."""
    out: List[Dict[str, Any]] = []
    seen_folders = set()
    if not df.empty:
        for (parser, folder, ftype), g in df.groupby(["parser", "folder", "type"], sort=True):
            seen_folders.add((parser, folder))
            ts = g["data_time"].dropna().sort_values()
            win = ts[ts >= start]
            iv, src = av.infer_interval_s(ts.to_numpy()), "auto"
            ov = project_context.interval_override_min(interval_key(parser, ftype))
            if ov:
                iv, src = ov * 60.0, "set"
            # data times can run ahead of this PC's clock (e.g. files named in another time zone)
            data_now = max(now, ts.iloc[-1]) if len(ts) else now
            a = av.compute(ts.to_numpy(), start=start, end=data_now, interval_s=iv, interval_source=src,
                           now=data_now) if len(ts) and iv else None
            last = g.sort_values(["written", "data_time"]).iloc[-1]
            age = (now - last["written"]).total_seconds() if pd.notna(last["written"]) else None
            lg = g[g["origin"] == "log"]
            delay = (lg["written"] - lg["received"]).dt.total_seconds().dropna()
            in_period = g[(g["data_time"] >= start) | (g["written"] >= start)]
            level = av.level_for_pct(a.pct) if a else "unknown"
            if iv and age is not None:
                if age > 3 * iv:
                    level = "red"
                elif age > 1.5 * iv and level == "green":
                    level = "amber"
            out.append({
                "parser": parser, "folder": folder, "type": ftype,
                "files": int(in_period["file"].nunique()), "emails": int(len(in_period)),
                "last_data": ts.iloc[-1] if len(ts) else None,
                "last_written": last["written"], "age_s": age, "last_file": last["file"],
                "interval_s": iv, "interval_src": src, "avail": a,
                "delay_s": float(delay.median()) if len(delay) else None,
                "empty": int(in_period["empty"].sum()),
                "ftp_failed": int((in_period["ftp"] == "failed").sum()),
                "disk_only": bool((g["origin"] == "disk").all()),
                "level": level, "in_window": int(len(win)),
            })
    for parser, keys in folders.items():
        for k in keys:
            if (parser, k) not in seen_folders:
                out.append({"parser": parser, "folder": k, "type": "—", "files": 0, "emails": 0,
                            "last_data": None, "last_written": None, "age_s": None, "last_file": "",
                            "interval_s": None, "interval_src": "", "avail": None, "delay_s": None,
                            "empty": 0, "ftp_failed": 0, "disk_only": False, "level": "none",
                            "in_window": 0})
    out.sort(key=lambda r: (r["parser"], r["folder"] or "~", r["type"]))
    return out


def buckets(ts: pd.Series, start: pd.Timestamp, end: pd.Timestamp, interval_s: float,
            freq: str) -> pd.Series:
    """Availability % per hour ('h') or day ('D') between start and end."""
    t = ts.dropna().sort_values().to_numpy()
    if t.size == 0 or not interval_s:
        return pd.Series(dtype=float)
    out = {}
    b = start.floor(freq)
    step = pd.Timedelta(hours=1) if freq == "h" else pd.Timedelta(days=1)
    while b <= end:
        a = av.compute(t, start=max(b, start), end=min(b + step - pd.Timedelta(seconds=1), end),
                       interval_s=interval_s, now=end)
        out[b] = a.pct if a and a.expected else np.nan
        b += step
    return pd.Series(out, dtype=float)


# ------------------------------------------------------------------ formatting
def fmt_age(seconds: Optional[float]) -> str:
    if seconds is None:
        return "—"
    s = max(0.0, float(seconds))
    if s < 90:
        return f"{s:.0f} s"
    if s < 5400:
        return f"{s / 60:.0f} min"
    if s < 2 * 86400:
        return f"{s / 3600:.1f} h"
    return f"{s / 86400:.1f} d"


def _ts(v) -> str:
    return "—" if v is None or pd.isna(v) else pd.Timestamp(v).strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------------------------ page
PERIODS = [("Last 24 hours", 1), ("Last 3 days", 3), ("Last 7 days", 7), ("Last 30 days", 30)]
HEAD = ["Parser", "Email folder", "Type", "Last data", "Last export", "Age", "Files", "Expected",
        "Availability", "Export delay", "Empty", "FTP failed", "Last file"]


class ExportMonitorPage(QWidget):
    """All TXT exports (group=None, the Production summary) or one folder group's."""

    def __init__(self, parent=None, group: Optional[str] = None):
        super().__init__(parent)
        self.group = group
        self._rows: List[Dict[str, Any]] = []
        self._df = pd.DataFrame(columns=COLS)
        self._start = self._now = pd.Timestamp.now()

        v = QVBoxLayout(self)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)

        head = QHBoxLayout()
        title = QLabel(f"{group} — TXT exports" if group else "Production summary — TXT exports")
        title.setStyleSheet("font-size: 15pt; font-weight: 600;")
        head.addWidget(title)
        head.addStretch(1)
        self.lbl_updated = QLabel("")
        head.addWidget(self.lbl_updated)
        v.addLayout(head)

        top = QHBoxLayout()
        top.addWidget(QLabel("Period:"))
        self.cmb_period = QComboBox()
        for label, days in PERIODS:
            self.cmb_period.addItem(label, days)
        self.cmb_period.setCurrentIndex(2)
        self.cmb_period.currentIndexChanged.connect(lambda *_: self.refresh())
        top.addWidget(self.cmb_period)
        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.clicked.connect(self.refresh)
        top.addWidget(self.btn_refresh)
        self.btn_interval = QPushButton("Expected interval…")
        self.btn_interval.setToolTip("Set how often the selected export type should arrive (used for availability).")
        self.btn_interval.clicked.connect(self._edit_interval)
        top.addWidget(self.btn_interval)
        self.btn_daily = QPushButton("Daily availability…")
        self.btn_daily.setToolTip("Daily availability chart for the selected export type (also: click its "
                                  "Availability cell)")
        self.btn_daily.clicked.connect(self._open_availability)
        top.addWidget(self.btn_daily)
        self.btn_open = QPushButton("Open folder")
        self.btn_open.clicked.connect(self._open_folder)
        top.addWidget(self.btn_open)
        top.addStretch(1)
        v.addLayout(top)

        self.lbl_hint = QLabel(
            "Files written by the email parsers with TXT output, per email folder and export type "
            "(the file-name prefix, e.g. MA / MW). Availability = files received / files expected at the "
            "expected interval. Export delay = time from the email arriving to the file being written.")
        self.lbl_hint.setWordWrap(True)
        v.addWidget(self.lbl_hint)

        split = QSplitter(Qt.Orientation.Vertical)
        v.addWidget(split, 1)

        self.table = QTableWidget(0, len(HEAD))
        self.table.setHorizontalHeaderLabels(HEAD)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hh.setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._show_detail)
        self.table.cellDoubleClicked.connect(lambda r, c: self._edit_interval() if c == 7 else None)
        self.table.cellClicked.connect(
            lambda r, c: self._open_availability() if c == HEAD.index("Availability") else None)
        split.addWidget(self.table)

        bottom = QSplitter(Qt.Orientation.Horizontal)
        from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
        from matplotlib.figure import Figure
        self.fig = Figure(figsize=(5, 2.6), tight_layout=True)
        self.canvas = FigureCanvas(self.fig)
        self.canvas.setMinimumHeight(180)
        bottom.addWidget(self.canvas)

        self.files = QTableWidget(0, 8)
        self.files.setHorizontalHeaderLabels(["Data time", "File", "Written", "Delay", "Lines", "Empty",
                                              "FTP", "Source"])
        self.files.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.files.verticalHeader().setVisible(False)
        self.files.setAlternatingRowColors(True)
        self.files.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        bottom.addWidget(self.files)
        bottom.setSizes([600, 500])
        split.addWidget(bottom)
        split.setSizes([300, 300])

        self._timer = QTimer(self)
        self._timer.setInterval(60_000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    # -------------------------------------------------- refresh
    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self.refresh)

    def _tick(self):
        if self.isVisible():
            self.refresh()

    def _days(self) -> int:
        return int(self.cmb_period.currentData() or 7)

    def refresh(self):
        sel = self._selected_key()
        self._now = pd.Timestamp.now()
        self._start = self._now - pd.Timedelta(days=self._days())
        srcs = file_sources()
        try:
            # one extra period of history so the interval can be detected on quiet types
            self._df, folders = load(srcs, self._start - pd.Timedelta(days=self._days()))
            self._rows = summarize(self._df, folders, self._start, self._now)
            if self.group:
                fmap, pmap = folder_groups(srcs)
                self._rows = [r for r in self._rows
                              if group_for(r["parser"], r["folder"], fmap, pmap) == self.group]
                if not self._df.empty:
                    keep = [group_for(p, f, fmap, pmap) == self.group
                            for p, f in zip(self._df["parser"], self._df["folder"])]
                    self._df = self._df[keep]
        except Exception as e:
            self._df, self._rows = pd.DataFrame(columns=COLS), []
            self.lbl_updated.setText(f"Could not read exports: {e}")
            return
        self._fill_table()
        self.lbl_updated.setText(f"Updated {self._now:%H:%M:%S}"
                                 + ("" if srcs else " · no parser writes TXT files"))
        self._select_key(sel)

    def _fill_table(self):
        from utils.Email_parser import ui_theme
        c = ui_theme.colors()
        lvl_fg = {"green": c["green"], "amber": c["amber"], "red": c["red"], "none": c["red"],
                  "unknown": c["hint"]}
        lvl_bg = {"green": c["green_bg"], "amber": c["amber_bg"], "red": "#4c1d1d" if ui_theme.is_dark() else "#fde2e1",
                  "none": "#4c1d1d" if ui_theme.is_dark() else "#fde2e1"}
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(self._rows))
        for r, row in enumerate(self._rows):
            a = row["avail"]
            iv = row["interval_s"]
            vals = [
                row["parser"], row["folder"] or "(folder not known yet)", row["type"],
                _ts(row["last_data"]), _ts(row["last_written"]),
                fmt_age(row["age_s"]) if row["last_written"] is not None else "No exports",
                str(row["files"]),
                (av.fmt_interval(iv) + (" (set)" if row["interval_src"] == "set" else "")) if iv else "—",
                a.text() if a else "—",
                fmt_age(row["delay_s"]) if row["delay_s"] is not None else "—",
                str(row["empty"]) if row["empty"] else "",
                str(row["ftp_failed"]) if row["ftp_failed"] else "",
                row["last_file"],
            ]
            for col, text in enumerate(vals):
                it = QTableWidgetItem(text)
                it.setData(Qt.ItemDataRole.UserRole, (row["parser"], row["folder"], row["type"]))
                if col in (6, 10, 11):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(r, col, it)
            lvl = row["level"]
            for col in (5, 8):
                it = self.table.item(r, col)
                if lvl in lvl_bg:
                    it.setBackground(QColor(lvl_bg[lvl]))
                it.setForeground(QColor(lvl_fg.get(lvl, c["text"])))
            if a:
                al = av.level_for_pct(a.pct)
                ai = self.table.item(r, 8)
                ai.setBackground(QColor(av.LEVEL_FILL[al]))
                ai.setForeground(QColor(av.LEVEL_TEXT[al]))
                ai.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                ai.setToolTip(a.tooltip() + "\nGreen >= 85 %, amber >= 75 %, red below.")
            self.table.item(r, 7).setToolTip("Double-click to set the expected interval for this export type.")
            if row["ftp_failed"]:
                self.table.item(r, 11).setForeground(QColor(c["red"]))
            if row["empty"]:
                self.table.item(r, 10).setToolTip("Emails with no data line (written as #S,…,EMPTY).")
            if row["disk_only"]:
                self.table.item(r, 1).setToolTip("Only files on disk so far: the email folder is known once "
                                                 "the parser writes this type again.")
            if lvl == "none":
                self.table.item(r, 5).setToolTip("This email folder wrote no files in the period.")
        self.table.resizeColumnsToContents()

    # -------------------------------------------------- selection / detail
    def _selected_key(self):
        it = self.table.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _select_key(self, key):
        r = 0
        if key:
            for i in range(self.table.rowCount()):
                if self.table.item(i, 0).data(Qt.ItemDataRole.UserRole) == key:
                    r = i
                    break
        if self.table.rowCount():
            self.table.selectRow(r)
        else:
            self._show_detail()

    def _current_row(self) -> Optional[Dict[str, Any]]:
        key = self._selected_key()
        for row in self._rows:
            if key and (row["parser"], row["folder"], row["type"]) == tuple(key):
                return row
        return None

    def _show_detail(self):
        row = self._current_row()
        g = pd.DataFrame(columns=COLS)
        if row is not None and not self._df.empty:
            d = self._df
            g = d[(d["parser"] == row["parser"]) & (d["folder"] == row["folder"]) & (d["type"] == row["type"])]
        self._draw_chart(row, g)
        g = g[(g["data_time"] >= self._start) | (g["written"] >= self._start)]
        g = g.sort_values(["data_time", "written"], ascending=False).head(500)
        self.files.setRowCount(len(g))
        for r, (_i, x) in enumerate(g.iterrows()):
            delay = ((x["written"] - x["received"]).total_seconds()
                     if pd.notna(x["written"]) and pd.notna(x["received"]) else None)
            vals = [_ts(x["data_time"]), x["file"], _ts(x["written"]),
                    fmt_age(delay) if delay is not None else "—",
                    "" if pd.isna(x["lines"]) else str(int(x["lines"])),
                    "yes" if x["empty"] else "", x["ftp"] or "",
                    "export log" if x["origin"] == "log" else "file on disk"]
            for col, text in enumerate(vals):
                self.files.setItem(r, col, QTableWidgetItem(text))

    def _draw_chart(self, row, g: pd.DataFrame):
        from utils.charts.base import alert_chart_colors
        c = alert_chart_colors()
        self.fig.clear()
        self.fig.set_facecolor(c["fig_bg"])
        ax = self.fig.add_subplot(111)
        ax.set_facecolor(c["ax_bg"])
        for s in ax.spines.values():
            s.set_color(c["spine"])
        ax.tick_params(colors=c["tick"], labelsize=8)
        if row is None or g.empty or not row.get("interval_s"):
            ax.text(0.5, 0.5, "Select an export type with files to see its availability",
                    ha="center", va="center", color=c["label"], transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
            self.canvas.draw_idle()
            return
        hourly = self._days() <= 3
        ts = g["data_time"].dropna()
        end = max(self._now, ts.max())
        s = buckets(ts, max(self._start, ts.min()), end, row["interval_s"], "h" if hourly else "D")
        width = (1 / 24 if hourly else 1) * 0.85
        cols = [av.LEVEL_FILL[av.level_for_pct(p)] for p in s.fillna(0)]
        ax.bar(s.index, s.fillna(0).values, width=width, color=cols, align="edge")
        ax.set_ylim(0, 105)
        ax.set_ylabel("Availability %", color=c["label"], fontsize=8)
        ax.grid(axis="y", color=c["grid"], linewidth=0.5)
        a = row["avail"]
        ax.set_title(f"{row['parser']} · {row['folder'] or '?'} · {row['type']}"
                     + (f" — {a.text()} ({a.received}/{a.expected})" if a else ""),
                     color=c["title"], fontsize=9)
        import matplotlib.dates as mdates
        loc = mdates.AutoDateLocator(minticks=3, maxticks=8)
        ax.xaxis.set_major_locator(loc)
        ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(loc))
        self.canvas.draw_idle()

    # -------------------------------------------------- actions
    def _edit_interval(self):
        row = self._current_row()
        if row is None or row["type"] == "—":
            QMessageBox.information(self, "Expected interval", "Select an export type first.")
            return
        key = interval_key(row["parser"], row["type"])
        g = self._df[(self._df["parser"] == row["parser"]) & (self._df["type"] == row["type"])]
        auto = av.infer_interval_s(g["data_time"].dropna().to_numpy())
        cur = project_context.interval_override_min(key) or 0
        minutes, ok = QInputDialog.getInt(
            self, "Expected interval",
            f"{row['parser']} · {row['type']}\n\nOne file expected every … minutes\n"
            f"(0 = auto-detect: currently {av.fmt_interval(auto)}).", int(cur), 0, 10080, 1)
        if not ok:
            return
        project_context.set_interval_override_min(key, minutes or None)
        save = _hooks.get("save")
        if save:
            try:
                save()
            except Exception:
                pass
        self.refresh()

    # -------------------------------------------------- daily availability chart
    HISTORY_DAYS = 400            # the export log keeps 400 days

    def _availability_series(self, parser: str, folder: str, ftype: str):
        """(sorted data times, interval s, 'auto'|'set') of one export type over its whole kept history."""
        srcs = [(n, c) for n, c in file_sources() if n == parser]
        df, _f = load(srcs, pd.Timestamp.now() - pd.Timedelta(days=self.HISTORY_DAYS))
        if df.empty:
            return None, None, "auto"
        g = df[(df["folder"] == folder) & (df["type"] == ftype)]
        ts = np.sort(g["data_time"].dropna().to_numpy(dtype="datetime64[ns]"))
        ov = project_context.interval_override_min(interval_key(parser, ftype))
        if ov:
            return ts, ov * 60.0, "set"
        return ts, av.infer_interval_s(ts), "auto"

    def _open_availability(self):
        row = self._current_row()
        if row is None or row["type"] == "—":
            QMessageBox.information(self, "Daily availability", "Select an export type first.")
            return
        from utils.availability_view import AvailabilityViewDialog
        parser, folder, ftype = row["parser"], row["folder"], row["type"]
        cache = {}

        def data():
            cache["d"] = self._availability_series(parser, folder, ftype)
            return cache["d"]

        def now():
            # file data times can run ahead of this PC's clock (files named in another time zone)
            wall = pd.Timestamp.now()
            ts = (cache.get("d") or (None,))[0]
            return max(wall, pd.Timestamp(ts[-1])) if ts is not None and len(ts) else wall

        leaf = " > ".join((folder or "").split(" > ")[-2:]) or parser   # parent + folder: B3 > L8 vs B4 > L8
        try:
            dlg = AvailabilityViewDialog(f"{leaf} · {ftype}", data, on_edit_interval=self._edit_interval,
                                         parent=self, now=now, unit="file")
            dlg.setWindowTitle(f"{parser} · {folder} · {ftype} — Daily availability")
        except Exception as e:
            QMessageBox.critical(self, "Daily availability", f"Could not open the chart:\n{e}")
            return
        dlg.exec()

    def _open_folder(self):
        row = self._current_row()
        for name, cfg in file_sources():
            if row is None or name == row["parser"]:
                d = getattr(cfg, "output_dir", "")
                if d and os.path.isdir(d):
                    QDesktopServices.openUrl(QUrl.fromLocalFile(d))
                    return
        QMessageBox.information(self, "Open folder", "This parser has no local output folder.")

"""Daily data-availability viewer (opened from the Summary page's Availability column).

One bar per calendar day (green >= 85 %, amber >= 75 %, red below), the 85 % / 75 % thresholds, and the
mean with a ±1 standard-deviation band so the day-to-day variation over the chosen span is visible.
Today is a partial day: its expected count runs only up to now.
"""
from __future__ import annotations

import re
from typing import Callable, Optional, Tuple, Union

import numpy as np
import pandas as pd
import matplotlib.dates as mdates
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas, NavigationToolbar2QT
from matplotlib.figure import Figure
from matplotlib.patches import Patch
from matplotlib.lines import Line2D
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QComboBox, QToolButton, QTableWidget, QTableWidgetItem,
    QFileDialog, QMessageBox, QHeaderView,
)

from utils import availability as av
from utils.charts.base import alert_chart_colors

# (times, interval seconds, "auto" | "set")
DataFn = Callable[[], Tuple[Optional[np.ndarray], Optional[float], str]]

RANGES = {"7 d": 7, "14 d": 14, "30 d": 30, "90 d": 90, "All": None}


class AvailabilityViewDialog(QDialog):
    def __init__(self, table: str, get_data: DataFn, on_edit_interval: Optional[Callable[[], None]] = None,
                 parent=None, now: Union[None, pd.Timestamp, Callable[[], pd.Timestamp]] = None,
                 unit: str = "reading"):
        super().__init__(parent)
        self.table_name = table
        self._get_data = get_data
        self._on_edit_interval = on_edit_interval
        self._now = now                      # None = wall clock; a timestamp (tests) or a callable
        self._unit = unit                    # "reading" (database projects) or "file" (TXT exports)
        self.daily_df = pd.DataFrame()
        self.setWindowTitle(f"{table} — Daily availability")
        self.setMinimumSize(980, 600)

        lay = QVBoxLayout(self)
        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("Range:"))
        self.range_combo = QComboBox()
        self.range_combo.addItems(list(RANGES))
        self.range_combo.setCurrentText("30 d")
        self.range_combo.currentTextChanged.connect(lambda _t: self._rebuild())
        self.refresh_btn = QToolButton(); self.refresh_btn.setText("⟳ Refresh")
        self.refresh_btn.clicked.connect(self._rebuild)
        self.stats_label = QLabel(" ")
        self.stats_label.setTextFormat(Qt.TextFormat.RichText)
        self.interval_btn = QToolButton(); self.interval_btn.setText("⚙ Expected interval…")
        self.interval_btn.clicked.connect(self._edit_interval)
        self.interval_btn.setEnabled(on_edit_interval is not None)
        self.export_btn = QToolButton(); self.export_btn.setText("⬇ Export report…")
        self.export_btn.clicked.connect(self._export_report)
        ctrl.addWidget(self.range_combo); ctrl.addWidget(self.refresh_btn)
        ctrl.addStretch(1); ctrl.addWidget(self.stats_label); ctrl.addStretch(1)
        ctrl.addWidget(self.interval_btn); ctrl.addWidget(self.export_btn)
        lay.addLayout(ctrl)

        self.fig = Figure(figsize=(8.4, 4.2), tight_layout=True)
        self.canvas = FigureCanvas(self.fig)
        self.ax = self.fig.add_subplot(111)
        self.toolbar = NavigationToolbar2QT(self.canvas, self)
        lay.addWidget(self.toolbar)
        lay.addWidget(self.canvas, 2)

        self.table = QTableWidget(0, 5, self)
        self.table.setHorizontalHeaderLabels(["Day", "Availability %", "Received", "Expected", "Status"])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        lay.addWidget(self.table, 1)

        self._rebuild()

    # ---------------- data ----------------
    def _now_ts(self) -> pd.Timestamp:
        if callable(self._now):
            return pd.Timestamp(self._now())
        if self._now is not None:
            return pd.Timestamp(self._now)
        return pd.Timestamp.now(tz=av._local_zone()).tz_localize(None)

    def window(self) -> Tuple[Optional[pd.Timestamp], pd.Timestamp]:
        """(start, now) of the selected range: the last N calendar days including today; All -> (None, now)."""
        now = self._now_ts()
        days = RANGES.get(self.range_combo.currentText())
        return (None if days is None else now.normalize() - pd.Timedelta(days=days - 1)), now

    def _compute(self):
        ts, iv, src = self._get_data()
        if ts is None or len(ts) == 0 or not iv:
            return pd.DataFrame(), iv, src
        start, now = self.window()
        d = av.daily_detail(ts, start=start, end=now, interval_s=iv, now=now)
        if not d.empty:
            d["level"] = [av.level_for_pct(p) for p in d["pct"]]
            d["partial"] = d.index == now.normalize()
        return d, iv, src

    # ---------------- drawing ----------------
    def _rebuild(self):
        c = alert_chart_colors()
        self.ax.clear()
        self.fig.patch.set_facecolor(c["fig_bg"])
        self.ax.set_facecolor(c["ax_bg"])
        d, iv, src = self._compute()
        self.daily_df = d
        if d.empty:
            self.ax.text(0.5, 0.5, "No data available for the selected range.", ha="center", va="center",
                         transform=self.ax.transAxes, color="#9ca3af", fontsize=11)
            self.ax.set_xticks([]); self.ax.set_yticks([])
            self.canvas.draw_idle()
            self.table.setRowCount(0)
            self.stats_label.setText(" ")
            return

        days = d.index
        pct = d["pct"].to_numpy(dtype=float)
        # Stats over complete days (today is partial); fall back to all days if only today is shown
        full = d[~d["partial"]] if (~d["partial"]).any() else d
        mean, std = float(full["pct"].mean()), float(full["pct"].std(ddof=0))
        worst_day = full["pct"].idxmin()

        # Bars (status colour); today's partial bar hatched
        x = mdates.date2num(days.to_pydatetime())
        width = 0.8 if len(days) <= 120 else 1.0
        cols = [av.LEVEL_FILL[l] for l in d["level"]]
        bars = self.ax.bar(x, pct, width=width, color=cols, edgecolor=cols, linewidth=0.6, zorder=3)
        for b, partial in zip(bars, d["partial"]):
            if partial:
                b.set_alpha(0.55); b.set_hatch("///")

        # Mean ± 1 σ (complete days)
        span = (x[0] - 0.5, x[-1] + 0.5)
        self.ax.axhspan(max(0.0, mean - std), min(100.0, mean + std), color="#3b82f6", alpha=0.22,
                        linewidth=0, zorder=1)
        self.ax.axhline(mean, color="#3b82f6", linewidth=1.6, zorder=4)
        # Thresholds
        self.ax.axhline(av.GREEN_MIN_PCT, color="#2f9e44", linestyle="--", linewidth=1.1, alpha=0.9, zorder=2)
        self.ax.axhline(av.AMBER_MIN_PCT, color="#f59f00", linestyle="--", linewidth=1.1, alpha=0.9, zorder=2)

        # Axes: explicit limits so the range always fills the chart (ax.clear() keeps old x data-limits)
        start, now = self.window()
        x_lo = mdates.date2num(start.to_pydatetime()) - 0.5 if start is not None else span[0]
        self.ax.set_xlim(min(x_lo, span[0]), span[1])
        # Zoom to the data so day-to-day variation is visible; always keep the 75 % line in view
        y_lo = max(0.0, np.floor((min(float(np.nanmin(pct)), av.AMBER_MIN_PCT) - 8.0) / 10.0) * 10.0)
        self.ax.set_ylim(y_lo, 102)
        for sp in ("top", "right"):
            self.ax.spines[sp].set_visible(False)
        self.ax.spines["left"].set_color(c["spine"]); self.ax.spines["bottom"].set_color(c["spine"])
        self.ax.set_axisbelow(True)
        self.ax.yaxis.grid(True, linestyle="--", color=c["grid"], linewidth=0.8)
        self.ax.tick_params(colors=c["tick"], labelsize=9)
        self.ax.set_ylabel("Availability (%)", color=c["label"], fontsize=10, labelpad=8)
        self.ax.set_xlabel("Day (local)", color=c["label"], fontsize=10, labelpad=6)
        self.ax.set_title(f"{self.table_name}: daily availability  (one {self._unit} every {av.fmt_interval(iv)}, "
                          f"{'set' if src == 'set' else 'auto'})", color=c["title"], fontsize=11,
                          fontweight="bold", pad=10)
        self.ax.xaxis_date()
        locator = mdates.AutoDateLocator(minticks=3, maxticks=10)
        self.ax.xaxis.set_major_locator(locator)
        self.ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))

        handles = [Patch(color=av.LEVEL_FILL["green"], label=f"≥ {av.GREEN_MIN_PCT:.0f}%"),
                   Patch(color=av.LEVEL_FILL["amber"], label=f"≥ {av.AMBER_MIN_PCT:.0f}%"),
                   Patch(color=av.LEVEL_FILL["red"], label=f"< {av.AMBER_MIN_PCT:.0f}%"),
                   Line2D([], [], color="#3b82f6", linewidth=1.6, label=f"mean {mean:.1f}%"),
                   Patch(color="#3b82f6", alpha=0.25, label=f"±1σ ({std:.1f} pts)")]
        if d["partial"].any():
            handles.append(Patch(facecolor="none", edgecolor="#9ca3af", hatch="///", label="today (partial)"))
        self.ax.legend(handles=handles, loc="upper center", bbox_to_anchor=(0.5, -0.16), fontsize=8, ncol=len(handles), framealpha=0.92,
                       edgecolor=c["legend_edge"], facecolor=c["legend_bg"], labelcolor=c["label"])
        self.fig.tight_layout(pad=1.4)
        self.canvas.draw_idle()

        n_green = int((full["level"] == "green").sum())
        lv = av.level_for_pct(mean)
        self.stats_label.setText(
            f"Mean <b style='color:{av.LEVEL_FILL[lv]}'>{mean:.1f}%</b> &nbsp;•&nbsp; σ {std:.1f} pts"
            f" &nbsp;•&nbsp; worst {full.loc[worst_day, 'pct']:.0f}% ({worst_day:%d %b})"
            f" &nbsp;•&nbsp; {n_green}/{len(full)} days ≥ {av.GREEN_MIN_PCT:.0f}%")

        self.table.setRowCount(0)
        for day, row in d.iloc[::-1].iterrows():      # newest first
            r = self.table.rowCount(); self.table.insertRow(r)
            label = f"{day:%Y-%m-%d %a}" + ("  (partial)" if row["partial"] else "")
            vals = [label, f"{row['pct']:.1f}", f"{int(row['received']):,}", f"{int(row['expected']):,}",
                    str(row["level"]).upper()]
            for ci, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if ci:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(r, ci, it)

    # ---------------- actions ----------------
    def _edit_interval(self):
        if self._on_edit_interval:
            self._on_edit_interval()
            self._rebuild()

    def _export_report(self, path: Optional[str] = None):
        if not path:
            path, _ = QFileDialog.getSaveFileName(
                self, "Export daily availability",
                re.sub(r"[^\w.-]+", "_", self.table_name).strip("_") + "_daily_availability.csv", "CSV files (*.csv)")
        if not path:
            return
        d = self.daily_df
        if d.empty:
            QMessageBox.information(self, "Export", "No data to export.")
            return
        try:
            out = d.copy()
            out.index.name = "day"
            out["pct"] = out["pct"].round(2)
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(f"# Daily availability report: {self.table_name}\n")
                f.write(f"# Range: {self.range_combo.currentText()}\n")
                out[["received", "expected", "pct", "level", "partial"]].to_csv(f, date_format="%Y-%m-%d")
        except Exception as e:
            QMessageBox.critical(self, "Export error", str(e))
            return
        if not getattr(self, "_quiet_export", False):
            QMessageBox.information(self, "Export", f"Saved report to:\n{path}")

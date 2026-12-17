# utils/charts/availability_chart.py
"""
"Availability" chart type: data availability % for one project, per day (or week),
with the overall % for the shown period as the title. It follows the project page's
date/time filters: the period is the filter's start/end (clipped to the first reading
and to now), so time with no data at all inside the period counts as missing.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

import pandas as pd
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
import matplotlib.dates as mdates

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QDialog, QFormLayout, QLineEdit, QSpinBox, QComboBox, QDialogButtonBox, QLabel,
)

from utils.charts import register, TypeHandlerBase, ChartSpec
from utils.charts.base import alert_chart_colors
from utils import availability as av


def _bar_color(pct: float, dark: bool) -> str:
    lvl = av.level_for_pct(pct)
    return {"green": "#2f9e44", "amber": "#f59f00", "red": "#e03131"}.get(lvl, "#868e96")


def _host_page(w: QWidget):
    """The project page (TableTab) this chart sits on, if any (for its filter range and table name)."""
    p = w.parent() if w is not None else None
    while p is not None:
        if hasattr(p, "get_datetime_from_widgets") and hasattr(p, "table_name"):
            return p
        p = p.parent()
    return None


class AvailabilityRenderer(QWidget):
    def __init__(self, spec: ChartSpec, get_df: Callable[[], pd.DataFrame],
                 get_df_full: Optional[Callable[[], pd.DataFrame]], parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.spec = spec
        self.get_df = get_df
        self.get_df_full = get_df_full or get_df
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.canvas = FigureCanvas(Figure(figsize=(6, 3), tight_layout=True))
        self.ax = self.canvas.figure.add_subplot(111)
        lay.addWidget(self.canvas)
        self.refresh_data()

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh_data()

    def refresh_data(self):
        c = alert_chart_colors()
        dark = c["fig_bg"] != "#ffffff"
        fig, ax = self.canvas.figure, self.ax
        ax.clear()
        fig.set_facecolor(c["fig_bg"])
        ax.set_facecolor(c["ax_bg"])
        for sp in ax.spines.values():
            sp.set_color(c["spine"])
        ax.tick_params(colors=c["tick"], labelsize=8)

        full = self.get_df_full() if self.get_df_full else None
        tcol = self.spec.payload.get("time_col") or "__dt_iso"
        if full is None or full.empty or tcol not in full.columns:
            ax.text(0.5, 0.5, "No time column", ha="center", va="center", color=c["tick"])
            self.canvas.draw_idle()
            return

        host = _host_page(self)
        table = getattr(host, "table_name", "") if host is not None else ""
        start = end = None
        if host is not None:
            try:
                start, end = host.get_datetime_from_widgets()
            except Exception:
                start = end = None

        ts_all = full[tcol]
        iv_min = float(self.spec.payload.get("interval_min") or 0)
        if iv_min > 0:
            interval_s, src = iv_min * 60.0, "set"
        else:
            interval_s, src = av.interval_for(table, ts_all) if table else (av.infer_interval_s(ts_all), "auto")
        res = av.compute(ts_all, start=start, end=end, interval_s=interval_s, interval_source=src)
        if res is None:
            ax.text(0.5, 0.5, "Not enough data", ha="center", va="center", color=c["tick"])
            self.canvas.draw_idle()
            return

        per = self.spec.payload.get("per", "day")
        daily = av.daily(ts_all, start=start, end=end, interval_s=res.interval_s)
        if per == "week" and not daily.empty:
            daily = daily.resample("W-MON", label="left", closed="left").mean()
        if not daily.empty:
            width = 5.6 if per == "week" else 0.8
            ax.bar(daily.index, daily.values, width=width, align="edge",
                   color=[_bar_color(v, dark) for v in daily.values])
            ax.set_ylim(0, 105)
            ax.axhline(100, color=c["grid"], lw=0.8, ls="--")
            loc = mdates.AutoDateLocator()
            ax.xaxis.set_major_locator(loc)
            ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(loc))
        ax.set_ylabel("% of expected", color=c["label"], fontsize=8)
        title = self.spec.payload.get("title") or self.spec.title or "Data availability"
        ax.set_title(f"{title}: {res.pct:.0f}%  ({res.received:,}/{res.expected:,}, every "
                     f"{av.fmt_interval(res.interval_s)})", color=c["title"], fontsize=9)
        ax.grid(True, axis="y", color=c["grid"], lw=0.5)
        self.setToolTip(res.tooltip())
        self.canvas.draw_idle()


class AvailabilityEditor(QDialog):
    def __init__(self, spec: ChartSpec, parent=None):
        super().__init__(parent)
        self.spec = spec
        self.setWindowTitle("Data availability chart")
        f = QFormLayout(self)
        self.ed_title = QLineEdit(spec.payload.get("title") or spec.title or "Data availability")
        self.sp_iv = QSpinBox()
        self.sp_iv.setRange(0, 10080)
        self.sp_iv.setSuffix(" min")
        self.sp_iv.setSpecialValueText("Project setting / auto")
        self.sp_iv.setValue(int(float(spec.payload.get("interval_min") or 0)))
        self.cb_per = QComboBox()
        self.cb_per.addItems(["day", "week"])
        self.cb_per.setCurrentText(spec.payload.get("per", "day"))
        f.addRow("Title", self.ed_title)
        f.addRow("Expected every", self.sp_iv)
        f.addRow("Bar per", self.cb_per)
        hint = QLabel("Leave 'Expected every' at the first value to use the interval set on the Summary page "
                      "(click a project's Availability cell), or the auto-detected one.")
        hint.setWordWrap(True)
        f.addRow(hint)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def accept(self):
        self.spec.title = self.ed_title.text().strip() or "Data availability"
        self.spec.payload["title"] = self.spec.title
        self.spec.payload["interval_min"] = int(self.sp_iv.value())
        self.spec.payload["per"] = self.cb_per.currentText()
        super().accept()


@register
class AvailabilityHandler(TypeHandlerBase):
    kind = "Availability"

    def default_payload(self, columns: List[str], get_df: Callable[[], pd.DataFrame]) -> Dict[str, Any]:
        return {"title": "Data availability", "time_col": "__dt_iso", "interval_min": 0, "per": "day"}

    def create_editor(self, spec: ChartSpec, columns: List[str], parent: Optional[QWidget] = None) -> QDialog:
        return AvailabilityEditor(spec, parent)

    def create_renderer(self, spec: ChartSpec, get_df: Callable[[], pd.DataFrame], columns: List[str],
                        parent: Optional[QWidget] = None,
                        get_df_full: Optional[Callable[[], pd.DataFrame]] = None) -> QWidget:
        return AvailabilityRenderer(spec, get_df, get_df_full, parent)

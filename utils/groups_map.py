"""
utils/groups_map.py
===================
Small map for the Monitoring summary: one marker per folder group (SEAI, Ecowende, …) at the
median of its projects' latest GPS positions, coloured by the group's worst status
(availability and time since the last data: green / amber / red). Click a marker to open the
group page. Land: Natural Earth 1:50m outlines drawn as vector shapes (resource/maps, offline,
public domain), so coastlines stay sharp at any zoom; colours follow the dark / light theme.
"""
from __future__ import annotations

import os
import sys
from typing import Any, Callable, Dict, List, Optional

import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QToolTip, QVBoxLayout, QWidget

LEVEL_RANK = {"unknown": 0, "off": 0, "green": 1, "amber": 2, "red": 3}
LEVEL_FILL = {"green": "#2f9e44", "amber": "#f59f00", "red": "#e03131", "unknown": "#868e96", "off": "#868e96"}

_LAND = None

# (ocean, land, coastline, label text, label box) per theme
_MAP_COLORS = {
    True: ("#0c1a2b", "#334155", "#64748b", "#f1f5f9", "#0f172a"),
    False: ("#d6e6f5", "#f4f1ea", "#8a9bb0", "#111827", "#ffffff"),
}


def _land_rings():
    """Land outlines as a list of (N, 2) lon/lat arrays (loaded once)."""
    global _LAND
    if _LAND is None:
        import json
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        _LAND = []
        for p in (os.path.join(base, "resource", "maps", "world_land_50m.json"),
                  os.path.join(base, "resources", "maps", "world_land_50m.json")):
            if os.path.isfile(p):
                with open(p, encoding="utf-8") as f:
                    _LAND = [np.asarray(r, dtype=float) for r in json.load(f).get("rings", [])]
                break
    return _LAND


def worst(levels) -> str:
    out = "unknown"
    for lv in levels:
        if LEVEL_RANK.get(lv, 0) > LEVEL_RANK.get(out, 0):
            out = lv
    return out


class GroupsMapWidget(QWidget):
    def __init__(self, parent=None, open_group: Optional[Callable[[str], None]] = None):
        super().__init__(parent)
        self.open_group = open_group
        self._groups: List[Dict[str, Any]] = []
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        head = QHBoxLayout()
        t = QLabel("<b>Group locations</b>")
        head.addWidget(t)
        self.lbl_hint = QLabel("click a marker to open the group")
        self.lbl_hint.setStyleSheet("color: #8a94a6;")
        head.addWidget(self.lbl_hint)
        head.addStretch(1)
        self.chk_world = QCheckBox("Whole world")
        self.chk_world.toggled.connect(lambda *_: self._draw())
        head.addWidget(self.chk_world)
        v.addLayout(head)
        self.fig = Figure(figsize=(6, 2.4))
        self.fig.subplots_adjust(0, 0, 1, 1)
        self.canvas = FigureCanvas(self.fig)
        self.canvas.setMinimumHeight(150)
        self.canvas.mpl_connect("pick_event", self._on_pick)
        self.canvas.mpl_connect("motion_notify_event", self._on_move)
        v.addWidget(self.canvas, 1)
        self._scatter = None

    # groups: [{"name", "lat", "lon", "level", "tip"}]
    def set_groups(self, groups: List[Dict[str, Any]]) -> None:
        self._groups = [g for g in groups if g.get("lat") is not None and g.get("lon") is not None]
        self._draw()

    def _extent(self):
        if self.chk_world.isChecked() or not self._groups:
            return -180, 180, -70, 80
        lats = np.array([g["lat"] for g in self._groups])
        lons = np.array([g["lon"] for g in self._groups])
        cx, cy = (lons.min() + lons.max()) / 2, (lats.min() + lats.max()) / 2
        # keep the panel's shape so the map is not stretched; at least ~20° wide
        w_px, h_px = max(1, self.canvas.width()), max(1, self.canvas.height())
        span_x = max(20.0, (lons.max() - lons.min()) * 1.6, (lats.max() - lats.min()) * 1.6 * w_px / h_px)
        span_y = span_x * h_px / w_px
        x0, x1 = max(-180, cx - span_x / 2), min(180, cx + span_x / 2)
        y0, y1 = max(-85, cy - span_y / 2), min(85, cy + span_y / 2)
        return x0, x1, y0, y1

    def _draw(self):
        from matplotlib.collections import PolyCollection
        from utils.charts.base import is_app_dark_mode
        ocean, land, coast, txt, box = _MAP_COLORS[bool(is_app_dark_mode())]
        self.fig.clear()
        self.fig.set_facecolor(ocean)
        ax = self.fig.add_axes((0, 0, 1, 1))
        ax.set_axis_off()
        ax.set_facecolor(ocean)
        rings = _land_rings()
        if rings:
            ax.add_collection(PolyCollection(rings, facecolors=land, edgecolors=coast, linewidths=0.6,
                                             zorder=1, antialiased=True))
        x0, x1, y0, y1 = self._extent()
        ax.set_xlim(x0, x1)
        ax.set_ylim(y0, y1)
        ax.set_aspect("auto")
        self._scatter = None
        if self._groups:
            xs = [g["lon"] for g in self._groups]
            ys = [g["lat"] for g in self._groups]
            cols = [LEVEL_FILL.get(g.get("level", "unknown"), "#868e96") for g in self._groups]
            self._scatter = ax.scatter(xs, ys, s=110, c=cols, edgecolors="white", linewidths=1.6,
                                       zorder=3, picker=6)
            # markers close together at this zoom share one label (names stacked) next to them
            # "close" = would overlap on screen: ~110 px apart sideways, ~30 px up/down
            near_x = 110 * (x1 - x0) / max(1, self.canvas.width())
            near_y = 30 * (y1 - y0) / max(1, self.canvas.height())
            clusters: List[List[Dict[str, Any]]] = []
            for g in sorted(self._groups, key=lambda g_: (g_["lon"], -g_["lat"])):
                for cl in clusters:
                    if abs(cl[0]["lon"] - g["lon"]) < near_x and abs(cl[0]["lat"] - g["lat"]) < near_y:
                        cl.append(g)
                        break
                else:
                    clusters.append([g])
            for cl in clusters:
                lon = max(g_["lon"] for g_ in cl)
                lat = float(np.mean([g_["lat"] for g_ in cl]))
                ax.annotate("\n".join(g_["name"] for g_ in sorted(cl, key=lambda g_: -g_["lat"])), (lon, lat),
                            xytext=(9, 0), textcoords="offset points", fontsize=8, fontweight="bold", color=txt,
                            zorder=4, va="center", ha="left",
                            bbox=dict(boxstyle="round,pad=0.25", fc=box, ec=coast, lw=0.5, alpha=0.9))
        else:
            ax.text(0.5, 0.5, "No GPS positions in the projects yet", ha="center", va="center",
                    transform=ax.transAxes, fontsize=9, color=txt,
                    bbox=dict(boxstyle="round", fc=box, ec="none", alpha=0.9))
        self.canvas.draw_idle()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._groups and not self.chk_world.isChecked():
            self._draw()

    def _hit(self, event) -> Optional[Dict[str, Any]]:
        if self._scatter is None or event.inaxes is None:
            return None
        ok, info = self._scatter.contains(event)
        if ok and len(info.get("ind", [])):
            return self._groups[int(info["ind"][0])]
        return None

    def _on_pick(self, event):
        try:
            g = self._groups[int(event.ind[0])]
        except Exception:
            return
        if self.open_group:
            self.open_group(g["name"])

    def _on_move(self, event):
        g = self._hit(event)
        if g:
            self.canvas.setCursor(Qt.CursorShape.PointingHandCursor)
            QToolTip.showText(QCursor.pos(), g.get("tip", g["name"]), self.canvas)
        else:
            self.canvas.unsetCursor()

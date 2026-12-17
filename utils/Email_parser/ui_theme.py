"""
utils/Email_parser/ui_theme.py
==============================
Colours for the parser dialogs that match the app theme (resource/styles/dark.qss
or light.qss). Backgrounds of panels are left to the app stylesheet; only small
accents (status pills, highlighted cells) are set here, in both variants.
"""
from __future__ import annotations

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

DARK = {
    "accent": "#38bdf8", "text": "#e5e7eb", "hint": "#94a3b8", "grey": "#64748b", "border": "#334155",
    "green": "#4ade80", "green_bg": "#14532d", "amber": "#fbbf24", "amber_bg": "#422006", "red": "#f87171",
    "name_bg": "#16263f", "unnamed_bg": "#4a3508", "payload_bg": "#3d3209", "preview_bg": "#0f172a",
    "panel_bg": "#111827",
}
LIGHT = {
    "accent": "#0b5cad", "text": "#1f2937", "hint": "#5b6470", "grey": "#8a8a8a", "border": "#d0d7de",
    "green": "#1e7e34", "green_bg": "#e6f4ea", "amber": "#8a5a00", "amber_bg": "#fff3cd", "red": "#b00020",
    "name_bg": "#eef5ff", "unnamed_bg": "#fff3cd", "payload_bg": "#fff3cd", "preview_bg": "#f6f8fa",
    "panel_bg": "#ffffff",
}


def is_dark() -> bool:
    app = QApplication.instance()
    qss = app.styleSheet() if app is not None else ""
    if "Dark Theme" in qss:
        return True
    if "Light Theme" in qss:
        return False
    return str(QSettings("BuoyTools", "DBViewer").value("ui/theme", "light")).lower() == "dark"


def colors() -> dict:
    return dict(DARK if is_dark() else LIGHT)


def hint_css() -> str:
    return f"color: {colors()['hint']}; font-weight: normal;"


def pill(text: str, kind: str) -> str:
    """kind: 'ok' (green) or 'warn' (amber)."""
    c = colors()
    fg, bg = (c["green"], c["green_bg"]) if kind == "ok" else (c["amber"], c["amber_bg"])
    return f"<span style='background:{bg}; color:{fg};'>&nbsp;<b>{text}</b>&nbsp;</span>"

# utils/settings_dialog.py
from __future__ import annotations

from dataclasses import dataclass
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QCheckBox, QLabel,
    QDialogButtonBox, QWidget, QGroupBox, QComboBox, QFormLayout, QSpinBox
)

ORG = "BuoyTools"
APP = "DBViewer"

# UI prefs keys
_K_UI_THEME = "ui/theme"
_K_UI_ACCENT = "ui/accent"

THEME_LIGHT = "light"
THEME_DARK = "dark"

ACCENT_BLUE = "blue"
ACCENT_GREEN = "green"
ACCENT_ORANGE = "orange"
ACCENT_PURPLE = "purple"


def _get_bool(settings: QSettings, key: str, default: bool) -> bool:
    val = settings.value(key, default)
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on", "y")
    return bool(val)


def _get_int(settings: QSettings, key: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(settings.value(key, default))))
    except Exception:
        return default


@dataclass
class GuardrailSettings:
    # App lifecycle
    auto_restart_on_crash: bool = True
    auto_restart_on_exit:  bool = False
    # Email/Outlook resilience
    restart_outlook_on_outlook_errors: bool = True
    restart_app_on_outlook_errors:     bool = True
    restart_on_programmatic_close: bool = True
    # Long-running health
    restart_on_high_memory: bool = True     # restart (between parser runs) above memory_limit_mb
    memory_limit_mb: int = 3000
    nightly_maintenance: bool = True        # SQLite ANALYZE / optimize / WAL checkpoint around 03:00

    # keys in QSettings
    _K_CRASH   = "guard/auto_restart_on_crash"
    _K_EXIT    = "guard/auto_restart_on_exit"
    _K_PGM     = "guard/restart_on_programmatic_close"
    _K_RO_RE   = "guard/restart_outlook_on_outlook_errors"
    _K_RA_ROE  = "guard/restart_app_on_outlook_errors"
    _K_MEM     = "guard/restart_on_high_memory"
    _K_MEM_MB  = "guard/memory_limit_mb"
    _K_NIGHT   = "guard/nightly_maintenance"

    @classmethod
    def load(cls) -> "GuardrailSettings":
        s = QSettings(ORG, APP)
        return cls(
            auto_restart_on_crash=_get_bool(s, cls._K_CRASH, True),
            auto_restart_on_exit=_get_bool(s, cls._K_EXIT, False),
            restart_on_programmatic_close=_get_bool(s, cls._K_PGM, True),
            restart_outlook_on_outlook_errors=_get_bool(s, cls._K_RO_RE, True),
            restart_app_on_outlook_errors=_get_bool(s, cls._K_RA_ROE, True),
            restart_on_high_memory=_get_bool(s, cls._K_MEM, True),
            memory_limit_mb=_get_int(s, cls._K_MEM_MB, 3000, 500, 64000),
            nightly_maintenance=_get_bool(s, cls._K_NIGHT, True),
        )

    def save(self) -> None:
        s = QSettings(ORG, APP)
        s.setValue(self._K_CRASH, self.auto_restart_on_crash)
        s.setValue(self._K_EXIT, self.auto_restart_on_exit)
        s.setValue(self._K_PGM, self.restart_on_programmatic_close)
        s.setValue(self._K_RO_RE, self.restart_outlook_on_outlook_errors)
        s.setValue(self._K_RA_ROE, self.restart_app_on_outlook_errors)
        s.setValue(self._K_MEM, self.restart_on_high_memory)
        s.setValue(self._K_MEM_MB, int(self.memory_limit_mb))
        s.setValue(self._K_NIGHT, self.nightly_maintenance)


class SettingsDialog(QDialog):
    """
    Pop-out user settings for guardrails + display preferences.
    - Restart when I close the app (auto_restart_on_exit)
    - Restart on programmatic close
    - Auto-restart on crash
    - Auto-restart Outlook on Outlook errors
    - Restart app if Outlook errors persist
    - Theme (light/dark)
    - Accent (blue/green/orange/purple)
    """
    def __init__(self, initial: GuardrailSettings | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("User Settings")
        self._result = (initial or GuardrailSettings.load())

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        # ---- App lifecycle group ----
        grp_app = QGroupBox("App resilience")
        vl_app = QVBoxLayout(grp_app)

        self.chk_restart_on_exit = QCheckBox("Restart when I close the app")
        self.chk_restart_on_exit.setToolTip("If enabled, closing the window will relaunch the app automatically.")
        self.chk_restart_on_exit.setChecked(self._result.auto_restart_on_exit)

        self.chk_restart_on_programmatic = QCheckBox("Restart on programmatic close")
        self.chk_restart_on_programmatic.setToolTip(
            "If enabled, the app will also relaunch when it is closed programmatically (e.g., QCoreApplication.quit())."
        )
        self.chk_restart_on_programmatic.setChecked(self._result.restart_on_programmatic_close)

        self.chk_restart_on_crash = QCheckBox("Auto-restart on crash")
        self.chk_restart_on_crash.setToolTip(
            "If the app crashes unexpectedly, it will relaunch automatically (with throttling)."
        )
        self.chk_restart_on_crash.setChecked(self._result.auto_restart_on_crash)

        vl_app.addWidget(self.chk_restart_on_exit)
        vl_app.addWidget(self.chk_restart_on_programmatic)
        vl_app.addWidget(self.chk_restart_on_crash)

        # ---- Outlook group ----
        grp_outlook = QGroupBox("Email/Outlook guardrails")
        vl_out = QVBoxLayout(grp_outlook)

        self.chk_restart_outlook = QCheckBox("Auto-restart Outlook if Outlook/COM errors occur")
        self.chk_restart_outlook.setToolTip(
            "When parsing hits MAPI/COM errors (e.g. 'object could not be found'), "
            "Outlook will be restarted and the parser retried once."
        )
        self.chk_restart_outlook.setChecked(self._result.restart_outlook_on_outlook_errors)

        self.chk_restart_app_on_outlook = QCheckBox("Restart this app if Outlook errors persist after retry")
        self.chk_restart_app_on_outlook.setToolTip("If restarting Outlook didn’t help, the app will restart to recover.")
        self.chk_restart_app_on_outlook.setChecked(self._result.restart_app_on_outlook_errors)

        vl_out.addWidget(self.chk_restart_outlook)
        vl_out.addWidget(self.chk_restart_app_on_outlook)

        # ---- Long-running health ----
        grp_health = QGroupBox("Long-running health (for PCs that run for months)")
        form_h = QFormLayout(grp_health)
        self.chk_mem = QCheckBox("Restart the app if it uses more memory than")
        self.chk_mem.setChecked(self._result.restart_on_high_memory)
        self.chk_mem.setToolTip("Checked every 5 minutes. The restart waits until no parser is running, "
                                "saves the project and reopens it.")
        self.spin_mem = QSpinBox()
        self.spin_mem.setRange(500, 64000)
        self.spin_mem.setSingleStep(250)
        self.spin_mem.setSuffix(" MB")
        self.spin_mem.setValue(int(self._result.memory_limit_mb))
        mem_row = QHBoxLayout()
        mem_row.addWidget(self.chk_mem)
        mem_row.addWidget(self.spin_mem)
        mem_row.addStretch(1)
        form_h.addRow(mem_row)
        self.chk_night = QCheckBox("Tidy up the database every night (around 03:00, when no parser is running)")
        self.chk_night.setChecked(self._result.nightly_maintenance)
        self.chk_night.setToolTip("SQLite ANALYZE + optimize and a WAL checkpoint: keeps queries fast as data grows.")
        form_h.addRow(self.chk_night)
        self.spin_days = QSpinBox()
        self.spin_days.setRange(0, 3650)
        self.spin_days.setSuffix(" days")
        self.spin_days.setSpecialValueText("all data")
        self.spin_days.setValue(int(QSettings(ORG, APP).value("data/memory_days", 90)))
        self.spin_days.setToolTip("Project pages keep this much recent data in memory (0 = all). Picking an older "
                                  "start date on a project page loads the older data on demand.")
        form_h.addRow("Project pages keep in memory:", self.spin_days)

        # ---- Display group ----
        grp_display = QGroupBox("Display")
        form_disp = QFormLayout(grp_display)

        s = QSettings(ORG, APP)
        cur_theme = str(s.value(_K_UI_THEME, THEME_LIGHT)).strip().lower()
        cur_accent = str(s.value(_K_UI_ACCENT, ACCENT_BLUE)).strip().lower()

        self.cmb_theme = QComboBox(self)
        self.cmb_theme.addItems([THEME_LIGHT, THEME_DARK])
        i = self.cmb_theme.findText(cur_theme)
        if i >= 0:
            self.cmb_theme.setCurrentIndex(i)

        self.cmb_accent = QComboBox(self)
        self.cmb_accent.addItems([ACCENT_BLUE, ACCENT_GREEN, ACCENT_ORANGE, ACCENT_PURPLE])
        j = self.cmb_accent.findText(cur_accent)
        if j >= 0:
            self.cmb_accent.setCurrentIndex(j)

        form_disp.addRow("Theme:", self.cmb_theme)
        form_disp.addRow("Accent:", self.cmb_accent)

        # Info label
        info = QLabel("Note: Restarts are throttled to avoid loops.")
        info.setStyleSheet("color:#8a94a6;")
        info.setWordWrap(True)

        # Buttons
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)

        # Assemble
        root.addWidget(grp_app)
        root.addWidget(grp_outlook)
        root.addWidget(grp_health)
        root.addWidget(grp_display)
        root.addWidget(info)
        root.addWidget(btns)

    def _on_accept(self):
        # Guardrails
        self._result.auto_restart_on_exit = self.chk_restart_on_exit.isChecked()
        self._result.auto_restart_on_crash = self.chk_restart_on_crash.isChecked()
        self._result.restart_on_programmatic_close = self.chk_restart_on_programmatic.isChecked()

        self._result.restart_outlook_on_outlook_errors = self.chk_restart_outlook.isChecked()
        self._result.restart_app_on_outlook_errors = self.chk_restart_app_on_outlook.isChecked()
        self._result.restart_on_high_memory = self.chk_mem.isChecked()
        self._result.memory_limit_mb = int(self.spin_mem.value())
        self._result.nightly_maintenance = self.chk_night.isChecked()
        QSettings(ORG, APP).setValue("data/memory_days", int(self.spin_days.value()))

        # Display prefs
        s = QSettings(ORG, APP)
        s.setValue(_K_UI_THEME, self.cmb_theme.currentText())
        s.setValue(_K_UI_ACCENT, self.cmb_accent.currentText())

        self.accept()

    def result(self) -> GuardrailSettings:
        return self._result

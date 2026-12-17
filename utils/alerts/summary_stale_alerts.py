# utils/alerts/summary_stale_alerts.py
"""Summary-page "Since last" (Stale) settings: default/normalised payload, spec builder, project-table list."""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, Optional, List

from utils.constants import is_project_table
from utils.alerts import AlertSpec


def default_payload() -> Dict[str, Any]:
    """
    Single source of truth for Summary page stale settings.
    Safe to include extra keys; the Stale handler ignores unknown keys.
    """
    return {
        "amber_min": 30,
        "red_min": 60,
        "scope_all": False,  # False → since last; True → max historical gap
        "interval_min": 15,
        "email_cooldown_min": 240,

        # end-user controls
        "email_on_amber": True,
        "email_on_red": True,

        # existing controls
        "email_on_escalation": True,
        "email_on_recovery": False,

        "recipients": [],
        "threshold_min": 30,  # legacy
        "also_tables": [],
    }


def normalize_payload(payload: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    base = default_payload()
    if isinstance(payload, dict):
        base.update(payload)

    # keep legacy key consistent
    try:
        base["amber_min"] = int(base.get("amber_min") or base.get("threshold_min") or 30)
    except Exception:
        base["amber_min"] = 30

    try:
        base["red_min"] = int(base.get("red_min") or max(int(base["amber_min"]) * 2, 60))
    except Exception:
        base["red_min"] = max(int(base["amber_min"]) * 2, 60)

    if base["red_min"] < base["amber_min"]:
        base["red_min"] = base["amber_min"]

    base["threshold_min"] = int(base["amber_min"])
    return base


def build_spec_for_table(table: str, payload: Dict[str, Any]) -> AlertSpec:
    payload = normalize_payload(payload)
    return AlertSpec(
        id=table,
        kind="Stale",
        name=f"Since last — {table}",
        enabled=True,
        recipients=list(payload.get("recipients", []) or []),
        payload=payload,
    )


def list_user_tables(db_path: str) -> List[str]:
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

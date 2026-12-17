"""
utils/project_context.py
========================
Project-wide settings that several pages need at the same time (Summary page,
group pages, project tabs), kept in one place so they always agree:

- **Folder groups**: which projects (SQLite tables) belong together. A table made by
  the email parser from Outlook folder ``Inbox > Logger Data > SEAI > L1`` belongs to
  group ``SEAI`` (the folder above the buoy's folder). The user can override a table's
  group; overrides are saved in the project file (``groups.overrides``).
- **Expected data interval** per table, for the data-availability %. Auto-detected
  from the data (median gap) unless the user sets one (``availability.interval_min``).
- **Group page state** (compare-series selections, time range) per group.

The GUI fills this from the project file on open and reads it back on save.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence

ALL_GROUP = "All projects"
UNGROUPED = "Other"

_state: Dict[str, Any] = {
    "folder_paths": [],       # [[segment, ...], ...] from every configured parser
    "overrides": {},          # {table: group}
    "interval_min": {},       # {table: minutes}
    "pages": {},              # {group: page state}
}


# ------------------------------------------------------------------ table naming
def table_name_from_path(path: Sequence[str]) -> str:
    """Same rule the email parser uses to name a folder's table."""
    s = "_".join([str(seg).replace(" ", "_") for seg in path])
    return re.sub(r"\W+", "_", s) or "inbox"


# ------------------------------------------------------------------ load / save
def reset() -> None:
    _state["folder_paths"] = []
    _state["overrides"] = {}
    _state["interval_min"] = {}
    _state["pages"] = {}


def set_parser_folder_paths(paths: Iterable[Sequence[str]]) -> None:
    out: List[List[str]] = []
    for p in paths or []:
        seg = [str(s) for s in (p or []) if str(s).strip()]
        if seg and seg not in out:
            out.append(seg)
    _state["folder_paths"] = out


def folder_paths_from_parsers_payload(payload: Optional[Dict[str, Any]]) -> List[List[str]]:
    out: List[List[str]] = []
    for raw in (payload or {}).get("parsers", []) or []:
        core = raw.get("core", raw) or {}
        for p in core.get("folder_paths") or []:
            if isinstance(p, (list, tuple)) and p:
                out.append([str(s) for s in p])
    return out


def load_from_project(groups: Optional[Dict[str, Any]], availability: Optional[Dict[str, Any]]) -> None:
    g = groups or {}
    a = availability or {}
    _state["overrides"] = {str(k): str(v) for k, v in (g.get("overrides") or {}).items() if str(v).strip()}
    _state["pages"] = dict(g.get("pages") or {})
    im = {}
    for k, v in (a.get("interval_min") or {}).items():
        try:
            if float(v) > 0:
                im[str(k)] = float(v)
        except Exception:
            pass
    _state["interval_min"] = im


def groups_payload() -> Dict[str, Any]:
    return {"overrides": dict(_state["overrides"]), "pages": dict(_state["pages"])}


def availability_payload() -> Dict[str, Any]:
    return {"interval_min": dict(_state["interval_min"])}


# ------------------------------------------------------------------ groups
def _auto_group_from_path(path: Sequence[str]) -> str:
    seg = list(path or [])
    if len(seg) >= 2:
        return seg[-2]
    return seg[0] if seg else UNGROUPED


def _auto_group_from_name(table: str) -> str:
    """Fallback when no parser folder made this table: drop the last _part and the Inbox/Logger_Data prefix."""
    parts = [p for p in str(table).split("_") if p]
    if len(parts) <= 1:
        return UNGROUPED
    parts = parts[:-1]
    for prefix in (["Inbox"], ["Logger", "Data"]):
        if parts[:len(prefix)] == prefix and len(parts) > len(prefix):
            parts = parts[len(prefix):]
    return "_".join(parts) or UNGROUPED


def auto_groups(tables: Iterable[str]) -> Dict[str, str]:
    """{table: group} from the parser folders (no overrides)."""
    by_table: Dict[str, List[str]] = {}
    for p in _state["folder_paths"]:
        by_table.setdefault(table_name_from_path(p).lower(), p)

    out: Dict[str, str] = {}
    parents: Dict[str, set] = {}
    for t in tables:
        p = by_table.get(str(t).lower())
        if p:
            label = _auto_group_from_path(p)
            parents.setdefault(label, set()).add(tuple(p[:-1]))
            out[t] = label
        else:
            out[t] = _auto_group_from_name(t)

    # Two different parent folders with the same name -> use the last two segments
    clash = {lbl for lbl, ps in parents.items() if len(ps) > 1}
    if clash:
        for t in list(out):
            p = by_table.get(str(t).lower())
            if p and out[t] in clash and len(p) >= 3:
                out[t] = f"{p[-3]} > {p[-2]}"
    return out


def short_names(tables: Iterable[str]) -> Dict[str, str]:
    """{table: short display name}: the buoy's parent folder + its own folder, e.g.
    'Inbox_Ecowende_L8' -> 'Ecowende_L8', 'Inbox_Logger_Data_SEAI_L8' -> 'SEAI_L8'.
    Uses the parser folder path when known, else the name rule of the groups. Names that would
    clash (or tables that cannot be shortened) keep their full table name."""
    tables = list(tables)
    by_table: Dict[str, List[str]] = {}
    for p in _state["folder_paths"]:
        by_table.setdefault(table_name_from_path(p).lower(), p)
    out: Dict[str, str] = {}
    for t in tables:
        p = by_table.get(str(t).lower())
        if p and len(p) >= 2:
            out[t] = table_name_from_path(p[-2:])
        else:
            g = _auto_group_from_name(t)
            leaf = str(t).rsplit("_", 1)[-1]
            out[t] = f"{g}_{leaf}" if g != UNGROUPED and leaf and leaf != t else str(t)
    counts: Dict[str, int] = {}
    for v in out.values():
        counts[v.lower()] = counts.get(v.lower(), 0) + 1
    return {t: (v if counts[v.lower()] == 1 else t) for t, v in out.items()}


def group_of(table: str, tables_hint: Optional[Iterable[str]] = None) -> str:
    ov = _state["overrides"].get(table)
    if ov:
        return ov
    return auto_groups(list(tables_hint or [table])).get(table, UNGROUPED)


def table_groups(tables: Iterable[str]) -> Dict[str, List[str]]:
    """{group: [tables...]} in a stable order (groups A-Z, tables A-Z), overrides applied."""
    tables = list(tables)
    auto = auto_groups(tables)
    out: Dict[str, List[str]] = {}
    for t in tables:
        g = _state["overrides"].get(t) or auto.get(t) or UNGROUPED
        out.setdefault(g, []).append(t)
    return {g: sorted(out[g], key=str.lower) for g in sorted(out, key=str.lower)}


def overrides() -> Dict[str, str]:
    return dict(_state["overrides"])


def set_overrides(mapping: Dict[str, str]) -> None:
    _state["overrides"] = {str(k): str(v).strip() for k, v in (mapping or {}).items() if str(v).strip()}


# ------------------------------------------------------------------ expected interval
def interval_override_min(table: str) -> Optional[float]:
    v = _state["interval_min"].get(table)
    return float(v) if v else None


def set_interval_override_min(table: str, minutes: Optional[float]) -> None:
    if minutes and float(minutes) > 0:
        _state["interval_min"][table] = float(minutes)
    else:
        _state["interval_min"].pop(table, None)


# ------------------------------------------------------------------ group page state
def page_state(group: str) -> Dict[str, Any]:
    return dict(_state["pages"].get(group) or {})


def set_page_state(group: str, payload: Dict[str, Any]) -> None:
    _state["pages"][group] = dict(payload or {})


# ------------------------------------------------------------------ column helpers
TIME_COL_PREFERENCE = ["received_time", "timestamp", "datetime", "time", "date"]


def choose_time_column(cols: Sequence[str]) -> Optional[str]:
    lower = {str(c).lower(): c for c in cols}
    for n in TIME_COL_PREFERENCE:
        if n in lower:
            return lower[n]
    return None

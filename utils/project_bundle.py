"""
utils/project_bundle.py
=======================
Share HydraParse set-ups between computers.

1. **Parser package** (``*.hpparsers``, a zip): the selected email/webhook parsers
   with their lookup (header mapping) JSON files. Import adds them to the open
   project, writing the lookups into ``<project>/lookups`` and pointing the parsers
   at the project's database.

2. **Project bundle** (``*.hpproject``, a zip): everything needed to open a project on
   another computer: the project file (charts, summary, groups, alerts, time settings,
   parsers), a consistent snapshot of the database, the lookups, alert state and the
   parsers' checkpoint state (so the new computer carries on where this one stopped
   instead of re-reading the mailbox).

Paths inside a bundle are written as ``{PROJECT}/...`` and resolved to the folder the
bundle is unpacked into. Passwords (IMAP, FTP, webhook auth) are left out unless the
user asks to include them.

No Qt here, so it can be tested on its own.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import sqlite3
import zipfile
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

TOKEN = "{PROJECT}"
PARSERS_KIND = "hydraparse-parsers"
PROJECT_KIND = "hydraparse-project"
FORMAT_VERSION = 1
PARSERS_EXT = ".hpparsers"
PROJECT_EXT = ".hpproject"

SECRET_KEYS = ("imap_password", "ftp_password", "webhook_auth_header")
FILE_KEYS = ("lookup_path", "csv_source_config")           # files packaged with the parser
FOLDER_KEYS = ("output_dir", "bdc_backup_folder", "csv_source_folder")   # machine folders (not packaged)

Progress = Optional[Callable[[str], None]]


# ====================================================================== helpers
def _slug(s: str) -> str:
    s = (s or "").strip().lower()
    s = re.sub(r"[^a-z0-9_.-]+", "_", s)
    return re.sub(r"_+", "_", s).strip("._") or "parser"


def state_db_name(parser_name: str) -> str:
    """File name the email parser uses for a parser's checkpoint state."""
    return f".email_parser_state_{_slug(parser_name)}.db"


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(p))) if p else ""


def _fwd(p: str) -> str:
    return p.replace("\\", "/")


def _is_under(path: str, folder: str) -> bool:
    if not path or not folder:
        return False
    try:
        return os.path.commonpath([_norm(path), _norm(folder)]) == _norm(folder)
    except ValueError:
        return False


def _unique_arcname(name: str, used: set) -> str:
    base, ext = os.path.splitext(name)
    out, k = name, 2
    while out.lower() in used:
        out = f"{base}_{k}{ext}"
        k += 1
    used.add(out.lower())
    return out


def sqlite_snapshot(src_path: str, dst_path: str, busy_timeout_s: float = 15.0) -> None:
    """Consistent copy of a (possibly in-use) SQLite DB via the backup API.

    A read transaction is opened first (waiting at most *busy_timeout_s* for a writer),
    so the backup cannot spin forever on a lock; writers wait until the copy is done.
    """
    os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
    if os.path.exists(dst_path):
        os.remove(dst_path)
    src = sqlite3.connect(src_path, timeout=busy_timeout_s)
    try:
        src.execute("BEGIN")
        src.execute("SELECT count(*) FROM sqlite_master").fetchone()   # takes the shared lock (or times out)
        dst = sqlite3.connect(dst_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
        src.execute("COMMIT")
    finally:
        src.close()


def _parsers_list(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for raw in (payload or {}).get("parsers", []) or []:
        core = dict(raw.get("core", raw) or {})
        out.append({"name": raw.get("name") or core.get("parser_name") or "parser",
                    "refresh_tabs": bool(raw.get("refresh_tabs", False)), "core": core})
    return out


def strip_secrets(core: Dict[str, Any]) -> List[str]:
    removed = []
    for k in SECRET_KEYS:
        if core.get(k):
            core[k] = ""
            removed.append(k)
    return removed


def _add_lookup_files(zf: zipfile.ZipFile, src: str, used: set, notes: List[str], label: str) -> Optional[str]:
    """Add a lookup file (or every *.json in a lookup folder). Returns its path inside the zip."""
    if not src:
        return None
    if os.path.isfile(src):
        arc = "lookups/" + _unique_arcname(os.path.basename(src), used)
        zf.write(src, arc)
        return arc
    if os.path.isdir(src):
        folder = _unique_arcname(os.path.basename(os.path.normpath(src)) or "lookups", used)
        n = 0
        for fn in sorted(os.listdir(src)):
            p = os.path.join(src, fn)
            if os.path.isfile(p) and fn.lower().endswith(".json"):
                zf.write(p, f"lookups/{folder}/{fn}")
                n += 1
        notes.append(f"{label}: lookup folder with {n} file(s) included.")
        return f"lookups/{folder}"
    notes.append(f"{label}: lookup '{src}' not found on this computer, NOT included.")
    return None


def _portable_parsers(parsers: List[Dict[str, Any]], zf: zipfile.ZipFile, *, include_secrets: bool,
                      project_dir: str = "", project_db: str = "", db_token: str = "",
                      state_token: str = "") -> Tuple[List[Dict[str, Any]], List[str]]:
    """Copy parsers with their lookup files into *zf*, rewriting paths to TOKEN form."""
    notes: List[str] = []
    used: set = set()
    by_src: Dict[str, str] = {}
    out = []
    for p in parsers:
        core = dict(p["core"])
        label = p["name"]
        original = {k: core.get(k, "") for k in ("db_path", "state_dir") + FILE_KEYS + FOLDER_KEYS}
        for key in FILE_KEYS:
            src = (core.get(key) or "").strip()
            if not src:
                continue
            k = _norm(src)
            if k not in by_src:
                arc = _add_lookup_files(zf, src, used, notes, label)
                by_src[k] = arc or ""
            arc = by_src[k]
            core[key] = f"{TOKEN}/{arc}" if arc else ""
        db = (core.get("db_path") or "").strip()
        if db_token and db and project_db and _norm(db) == _norm(project_db):
            core["db_path"] = db_token
        elif db_token:
            if db:
                notes.append(f"{label}: writes to another database ({db}); that path is kept as it is.")
        else:
            core["db_path"] = ""            # parser package: the importing project decides
        core["state_dir"] = state_token
        for key in FOLDER_KEYS:
            v = (core.get(key) or "").strip()
            if v and project_dir and _is_under(v, project_dir):
                core[key] = f"{TOKEN}/" + _fwd(os.path.relpath(v, project_dir))
            elif v:
                notes.append(f"{label}: {key} '{v}' is a folder on this computer; check it after import.")
        if not include_secrets:
            removed = strip_secrets(core)
            if removed:
                notes.append(f"{label}: {', '.join(removed)} left out (re-enter after import).")
        core["parser_name"] = core.get("parser_name") or label
        out.append({"name": label, "refresh_tabs": p["refresh_tabs"], "core": core, "original_paths": original})
    return out, notes


def resolve_tokens(obj: Any, project_dir: str) -> Any:
    """Replace {PROJECT} in every string of *obj* with *project_dir* (forward slashes)."""
    base = _fwd(os.path.abspath(project_dir)).rstrip("/")
    if isinstance(obj, str):
        return obj.replace(TOKEN, base) if TOKEN in obj else obj
    if isinstance(obj, list):
        return [resolve_tokens(v, project_dir) for v in obj]
    if isinstance(obj, dict):
        return {k: resolve_tokens(v, project_dir) for k, v in obj.items()}
    return obj


def _manifest(kind: str, extra: Dict[str, Any]) -> Dict[str, Any]:
    m = {"kind": kind, "format_version": FORMAT_VERSION,
         "created": _dt.datetime.now().isoformat(timespec="seconds"),
         "computer": os.environ.get("COMPUTERNAME", ""), "app": "HydraParse"}
    m.update(extra)
    return m


def read_manifest(zip_path: str) -> Dict[str, Any]:
    with zipfile.ZipFile(zip_path) as zf:
        return json.loads(zf.read("manifest.json").decode("utf-8"))


def _safe_extract(zf: zipfile.ZipFile, dest: str, members: Optional[Iterable[str]] = None) -> None:
    dest_abs = os.path.abspath(dest)
    for name in (members if members is not None else zf.namelist()):
        target = os.path.abspath(os.path.join(dest_abs, name))
        if not (target == dest_abs or target.startswith(dest_abs + os.sep)):
            raise ValueError(f"Unsafe path in archive: {name}")
        if name.endswith("/"):
            os.makedirs(target, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with zf.open(name) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out)


# ====================================================================== parser packages
def export_parsers(dest_zip: str, parsers_payload: Dict[str, Any], *, indices: Optional[List[int]] = None,
                   include_secrets: bool = False) -> List[str]:
    """Write selected parsers + lookup files to *dest_zip*. Returns notes for the user."""
    parsers = _parsers_list(parsers_payload)
    if indices is not None:
        parsers = [p for i, p in enumerate(parsers) if i in set(indices)]
    if not parsers:
        raise ValueError("No parsers selected.")
    tmp = dest_zip + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        portable, notes = _portable_parsers(parsers, zf, include_secrets=include_secrets)
        zf.writestr("parsers.json", json.dumps({
            "global_interval_min": (parsers_payload or {}).get("global_interval_min", 15),
            "parsers": portable}, indent=2))
        zf.writestr("manifest.json", json.dumps(_manifest(PARSERS_KIND, {
            "parsers": [p["name"] for p in portable], "notes": notes,
            "secrets_included": bool(include_secrets)}), indent=2))
    os.replace(tmp, dest_zip)
    return notes


def read_parser_package(zip_path: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    with zipfile.ZipFile(zip_path) as zf:
        man = json.loads(zf.read("manifest.json").decode("utf-8"))
        if man.get("kind") != PARSERS_KIND:
            raise ValueError("This file is not a HydraParse parser package.")
        data = json.loads(zf.read("parsers.json").decode("utf-8"))
    return man, list(data.get("parsers") or [])


def _install_lookup(zf: zipfile.ZipFile, arc: str, lookups_dir: str, notes: List[str]) -> str:
    """Copy lookups/<arc> from the package into lookups_dir; never overwrite a different file."""
    rel = arc[len("lookups/"):] if arc.startswith("lookups/") else arc
    names = [n for n in zf.namelist() if n == arc or n.startswith(arc.rstrip("/") + "/")]
    if not names:
        return ""
    os.makedirs(lookups_dir, exist_ok=True)
    if names == [arc]:                                      # single file
        target = os.path.join(lookups_dir, os.path.basename(rel))
        data = zf.read(arc)
        if os.path.exists(target):
            with open(target, "rb") as f:
                same = f.read() == data
            if not same:
                base, ext = os.path.splitext(target)
                k = 2
                while os.path.exists(f"{base}_imported{k if k > 2 else ''}{ext}"):
                    k += 1
                target = f"{base}_imported{k if k > 2 else ''}{ext}"
                notes.append(f"Lookup {os.path.basename(rel)} differs from the one already in the project; "
                             f"saved as {os.path.basename(target)}.")
        if not os.path.exists(target):
            with open(target, "wb") as f:
                f.write(data)
        return _fwd(target)
    folder = os.path.join(lookups_dir, os.path.basename(rel.rstrip("/")))
    if os.path.isdir(folder) and os.listdir(folder):
        folder = folder + "_imported"
    os.makedirs(folder, exist_ok=True)
    for n in names:
        if n.endswith("/"):
            continue
        with open(os.path.join(folder, os.path.basename(n)), "wb") as f:
            f.write(zf.read(n))
    return _fwd(folder)


def import_parsers(zip_path: str, *, lookups_dir: str, db_path: str, existing_names: Iterable[str],
                   indices: Optional[List[int]] = None, auto_run: bool = False) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Parsers from a package, ready for EmailParserManager: lookups copied into *lookups_dir*,
    output pointed at *db_path* (DB-output parsers), names made unique. Returns (parsers, notes)."""
    _man, parsers = read_parser_package(zip_path)
    if indices is not None:
        parsers = [p for i, p in enumerate(parsers) if i in set(indices)]
    notes: List[str] = []
    names = {n.lower() for n in existing_names}
    out = []
    with zipfile.ZipFile(zip_path) as zf:
        installed: Dict[str, str] = {}
        for p in parsers:
            core = dict(p.get("core") or {})
            for key in FILE_KEYS:
                v = core.get(key) or ""
                if v.startswith(TOKEN + "/"):
                    arc = v[len(TOKEN) + 1:]
                    if arc not in installed:
                        installed[arc] = _install_lookup(zf, arc, lookups_dir, notes)
                    core[key] = installed[arc]
            if (core.get("output_format") or "db").lower() == "db":
                core["db_path"] = _fwd(db_path) if db_path else ""
            core["state_dir"] = ""                       # manager puts state beside the DB
            for key in FOLDER_KEYS:
                if TOKEN in (core.get(key) or ""):
                    core[key] = ""
            core["auto_run"] = bool(auto_run)
            core["reset_state_before_run"] = False
            name = p.get("name") or core.get("parser_name") or "parser"
            base, k = name, 2
            while name.lower() in names:
                name = f"{base} ({k})"
                k += 1
            names.add(name.lower())
            core["parser_name"] = name
            out.append({"name": name, "refresh_tabs": bool(p.get("refresh_tabs", True)), "core": core})
    return out, notes


# ====================================================================== project bundles
def export_project_bundle(dest_zip: str, *, project_obj: Dict[str, Any], project_file_name: str,
                          project_dir: str, db_path: str, include_db: bool = True,
                          include_state: bool = True, include_secrets: bool = False,
                          progress: Progress = None) -> List[str]:
    """Write a self-contained project bundle. *project_obj* is the project JSON as saved
    (ProjectData.to_json_obj). Returns notes for the user."""
    say = progress or (lambda _m: None)
    notes: List[str] = []
    db_name = os.path.basename(db_path) if db_path else ""
    db_token = f"{TOKEN}/data/{db_name}" if db_name else ""
    state_token = f"{TOKEN}/data"
    tmp_dir = dest_zip + ".parts"
    os.makedirs(tmp_dir, exist_ok=True)
    tmp_zip = dest_zip + ".tmp"
    try:
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            proj = json.loads(json.dumps(project_obj))           # deep copy
            parsers = _parsers_list(proj.get("email_parsers") or {})
            say("Packing parsers and lookups…")
            portable, pnotes = _portable_parsers(parsers, zf, include_secrets=include_secrets,
                                                 project_dir=project_dir, project_db=db_path,
                                                 db_token=db_token, state_token=state_token)
            notes += pnotes
            proj["email_parsers"] = {"global_interval_min": (proj.get("email_parsers") or {}).get(
                "global_interval_min", 15), "parsers": [{k: v for k, v in p.items() if k != "original_paths"}
                                                        for p in portable]}
            proj["db_path"] = f"data/{db_name}" if db_name else None

            if include_db and db_path and os.path.isfile(db_path):
                say(f"Copying database {db_name}…")
                snap = os.path.join(tmp_dir, db_name)
                sqlite_snapshot(db_path, snap)
                zf.write(snap, f"data/{db_name}")
                os.remove(snap)
            elif include_db:
                notes.append("Database not found; bundle has no data.")

            if include_state:
                for p in parsers:
                    nm = p["core"].get("parser_name") or p["name"]
                    fn = state_db_name(nm)
                    base = (p["core"].get("state_dir") or "").strip() or (os.path.dirname(db_path) if db_path else "")
                    cands = [os.path.join(base, fn), os.path.join(base, "state", fn),
                             os.path.join(project_dir, fn), os.path.join(project_dir, "state", fn)]
                    src = next((c for c in cands if c and os.path.isfile(c)), None)
                    if not src:
                        continue
                    say(f"Copying parser state for {p['name']}…")
                    snap = os.path.join(tmp_dir, fn)
                    sqlite_snapshot(src, snap)
                    zf.write(snap, f"data/{fn}")
                    os.remove(snap)

            alerts_dir = os.path.join(project_dir, "alerts")
            if os.path.isdir(alerts_dir):
                say("Copying alerts…")
                for fn in os.listdir(alerts_dir):
                    p = os.path.join(alerts_dir, fn)
                    if not os.path.isfile(p) or fn.endswith(("-wal", "-shm", "-journal")):
                        continue
                    if fn.endswith((".sqlite", ".db")):
                        snap = os.path.join(tmp_dir, fn)
                        sqlite_snapshot(p, snap)
                        zf.write(snap, f"alerts/{fn}")
                        os.remove(snap)
                    else:
                        zf.write(p, f"alerts/{fn}")

            zf.writestr(project_file_name, json.dumps(proj, indent=2))
            zf.writestr("manifest.json", json.dumps(_manifest(PROJECT_KIND, {
                "project_file": project_file_name, "database": f"data/{db_name}" if db_name else "",
                "includes_database": bool(include_db), "includes_parser_state": bool(include_state),
                "secrets_included": bool(include_secrets), "notes": notes}), indent=2))
        os.replace(tmp_zip, dest_zip)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if os.path.exists(tmp_zip):
            os.remove(tmp_zip)
    return notes


def import_project_bundle(zip_path: str, dest_dir: str, *, auto_run: bool = False) -> Tuple[str, List[str]]:
    """Unpack a project bundle into *dest_dir* (must be empty or new). Returns (project file path, notes)."""
    with zipfile.ZipFile(zip_path) as zf:
        man = json.loads(zf.read("manifest.json").decode("utf-8"))
        if man.get("kind") != PROJECT_KIND:
            raise ValueError("This file is not a HydraParse project bundle.")
        if os.path.isdir(dest_dir) and os.listdir(dest_dir):
            raise ValueError(f"The folder is not empty:\n{dest_dir}\nChoose an empty or new folder.")
        os.makedirs(dest_dir, exist_ok=True)
        _safe_extract(zf, dest_dir)
    pfile = os.path.join(dest_dir, man["project_file"])
    with open(pfile, "r", encoding="utf-8") as f:
        proj = json.load(f)
    proj = resolve_tokens(proj, dest_dir)
    for raw in (proj.get("email_parsers") or {}).get("parsers", []) or []:
        core = raw.get("core", raw)
        core["auto_run"] = bool(auto_run) and bool(core.get("auto_run", True))
        core["reset_state_before_run"] = False
    with open(pfile, "w", encoding="utf-8") as f:
        json.dump(proj, f, indent=2)
    for sub in ("data", "logs", "tmp", "exports", "state", "alerts", "lookups"):
        os.makedirs(os.path.join(dest_dir, sub), exist_ok=True)
    notes = list(man.get("notes") or [])
    if not man.get("secrets_included"):
        notes.append("Passwords were not included in the bundle: re-enter any IMAP/FTP/webhook passwords.")
    return pfile, notes


# ====================================================================== relink on open
def relink_parsers(payload: Dict[str, Any], project_dir: str, project_db: Optional[str]) -> Tuple[Dict[str, Any], List[str]]:
    """Make a project opened on another computer find its own files.

    - ``{PROJECT}`` tokens -> the project folder.
    - A lookup / CSV-config file that does not exist here but has a file of the same name
      in the project folder (or its ``lookups`` folder) -> that file.
    - A DB path that does not exist here but has the project DB's file name -> the project DB.
    Only missing paths are changed. Returns (payload, notes).
    """
    notes: List[str] = []
    if not payload:
        return payload, notes
    payload = resolve_tokens(payload, project_dir)
    for raw in payload.get("parsers", []) or []:
        core = raw.get("core", raw)
        name = raw.get("name") or core.get("parser_name") or "parser"
        for key in FILE_KEYS:
            v = (core.get(key) or "").strip()
            if not v or os.path.exists(v):
                continue
            fn = os.path.basename(v.rstrip("/\\"))
            for cand in (os.path.join(project_dir, fn), os.path.join(project_dir, "lookups", fn)):
                if os.path.exists(cand):
                    core[key] = _fwd(cand)
                    notes.append(f"{name}: {key} not found at '{v}', using '{_fwd(cand)}' from the project folder.")
                    break
            else:
                notes.append(f"{name}: {key} '{v}' not found on this computer (columns will be named col1..colN).")
        db = (core.get("db_path") or "").strip()
        if db and not os.path.exists(db) and project_db and \
                os.path.basename(db).lower() == os.path.basename(project_db).lower():
            core["db_path"] = _fwd(project_db)
            notes.append(f"{name}: database path updated to the project's database.")
            sd = (core.get("state_dir") or "").strip()
            if sd and not os.path.isdir(sd):
                core["state_dir"] = _fwd(os.path.dirname(project_db))
    return payload, notes

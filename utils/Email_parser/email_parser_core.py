# utils/Email_parser/email_parser_core.py
from __future__ import annotations
from datetime import timedelta as _td

import os
import re
import csv
import json
import sqlite3
import hashlib
import time
import fnmatch
from datetime import datetime
from dataclasses import dataclass, asdict, field
from typing import List, Callable, Optional, Dict, Any, Sequence, Tuple

import requests
import tempfile
import shutil


from utils.Email_parser.email_parser_ftp import FTPSession
from utils.Email_parser.email_parser_payload import (
    PAYLOAD_RE,
    find_encoded_payload_candidates as _find_encoded_payload_candidates,
    maybe_decode_compressed_payload as _maybe_decode_compressed_payload,
)
from utils.Email_parser.email_parser_outlook import (
    _get_namespace,
    get_sender_email as _get_sender_email,
    resolve_mailbox,
    resolve_folder_path,
    list_outlook_folder_paths,
    _resolve_child,
    outlook_com_session,
)
from utils.Email_parser.email_parser_timeshifter import (
    # generic shifting/parsing
    parse_shift_to_minutes,
    # filename tokens
    compose_filename_tokens,
    make_filename_extra_tokens,
    # lookup decisions
    lookup_uses_transmit_time,
    lookup_uses_transmit_last10,
    lookup_uses_received_last10,
    # transmit time extraction
    extract_transmit_time_from_body,
    # cfg normalization
    normalize_time_shifts_inplace,
    # canonical payload timestamp decision + helpers
    compute_effective_payload_ts12,
    find_ts_idx_in_D_tokens,
    normalize_ts_len12,
    yymmddhhmm_from_received,
    received_prev10_ts12_from_received_time,
)


DEFAULT_MAILBOX = "metocean configuration"

# Reserved columns always present in DB tables
RESERVED_COLS = ("id", "subject", "sender", "received_time")

# --------------------- Config ---------------------
@dataclass
class EmailParserConfig:
    """Single parser definition (mailbox + multiple folder paths)."""
    mailbox: str = DEFAULT_MAILBOX

    # --- ORIGINAL FIELDS (kept for back-compat) ---
    db_path: str = ""                    # used when output_format == "db"
    folder_paths: List[List[str]] = None
    auto_run: bool = False
    auto_run_interval_min: int = 15      # this parser's own auto-run interval (minutes)

    # --- FILE OUTPUTS ---
    output_format: str = "db"            # "db" | "csv" | "txt"
    output_dir: str = ""                 # for csv/txt outputs
    file_granularity: str = "day"        # "email" | "day" | "week" | "month"
    lookup_path: str = ""                # sender-based lookups: file or folder

    # filename controls (BRACKETED TOKENS: e.g., "(payload_datetime)_(Log_no)")
    filename_pattern: str = "(payload_date_time)"  # dialog usually sets "(payload_datetime)"
    filename_code: str = ""                       # unused now (kept for back-compat)
    # per-folder file name / one-file-per, keyed by folder_key ('Inbox > Ecowende > L1'):
    #   {"filename_pattern": "(prefix)(transmit_ts12)", "file_granularity": "email"}
    # folders not listed use filename_pattern / file_granularity above
    folder_outputs: Dict[str, Dict[str, str]] = field(default_factory=dict)

    # fill used when a value is missing/blank ('' = write blank; e.g., '-9999', 'N/A')
    missing_value: str = ""

    # --- per-parser state (project folder) ---
    state_dir: str = ""     # project folder path (where state DB is stored)
    parser_name: str = ""   # used to name the state DB (unique per parser)
    refresh_tabs: bool = True  # UI flag; core does not act on it

    # --- lookback window from the last checkpoint (in hours) ---
    lookback_hours: int = 2

    # --- Webhook (poll a public URL for newly arrived RockBLOCK posts) ---
    webhook_enabled: bool = False
    webhook_url: str = ""  # e.g., https://your-host.example/feed
    webhook_auth_header: str = ""  # e.g., 'Authorization: Bearer XYZ'
    webhook_since_param: str = "since"  # query param name used for checkpoint
    webhook_limit_param: str = "limit"  # optional page size param name
    webhook_limit: int = 200

    # --- Manual range / checkpoint control ---
    manual_from: str = ""  # "YYYY-MM-DD HH:MM:SS" (local)
    manual_to: str = ""  # "YYYY-MM-DD HH:MM:SS" (local); empty = up to now
    respect_checkpoint: bool = True  # False = ignore checkpoint (use manual_from)
    update_checkpoint: bool = True  # False = don’t advance checkpoints after this run
    reset_state_before_run: bool = False  # True = drop this parser's state before run

    # TXT timestamp override + quiet logging (per parser) ---
    txt_timestamp_mode: str = "payload"  # "payload" | "received_prev10"
    quiet: bool = False  # True = minimal logging

    # time shifts (persisted) ---
    # Payload line timestamps (#D lines and S→D) will be shifted if enabled
    shift_payload_time: bool = False
    payload_time_shift: str = "+00:00"  # UI text, e.g. "+01:00" or "-30"
    payload_time_shift_minutes: int = 0  # parsed minutes

    # Filename time tokens (e.g., (payload_datetime), (rx_last10), etc.)
    shift_filename_time: bool = False
    filename_time_shift: str = "+00:00"  # UI text
    filename_time_shift_minutes: int = 0  # parsed minutes

    # DST-aware timezone conversion (assume inputs are UTC)
    use_timezone_shift: bool = False  # enable UTC→TZ conversion
    timezone_name: str = ""  # e.g. "Europe/London" / "America/New_York"

    # --- EMAIL SOURCE ---
    # "outlook" = win32com/MAPI (default, Windows-only)
    # "imap"    = IMAP4 (cross-platform, works with shared mailboxes)
    source_type: str = "outlook"
    imap_host: str = ""       # e.g. "outlook.office365.com"
    imap_port: int = 993
    imap_use_ssl: bool = True
    imap_username: str = ""   # usually the shared mailbox address
    imap_password: str = ""   # account password or app-password

    # OUTPUT DESTINATIONS ---
    # Local vs FTP destinations: either or both may be enabled.
    use_local_output: bool = True
    use_ftp_output: bool = False

    # FTP/FTPS settings (used only if use_ftp_output is True)
    ftp_host: str = ""                 # hostname or IP
    ftp_port: int = 21                 # 21 for FTP/FTPS
    ftp_username: str = ""
    ftp_password: str = ""
    ftp_remote_dir: str = ""           # remote directory to CWD to (created if needed)
    ftp_use_tls: bool = False          # True → ftplib.FTP_TLS (explicit FTPS)
    ftp_passive: bool = True           # passive mode recommended (firewall friendly)
    ftp_timeout: int = 20              # seconds
    ftp_check_on_start: bool = True    # test connect/cwd before run
    ftp_delete_local_after_upload: bool = False  # if True, delete local files after upload
    ftp_make_vrf_files: bool = False   # NEW: if True (and txt + FTP), create .vrf alongside each .txt
    local_retention_days: int = 0      # auto-delete local .txt/.csv/.vrf exports older than N days (0 = keep all)

    # --- BDC Backup source ---
    bdc_backup_enabled: bool = False
    bdc_backup_folder: str = ""

    # --- CSV source ---
    csv_source_enabled: bool = False
    csv_source_folder: str = ""
    csv_source_config: str = ""        # optional per-pattern config JSON
    csv_xyz: str = ""
    csv_tag: str = ""
    csv_k1: str = "K1"
    csv_m2: str = "MW"
    csv_battery_label: str = "Battery"
    csv_battery_value: str = "12.0"
    csv_timestamp_col: str = "timestamp"
    csv_timestamp_format: str = "auto"
    csv_skip_cols: str = ""
    csv_skip_nan: bool = True
    csv_seq_start: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "EmailParserConfig":
        # Back-compat: per_email_file -> file_granularity
        per_email = d.get("per_email_file", None)
        gran = d.get("file_granularity", None)
        if gran is None and isinstance(per_email, bool):
            gran = "email" if per_email else "day"

        # ---- Normalize time-shift fields (parse "+HH:MM" → minutes) ----
        payload_time_shift = d.get("payload_time_shift", "+00:00")
        payload_minutes = int(d.get("payload_time_shift_minutes", 0) or 0)
        if not payload_minutes and payload_time_shift:
            try:
                payload_minutes = parse_shift_to_minutes(payload_time_shift)
            except Exception:
                payload_minutes = 0

        filename_time_shift = d.get("filename_time_shift", "+00:00")
        filename_minutes = int(d.get("filename_time_shift_minutes", 0) or 0)
        if not filename_minutes and filename_time_shift:
            try:
                filename_minutes = parse_shift_to_minutes(filename_time_shift)
            except Exception:
                filename_minutes = 0
        # ----------------------------------------------------------------

        return EmailParserConfig(
            mailbox=d.get("mailbox", DEFAULT_MAILBOX),
            db_path=d.get("db_path", ""),
            folder_paths=list(d.get("folder_paths", [])),
            auto_run=bool(d.get("auto_run", False)),
            auto_run_interval_min=max(1, int(d.get("auto_run_interval_min", 15) or 15)),

            # --- FILE OUTPUTS ---
            output_format=d.get("output_format", d.get("format", "db")),
            output_dir=d.get("output_dir", ""),
            file_granularity=(gran or "day"),
            lookup_path=d.get("lookup_path", d.get("lookup_file", "")),

            filename_pattern=d.get("filename_pattern", "payload_date_time"),
            filename_code=d.get("filename_code", ""),
            folder_outputs={str(k): dict(v) for k, v in (d.get("folder_outputs") or {}).items()
                            if isinstance(v, dict)},
            missing_value=d.get("missing_value", ""),

            # --- per-parser state (project folder) ---
            state_dir=d.get("state_dir", ""),
            parser_name=d.get("parser_name", d.get("name", "")),
            refresh_tabs=bool(d.get("refresh_tabs", True)),

            # --- lookback window ---
            lookback_hours=int(d.get("lookback_hours", 2)),

            # --- Webhook ---
            webhook_enabled=bool(d.get("webhook_enabled", False)),
            webhook_url=d.get("webhook_url", ""),
            webhook_auth_header=d.get("webhook_auth_header", ""),
            webhook_since_param=d.get("webhook_since_param", "since"),
            webhook_limit_param=d.get("webhook_limit_param", "limit"),
            webhook_limit=int(d.get("webhook_limit", 200)),

            # --- Manual range / checkpoint control ---
            manual_from=d.get("manual_from", ""),
            manual_to=d.get("manual_to", ""),
            respect_checkpoint=bool(d.get("respect_checkpoint", True)),
            update_checkpoint=bool(d.get("update_checkpoint", True)),
            reset_state_before_run=bool(d.get("reset_state_before_run", False)),

            # TXT timestamp override + quiet logging
            txt_timestamp_mode=d.get("txt_timestamp_mode", "payload"),
            quiet=bool(d.get("quiet", True)),

            # --- time shifts (persisted) ---
            shift_payload_time=bool(d.get("shift_payload_time", False)),
            payload_time_shift=payload_time_shift,
            payload_time_shift_minutes=payload_minutes,

            shift_filename_time=bool(d.get("shift_filename_time", False)),
            filename_time_shift=filename_time_shift,
            filename_time_shift_minutes=filename_minutes,

            use_timezone_shift=bool(d.get("use_timezone_shift", False)),
            timezone_name=d.get("timezone_name", ""),

            # --- OUTPUT DESTINATIONS ---
            # --- EMAIL SOURCE ---
            source_type=d.get("source_type", "outlook"),
            imap_host=d.get("imap_host", ""),
            imap_port=int(d.get("imap_port", 993)),
            imap_use_ssl=bool(d.get("imap_use_ssl", True)),
            imap_username=d.get("imap_username", ""),
            imap_password=d.get("imap_password", ""),

            # --- OUTPUT DESTINATIONS ---
            use_local_output=bool(d.get("use_local_output", True)),
            use_ftp_output=bool(d.get("use_ftp_output", False)),

            # --- FTP/FTPS settings ---
            ftp_host=d.get("ftp_host", ""),
            ftp_port=int(d.get("ftp_port", 21)),
            ftp_username=d.get("ftp_username", ""),
            ftp_password=d.get("ftp_password", ""),
            ftp_remote_dir=d.get("ftp_remote_dir", ""),
            ftp_use_tls=bool(d.get("ftp_use_tls", False)),
            ftp_passive=bool(d.get("ftp_passive", True)),
            ftp_timeout=int(d.get("ftp_timeout", 20)),
            ftp_check_on_start=bool(d.get("ftp_check_on_start", True)),
            ftp_delete_local_after_upload=bool(d.get("ftp_delete_local_after_upload", False)),
            ftp_make_vrf_files=bool(d.get("ftp_make_vrf_files", False)),
            local_retention_days=max(0, int(d.get("local_retention_days", 0) or 0)),

            # --- BDC Backup source ---
            bdc_backup_enabled=bool(d.get("bdc_backup_enabled", False)),
            bdc_backup_folder=d.get("bdc_backup_folder", ""),

            # --- CSV source ---
            csv_source_enabled=bool(d.get("csv_source_enabled", False)),
            csv_source_folder=d.get("csv_source_folder", ""),
            csv_source_config=d.get("csv_source_config", ""),
            csv_xyz=d.get("csv_xyz", ""),
            csv_tag=d.get("csv_tag", ""),
            csv_k1=d.get("csv_k1", "K1"),
            csv_m2=d.get("csv_m2", "MW"),
            csv_battery_label=d.get("csv_battery_label", "Battery"),
            csv_battery_value=d.get("csv_battery_value", "12.0"),
            csv_timestamp_col=d.get("csv_timestamp_col", "timestamp"),
            csv_timestamp_format=d.get("csv_timestamp_format", "auto"),
            csv_skip_cols=d.get("csv_skip_cols", ""),
            csv_skip_nan=bool(d.get("csv_skip_nan", True)),
            csv_seq_start=int(d.get("csv_seq_start", 1)),
        )


def _parse_local_dt(s: str) -> Optional[datetime]:
    s = (s or "").strip()
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None

def reset_state(state_dir: str, parser_name: str, folder_tags: Optional[List[str]] = None):
    """
    Clears the per-parser *state* DB. This DB has tables:
      - checkpoints
      - exports
      - processed_messages
    NOTE: _dedupe_index lives in the OUTPUT .db (DB mode), not in this state DB.
    """
    conn = _open_state_db(state_dir, parser_name)
    try:
        cur = conn.cursor()
        if folder_tags:
            for tag in folder_tags:
                cur.execute("DELETE FROM checkpoints WHERE folder_tag=?", (tag,))
                cur.execute("DELETE FROM exports WHERE folder_tag=?", (tag,))
                cur.execute("DELETE FROM processed_messages WHERE folder_tag=?", (tag,))
                cur.execute("DELETE FROM output_targets WHERE folder_tag=?", (tag,))
        else:
            cur.execute("DELETE FROM checkpoints")
            cur.execute("DELETE FROM exports")
            cur.execute("DELETE FROM processed_messages")
            cur.execute("DELETE FROM output_targets")
        conn.commit()
    finally:
        conn.close()


def _http_get_json(url: str, headers: Dict[str, str], params: Dict[str, str]) -> Any:
    resp = requests.get(url, headers=headers or {}, params=params or {}, timeout=15)
    resp.raise_for_status()
    return resp.json()

def _parse_iso_to_local_str(s: str) -> str:
    """
    Accepts 'YYYY-MM-DDTHH:MM:SSZ' or with offset; returns local
    '%Y-%m-%d %H:%M:%S' (naive). Falls back to local now if parsing fails.
    """
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        local = dt.astimezone()  # system local tz
        return local.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _webhook_iter_messages(cfg: EmailParserConfig, folder_tag: str, dt_cutoff: Optional[datetime], logger: Optional[Callable[[str], None]]) -> List["_MailRecord"]:
    """
    Poll a JSON feed endpoint and return newest→oldest messages.

    Expected JSON (array of objects), newest first (preferred) or any order:
    [
      {
        "received_utc": "2025-09-29T14:25:12Z",
        "imei": "300234010753370",
        "serial": "12345",
        "momsn": 345,
        "transmit_time_utc": "2025-09-29T14:24:50Z",
        "data_hex": "48656c6c6f2c...",
        "data_text": "#D,100,##,L73,DataLogger,...,**"
      },
      ...
    ]
    """

    def log(msg: str):
        if logger:
            logger(msg)

    url = (cfg.webhook_url or "").strip()
    if not url:
        raise RuntimeError("Webhook URL is empty. Set 'webhook_url' in the parser settings.")

    # Build headers from 'webhook_auth_header' line, e.g. "Authorization: Bearer XYZ"
    hdr_line = (cfg.webhook_auth_header or "").strip()
    headers: Dict[str, str] = {}
    if hdr_line:
        if ":" in hdr_line:
            k, v = hdr_line.split(":", 1)
            headers[k.strip()] = v.strip()
        else:
            # If user pasted only a token, assume Bearer
            headers["Authorization"] = f"Bearer {hdr_line}"

    params: Dict[str, str] = {}
    if dt_cutoff is not None:
        since_iso = (dt_cutoff).strftime("%Y-%m-%dT%H:%M:%SZ")
        params[cfg.webhook_since_param or "since"] = since_iso

    if cfg.webhook_limit and cfg.webhook_limit_param:
        params[cfg.webhook_limit_param] = str(int(cfg.webhook_limit))

    data = _http_get_json(url, headers, params)

    # Accept array or wrapped object
    if isinstance(data, dict) and "items" in data and isinstance(data["items"], list):
        items = data["items"]
    elif isinstance(data, list):
        items = data
    else:
        log("Webhook response shape not recognized; expecting list or {'items': [...]} — got fallback empty.")
        items = []

    @dataclass
    class _MailRecord:
        subject: str
        sender: str
        received_time: str  # "%Y-%m-%d %H:%M:%S"
        body: str
        entry_id: str

    recs: List[_MailRecord] = []

    def pick(d: Dict[str, Any], *keys, default="") -> str:
        for k in keys:
            v = d.get(k)
            if v is not None:
                return str(v)
        return default

    for it in items:
        if not isinstance(it, dict):
            continue

        received_iso = pick(it, "received_utc", "received_at", "created_at")
        received_time = _parse_iso_to_local_str(received_iso) if received_iso else datetime.utcnow().strftime(
            "%Y-%m-%d %H:%M:%S")

        # Prefer IMEI and synthesize a lookup key email-like
        imei = pick(it, "imei")
        if imei:
            sender = f"{imei}@rockblock.rock7.com"
        else:
            sender = pick(it, "sender", "serial", default="RockBLOCK")

        momsn_str = pick(it, "momsn")
        subject = f"RB momsn {momsn_str}".strip() if momsn_str else "RB message"

        body = pick(it, "data_text")
        if not body:
            hx = pick(it, "data_hex").replace(" ", "")
            try:
                body = bytes.fromhex(hx).decode("utf-8", errors="replace")
            except Exception:
                body = hx  # preserve hex if undecodable

        entry_id = pick(it, "entry_id")
        if not entry_id:
            if momsn_str:
                entry_id = f"MOMSN:{momsn_str}"
            elif imei:
                entry_id = f"RB:{imei}:{received_time}"
            else:
                entry_id = f"RB:{sender}:{received_time}"

        recs.append(_MailRecord(
            subject=subject,
            sender=sender,
            received_time=received_time,
            body=body,
            entry_id=entry_id,
        ))

    recs.sort(key=lambda r: r.received_time, reverse=True)

    if dt_cutoff is not None:
        out: List[_MailRecord] = []
        for r in recs:
            try:
                if datetime.strptime(r.received_time, "%Y-%m-%d %H:%M:%S") < dt_cutoff:
                    break
            except Exception:
                pass
            out.append(r)
        return out

    return recs


def _slug(s: str) -> str:
    s = (s or "").strip().lower()
    s = re.sub(r"[^a-z0-9_.-]+", "_", s)
    return re.sub(r"_+", "_", s).strip("._") or "parser"


def _open_state_db(state_dir: str, parser_name: str) -> sqlite3.Connection:
    """
    Per-parser state lives in a persistent directory. Priority:
      1) explicit `state_dir` argument (used as-is),
      2) BUOY_STATE_DIR environment variable,
      3) BUOY_PROJECT_DIR/state,
      4) fallback: <cwd>/state
    """
    # 1) explicit
    base_dir = (state_dir or "").strip()

    # 2) env override
    if not base_dir:
        base_dir = (os.environ.get("BUOY_STATE_DIR", "") or "").strip()

    # 3) project/state
    if not base_dir:
        proj = (os.environ.get("BUOY_PROJECT_DIR", "") or "").strip()
        if proj:
            base_dir = os.path.join(proj, "state")

    # 4) final fallback to cwd/state
    if not base_dir:
        base_dir = os.path.join(os.getcwd(), "state")

    os.makedirs(base_dir, exist_ok=True)

    path = os.path.join(base_dir, f".email_parser_state_{_slug(parser_name)}.db")
    conn = sqlite3.connect(path)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS exports (
            folder_tag TEXT NOT NULL,
            key        TEXT NOT NULL,
            PRIMARY KEY(folder_tag, key)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS checkpoints (
            folder_tag    TEXT PRIMARY KEY,
            last_received TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS processed_messages (
            folder_tag TEXT NOT NULL,
            entry_id   TEXT NOT NULL,
            PRIMARY KEY(folder_tag, entry_id)
        )
    """)
    # Which output (database file or output folder) the checkpoint above was written for.
    # When the parser is pointed at a new output, that folder is back-filled instead of
    # only picking up emails newer than the old checkpoint.
    c.execute("""
        CREATE TABLE IF NOT EXISTS output_targets (
            folder_tag TEXT PRIMARY KEY,
            target     TEXT
        )
    """)
    # One row per output file written for one email (TXT exports), for the export monitor.
    c.execute("""
        CREATE TABLE IF NOT EXISTS export_log (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            written       TEXT,
            folder_tag    TEXT,
            folder        TEXT,
            file_name     TEXT,
            file_type     TEXT,
            data_time     TEXT,
            received_time TEXT,
            lines         INTEGER,
            empty         INTEGER,
            ftp           TEXT
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS ix_export_log_written ON export_log(written)")
    # When each export key / processed email was recorded, so old ones can be pruned
    # (they are loaded into memory on every run; without pruning that grows for ever).
    now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for tbl in ("exports", "processed_messages"):
        cols = [r[1] for r in c.execute(f"PRAGMA table_info({tbl})")]
        if "seen" not in cols:
            c.execute(f"ALTER TABLE {tbl} ADD COLUMN seen TEXT")
            c.execute(f"UPDATE {tbl} SET seen=? WHERE seen IS NULL", (now_s,))
    conn.commit()
    _prune_state_db(conn, path)
    return conn


# Bookkeeping kept in the parser state DB. Emails older than the checkpoint (minus the lookback)
# are never read again, so keys older than this are only needed for a manual re-read that far back.
STATE_KEEP_DAYS = 120
EXPORT_LOG_KEEP_DAYS = 400
_LAST_STATE_PRUNE: Dict[str, float] = {}


def _prune_state_db(conn: sqlite3.Connection, path: str = "", force: bool = False) -> Dict[str, int]:
    """Delete export keys / processed-email ids older than STATE_KEEP_DAYS and export-log rows older
    than EXPORT_LOG_KEEP_DAYS. At most once a day per state DB. Returns {table: rows deleted}."""
    key = os.path.normcase(os.path.abspath(path)) if path else str(id(conn))
    if not force and time.time() - _LAST_STATE_PRUNE.get(key, 0.0) < 86400:
        return {}
    _LAST_STATE_PRUNE[key] = time.time()
    out: Dict[str, int] = {}
    try:
        cut = (datetime.now() - _td(days=STATE_KEEP_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        cut_log = (datetime.now() - _td(days=EXPORT_LOG_KEEP_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        for tbl, col, c in (("exports", "seen", cut), ("processed_messages", "seen", cut),
                            ("export_log", "written", cut_log)):
            out[tbl] = conn.execute(f"DELETE FROM {tbl} WHERE {col} IS NOT NULL AND {col} < ?", (c,)).rowcount
        conn.commit()
    except Exception:
        pass
    return out


# --------------------- Export log (TXT export monitor) ---------------------

_TS12_FIELD_RE = re.compile(r"(?:^|,)(\d{12})(?=,|$)")


def split_output_name(file_name: str) -> Tuple[str, str]:
    """(export type, data time ISO or '') of an output file name: the type is the name
    without the extension and the trailing yymmddHHMMSS (or yymmddHHMM) time, e.g.
    'MW261216051000.txt' -> ('MW', '2026-12-16 05:10:00'), 'L1261216050914.txt' -> ('L1', …)."""
    stem = os.path.splitext(os.path.basename(file_name or ""))[0]
    for n, fmt in ((12, "%y%m%d%H%M%S"), (10, "%y%m%d%H%M")):
        m = re.match(r"^(.*?)(\d{%d})$" % n, stem)
        if not m or (m.group(1) and m.group(1)[-1].isdigit() and n == 10):
            continue
        try:
            iso = datetime.strptime(m.group(2), fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        return (m.group(1).strip(" _-") or "(no prefix)"), iso
    return (stem.strip(" _-") or "(no prefix)"), ""


def export_file_type(file_name: str) -> str:
    return split_output_name(file_name)[0]


def ts12_to_iso(ts12: str) -> str:
    try:
        return datetime.strptime(str(ts12)[:12], "%y%m%d%H%M%S").strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def data_ts12_from_line(line: str) -> str:
    """The first 12-digit yymmddHHMMSS field of an output line ('' if none)."""
    m = _TS12_FIELD_RE.search(line or "")
    return m.group(1) if m else ""


def _record_export(state_conn, folder_tag: str, folder: str, out_path: str, *, lines: int,
                   empty: bool, data_ts12: str, received_time: str) -> Optional[int]:
    """Add one export_log row; never lets a logging problem stop the export."""
    try:
        name = os.path.basename(out_path)
        data_time = ts12_to_iso(data_ts12) or split_output_name(name)[1]
        cur = state_conn.execute(
            "INSERT INTO export_log(written, folder_tag, folder, file_name, file_type, data_time, "
            "received_time, lines, empty, ftp) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), folder_tag, folder, name,
             export_file_type(name), data_time or received_time or "", received_time or "",
             int(lines), 1 if empty else 0, ""))
        return int(cur.lastrowid)
    except Exception:
        return None


def resolve_state_dir(cfg, dest_dir: Optional[str] = None) -> str:
    """Folder holding the parser's state DB (same rules as a run uses). For a file output
    with no local folder (FTP only) a run writes to a temp folder: pass None."""
    fmt = (getattr(cfg, "output_format", "") or "").lower()
    if dest_dir is None and fmt in ("csv", "txt"):
        if getattr(cfg, "use_local_output", True) and getattr(cfg, "output_dir", ""):
            dest_dir = cfg.output_dir
        else:
            dest_dir = os.path.join(tempfile.gettempdir(), "email_parser_tmp_x")

    def _abs(p: Optional[str]) -> str:
        return os.path.abspath(p) if p else ""

    def _is_within(child: str, parent: str) -> bool:
        try:
            c = _abs(child)
            p = _abs(parent)
            if not c or not p:
                return False
            return os.path.commonpath([c, p]) == p
        except Exception:
            return False

    env_state = (os.environ.get("BUOY_STATE_DIR", "") or "").strip()
    env_proj = (os.environ.get("BUOY_PROJECT_DIR", "") or "").strip()
    proj_state = os.path.join(env_proj, "state") if env_proj else ""
    candidates = [(getattr(cfg, "state_dir", "") or "").strip(), env_state, proj_state]
    base_for_state = next((c for c in candidates if c), "")

    # If still empty, prefer parent of output folder, else cwd/state
    if not base_for_state:
        if fmt in ("csv", "txt"):
            base_for_state = os.path.dirname(_abs(dest_dir)) if dest_dir else ""
        if not base_for_state:
            base_for_state = os.path.join(os.getcwd(), "state")

    # HARD RULE: the state directory cannot be the output folder or any of its children
    if fmt in ("csv", "txt") and dest_dir:
        if _is_within(base_for_state, dest_dir):
            base_for_state = os.path.dirname(_abs(dest_dir))
            if _is_within(base_for_state, dest_dir) or not base_for_state:
                base_for_state = os.path.join(os.getcwd(), "state")
    return base_for_state


def state_db_path(cfg) -> str:
    """Path of the parser's state DB (may not exist yet). Mirrors _open_state_db."""
    base_dir = (resolve_state_dir(cfg) or "").strip()
    if not base_dir:
        base_dir = (os.environ.get("BUOY_STATE_DIR", "") or "").strip()
    if not base_dir:
        proj = (os.environ.get("BUOY_PROJECT_DIR", "") or "").strip()
        base_dir = os.path.join(proj, "state") if proj else os.path.join(os.getcwd(), "state")
    return os.path.join(base_dir, f".email_parser_state_{_slug(getattr(cfg, 'parser_name', '') or 'default')}.db")


def _output_target(cfg) -> str:
    fmt = (getattr(cfg, "output_format", "") or "").lower()
    p = cfg.db_path if fmt == "db" else (getattr(cfg, "output_dir", "") or "")
    return os.path.normcase(os.path.abspath(p)) if p else ""


def _get_output_target(conn: sqlite3.Connection, folder_tag: str) -> Optional[str]:
    row = conn.execute("SELECT target FROM output_targets WHERE folder_tag=?", (folder_tag,)).fetchone()
    return row[0] if row else None


def _set_output_target(conn: sqlite3.Connection, folder_tag: str, target: str) -> None:
    conn.execute("""
        INSERT INTO output_targets(folder_tag, target) VALUES(?, ?)
        ON CONFLICT(folder_tag) DO UPDATE SET target=excluded.target
    """, (folder_tag, target))


def _table_exists(conn: Optional[sqlite3.Connection], table: str) -> bool:
    if conn is None:
        return False
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _get_checkpoint(conn: sqlite3.Connection, folder_tag: str) -> str:
    cur = conn.cursor()
    cur.execute("SELECT last_received FROM checkpoints WHERE folder_tag=? LIMIT 1", (folder_tag,))
    row = cur.fetchone()
    return row[0] if row and row[0] else ""


def _set_checkpoint(conn: sqlite3.Connection, folder_tag: str, received_time_str: str):
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO checkpoints(folder_tag, last_received)
        VALUES(?, ?)
        ON CONFLICT(folder_tag) DO UPDATE SET last_received=excluded.last_received
    """, (folder_tag, received_time_str))
    conn.commit()


def _load_export_keys(conn: sqlite3.Connection, folder_tag: str) -> set[str]:
    cur = conn.cursor()
    cur.execute("SELECT key FROM exports WHERE folder_tag=?", (folder_tag,))
    return {r[0] for r in cur.fetchall()}


def _index_mark(conn: sqlite3.Connection, folder_tag: str, key: str) -> None:
    cur = conn.cursor()
    cur.execute("INSERT OR IGNORE INTO exports(folder_tag, key, seen) VALUES(?,?,?)",
                (folder_tag, key, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))


def _load_processed_ids(conn: sqlite3.Connection, folder_tag: str) -> set[str]:
    cur = conn.cursor()
    cur.execute("SELECT entry_id FROM processed_messages WHERE folder_tag=?", (folder_tag,))
    return {r[0] for r in cur.fetchall()}


def _mark_processed_id(conn: sqlite3.Connection, folder_tag: str, entry_id: str) -> None:
    if not entry_id:
        return
    cur = conn.cursor()
    cur.execute(
        "INSERT OR IGNORE INTO processed_messages(folder_tag, entry_id, seen) VALUES(?,?,?)",
        (folder_tag, entry_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )



# --------------------- Lookup helpers --------------------
def _load_lookup_bundle(lookup_path: str, sender_email: str, logger: Optional[Callable[[str], None]]) -> Dict[str, Any]:
    """
    Returns a bundle per sender with format-specific config:

    {
      "S": { "columns": [...], "prefix": "F5", "emit_d": {...} },
      "D": { "label_map": {"Battery":"Volt", ...}, "prefix":"F5", "columns":[...](optional) }
    }
    """

    def log(msg: str):
        if logger:
            logger(msg)

    defaults = {
        "S": {"columns": [], "prefix": "F5"},   # empty means "name positionally and pad with col*"
        "D": {"columns": [], "label_map": {}, "prefix": "F5"},
    }
    if not lookup_path:
        return defaults

    try:
        # Folder-of-files mode: <sender>.json
        if os.path.isdir(lookup_path):
            candidate = os.path.join(lookup_path, f"{sender_email}.json")
            if os.path.isfile(candidate):
                with open(candidate, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return _normalize_lookup_payload(data, defaults)
            # optional info; keep quiet by default
            return defaults

        # Single consolidated file
        with open(lookup_path, "r", encoding="utf-8") as f:
            blob = json.load(f)

        # If the file has a "senders" mapping, try exact & case-insensitive key match
        if isinstance(blob, dict) and "senders" in blob:
            senders = blob.get("senders") or {}
            entry = senders.get(sender_email)
            if entry is None:
                entry = {(k or "").lower(): v for k, v in senders.items()}.get((sender_email or "").lower())
            if entry is None:
                return defaults
            return _normalize_lookup_payload(entry, defaults)

        # Plain {"columns":[...]} treated as global default override for S and preferred order for D
        if isinstance(blob, dict) and isinstance(blob.get("columns"), list):
            cols = [str(x) for x in blob["columns"]]
            return {
                "S": {"columns": cols, "prefix": "F5"},
                "D": {"columns": cols, "label_map": {}, "prefix": "F5"}
            }

        return defaults
    except Exception:
        return defaults


def _normalize_lookup_payload(entry: Dict[str, Any], defaults: Dict[str, Any]) -> Dict[str, Any]:
    out = {"S": dict(defaults["S"]), "D": dict(defaults["D"])}
    if not isinstance(entry, dict):
        return out

    # If entry just has columns/prefix/label_map, apply to both
    if ("columns" in entry) or ("prefix" in entry) or ("label_map" in entry):
        if isinstance(entry.get("columns"), list):
            out["S"]["columns"] = [str(x) for x in entry["columns"]]
            out["D"]["columns"] = [str(x) for x in entry["columns"]]
        if isinstance(entry.get("label_map"), dict):
            out["D"]["label_map"] = {str(k): str(v) for k, v in entry["label_map"].items()}
        if "prefix" in entry:
            out["S"]["prefix"] = str(entry["prefix"])
            out["D"]["prefix"] = str(entry["prefix"])

    # Formats sub-object
    fmts = entry.get("formats")
    if isinstance(fmts, dict):
        s = fmts.get("S")
        if isinstance(s, dict):
            if isinstance(s.get("columns"), list):
                out["S"]["columns"] = [str(x) for x in s["columns"]]
            if "prefix" in s:
                out["S"]["prefix"] = str(s["prefix"])
            if isinstance(s.get("emit_d"), dict):
                out["S"]["emit_d"] = s["emit_d"]
        d = fmts.get("D")
        if isinstance(d, dict):
            if isinstance(d.get("columns"), list):
                out["D"]["columns"] = [str(x) for x in d["columns"]]
            if isinstance(d.get("label_map"), dict):
                out["D"]["label_map"] = {str(k): str(v) for k, v in d["label_map"].items()}
            if "prefix" in d:
                out["D"]["prefix"] = str(d["prefix"])
        # Header mapping dialog (Dec 2026): which headers go out (CSV/DB) and in what order
        for key in ("S", "D"):
            f = fmts.get(key)
            if isinstance(f, dict) and isinstance(f.get("output_columns"), list) and f["output_columns"]:
                out[key]["output_columns"] = [str(x) for x in f["output_columns"]]
        # Timestamp rule for senders that send #D lines (S senders keep it in S.emit_d)
        if isinstance(d, dict) and str(d.get("timestamp_field", "") or "").strip():
            out["timestamp_field"] = str(d["timestamp_field"]).strip()
    return out


def _output_headers(headers: List[str], tag: str, lookup: Dict[str, Any]) -> List[str]:
    """Headers written to CSV/DB for one payload. Without an 'output_columns'
    list in the lookup this is every incoming header, as before."""
    sel = (lookup.get(tag) or {}).get("output_columns") or []
    if not sel:
        return list(headers)
    return _uniquify([str(x) for x in sel])


# --------------------- DB helpers (dynamic schema) ---------------------
def _pragma_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    cur = conn.cursor()
    cur.execute(f'PRAGMA table_info("{table}")')
    return [r[1] for r in cur.fetchall()]


def _sanitize_col_name(name: str) -> str:
    name = (name or "").strip() or "col"
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    if name.lower() in RESERVED_COLS:
        name = f"{name}_1"
    return name


def _uniquify(names: List[str]) -> List[str]:
    """Sanitised, unique column names. Case-insensitive, like SQLite: 'COL5' and 'col5' clash."""
    seen: Dict[str, int] = {}
    out: List[str] = []
    for n in names:
        base = _sanitize_col_name(n)
        key = base.lower()
        if key in seen:
            seen[key] += 1
            out.append(f"{base}_{seen[key]}")
        else:
            seen[key] = 1
            out.append(base)
    return out


def _ensure_table_with_columns(cursor: sqlite3.Cursor, table_name: str, cols_needed: List[str]):
    """Create table if missing; else add any missing data columns."""
    cols_needed = _uniquify([c for c in cols_needed if c and c.lower() not in RESERVED_COLS])

    existing_cols: List[str] = []
    try:
        cursor.execute(f'PRAGMA table_info("{table_name}")')
        rows = cursor.fetchall()
        existing_cols = [r[1] for r in rows]
    except Exception:
        existing_cols = []

    if not existing_cols:
        data_sql = ",\n".join([f'"{c}" TEXT' for c in cols_needed]) if cols_needed else ""
        extra = ("," if data_sql else "")
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS "{table_name}" (
                id INTEGER PRIMARY KEY,
                subject TEXT,
                sender TEXT,
                received_time TEXT{extra}
                {data_sql}
            )
        """)
        return

    # SQLite column names are case-insensitive: a header renamed 'COL5' -> 'col5' reuses the column
    existing_lower = {c.lower() for c in existing_cols}
    to_add = [c for c in cols_needed if c.lower() not in existing_lower]
    for c in to_add:
        cursor.execute(f'ALTER TABLE "{table_name}" ADD COLUMN "{c}" TEXT')


def _table_name_from_path(path: List[str]) -> str:
    s = "_".join([seg.replace(" ", "_") for seg in path])
    return re.sub(r"\W+", "_", s) or "inbox"


# --------------------- Minimized token helpers kept in core ---------------------
def _sanitize_slug(s: str) -> str:
    s = (s or "unknown").strip().replace("@", "_at_")
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", s) or "unknown"

def _extract_payload_datetime_token(tokens: List[str]) -> str:
    """
    Finds the first ts-like token (12+ digits or with _counter suffix) in an S/D payload list.
    Used only as a hint for filename tokens; final payload timestamp comes from timeshifter.
    """
    def head_before_underscore(s: str) -> str:
        s = s.strip()
        return s.split("_", 1)[0]

    try:
        start = tokens.index("DataLogger") + 1
    except ValueError:
        start = 0

    for j in range(start, len(tokens)):
        t = tokens[j].strip()
        if re.fullmatch(r"\d{6,}(?:_\d+)?", t):
            return head_before_underscore(t)

    for t in tokens:
        tt = t.strip()
        if re.fullmatch(r"\d{6,}(?:_\d+)?", tt):
            return head_before_underscore(tt)

    return ""


# --------------------- Dedupe keys (DB and file modes) ---------------------
def _get_entry_id(msg) -> str:
    try:
        eid = getattr(msg, "EntryID", "") or ""
        return str(eid)
    except Exception:
        return ""


def _hash_values(subject: str, sender: str, received_time: str, values: Sequence[str]) -> str:
    h = hashlib.sha256()
    h.update((subject or "").encode("utf-8", "ignore"))
    h.update((sender or "").encode("utf-8", "ignore"))
    h.update((received_time or "").encode("utf-8", "ignore"))
    for v in values:
        h.update((v or "").encode("utf-8", "ignore"))
    return h.hexdigest()


def _make_dedupe_key(entry_id: str, subject: str, sender: str, received_time: str, values: Sequence[str]) -> str:
    if entry_id:
        return "ID:" + entry_id
    return "H:" + _hash_values(subject, sender, received_time, values)


# DB-side dedupe (in the same .db)
def _ensure_db_dedupe_table(conn: sqlite3.Connection):
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS _dedupe_index (
            folder_tag TEXT NOT NULL,
            key TEXT NOT NULL,
            PRIMARY KEY (folder_tag, key)
        )
    """)
    conn.commit()


def _db_index_has(conn: sqlite3.Connection, folder_tag: str, key: str) -> bool:
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM _dedupe_index WHERE folder_tag=? AND key=? LIMIT 1", (folder_tag, key))
    return cur.fetchone() is not None


def _db_index_mark(conn: sqlite3.Connection, folder_tag: str, key: str):
    cur = conn.cursor()
    cur.execute(
        "INSERT OR IGNORE INTO _dedupe_index(folder_tag, key) VALUES(?,?)",
        (folder_tag, key),
    )


def _iter_payload_lines(body: str) -> List[Tuple[str, List[str]]]:
    out: List[Tuple[str, List[str]]] = []
    for raw in (body or "").splitlines():
        line = raw.strip()
        line = line.strip('"').strip("'")
        m = PAYLOAD_RE.match(line)
        if not m:
            continue
        tag = m.group(1)
        rest = m.group(2)
        toks = [t.strip() for t in rest.split(",")]
        while toks and toks[-1] in ("**", "##", ""):
            toks.pop()
        out.append((tag, toks))
    return out


def _is_digits(s: str) -> bool:
    return bool(re.fullmatch(r"\d{4,}", s or ""))


def _extract_logger_info_S(tokens: List[str], lookup_S: Dict[str, Any]) -> Tuple[str, str, int]:
    prefix = str(lookup_S.get("prefix", "F5"))
    serial = ""
    idx = 0
    try:
        dl = tokens.index("DataLogger")
        for j in range(dl + 1, min(dl + 5, len(tokens))):
            if _is_digits(tokens[j]):
                serial = tokens[j]
                idx = j + 1
                break
    except ValueError:
        for j, t in enumerate(tokens):
            if _is_digits(t):
                serial = t
                idx = j + 1
                break
    return prefix, serial, idx


def _parse_D_pairs(tokens: List[str], start_idx: int, missing: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    i = start_idx
    while i + 1 < len(tokens):
        k = (tokens[i] or "").strip()
        v = (tokens[i + 1] or "")
        if k in ("**", "##") or k == "":
            i += 2
            continue
        out[k] = v if v != "" else missing
        i += 2
    return out


# --------------------- Header + row building ---------------------
def _build_row_for_S(
    tokens: List[str],
    lookup: Dict[str, Any],
    missing: str,
) -> Tuple[List[str], Dict[str, str], str, str]:
    lookup_S = lookup.get("S", {})
    prefix, serial, _ = _extract_logger_info_S(tokens, lookup_S)

    values = tokens[:]
    cols = list(lookup_S.get("columns", []))
    if len(cols) < len(values):
        cols += [f"col{i+1}" for i in range(len(cols), len(values))]
    headers = _uniquify(cols)

    data_map: Dict[str, str] = {}
    for i, name in enumerate(headers):
        if i < len(values):
            v = values[i]
            data_map[name] = missing if (v is None or v == "") else v
        else:
            data_map[name] = missing

    payload_dt = _extract_payload_datetime_token(tokens)
    return headers, data_map, (f"{prefix}{serial}" if serial else prefix), payload_dt


def _build_row_for_D(
    tokens: List[str],
    lookup: Dict[str, Any],
    missing: str,
) -> Tuple[List[str], Dict[str, str], str, str]:
    lookup_D = lookup.get("D", {})
    label_map = {str(k): str(v) for k, v in dict(lookup_D.get("label_map", {})).items()}
    preferred: List[str] = [str(x) for x in (lookup_D.get("columns") or [])]

    prefix = str(lookup_D.get("prefix", "F5"))
    serial = ""

    try:
        i_hash = tokens.index("##")
    except ValueError:
        i_hash = -1

    xyz_val = ""
    tag_val = ""
    if i_hash >= 0:
        if i_hash + 1 < len(tokens):
            xyz_val = tokens[i_hash + 1].strip()
        if i_hash + 2 < len(tokens):
            tag_val = tokens[i_hash + 2].strip()

    # Capture K1/M2 tokens for use in CSV rows and filename tokens
    k1_val = ""
    m2_val = ""
    if i_hash >= 0:
        # post-## offsets: +1 XYZ, +2 TAG, +3 K1, +4 K1, +5 M2, +6 M2, +7 TS
        if i_hash + 3 < len(tokens):
            k1_val = tokens[i_hash + 3].strip()
        if i_hash + 5 < len(tokens):
            m2_val = tokens[i_hash + 5].strip()

    ts_token = ""
    if i_hash >= 0 and (i_hash + 7) < len(tokens):
        cand = tokens[i_hash + 7].strip()
        if re.fullmatch(r"\d{6,}", cand):
            ts_token = cand
    if not ts_token:
        for t in tokens[(i_hash + 1 if i_hash >= 0 else 0):]:
            if re.fullmatch(r"\d{6,}", t.strip()):
                ts_token = t.strip()
                break
    payload_dt = normalize_ts_len12(ts_token)

    kv_start = (i_hash + 8) if (i_hash >= 0 and (i_hash + 7) < len(tokens)) else len(tokens)

    kv_raw = _parse_D_pairs(tokens, kv_start, missing)
    present: Dict[str, str] = {}
    for raw_k, v in kv_raw.items():
        k = label_map.get(raw_k, raw_k)
        present[str(k)] = str(v) if v != "" else missing

    if xyz_val:
        present.setdefault("XYZ", xyz_val)
    if tag_val:
        present.setdefault("TAG", tag_val)
    if k1_val:
        present.setdefault("K1", k1_val)
    if m2_val:
        present.setdefault("M2", m2_val)

    extras = [k for k in present.keys() if k not in preferred]
    headers = _uniquify(preferred + extras)

    data_map: Dict[str, str] = {h: present.get(h, missing) for h in headers}

    logger_display = prefix
    return headers, data_map, logger_display, payload_dt


# --------------------- TXT helpers ---------------------
def _default_emit_config_S_to_D(lookup_S: Dict[str, Any]) -> Dict[str, Any]:
    cols = [str(c) for c in (lookup_S.get("columns") or [])]
    meta = {"Email_No", "Log_no", "C_S", "C_L", "Source", "date"}
    params = [c for c in cols if c not in meta]
    return {
        "xyz_from": "C_S",
        "tag_from": "Source",
        "timestamp_field": "date",
        "k1": "K1",
        "m2": "M2",
        "battery_label": "BATTERY",
        "battery_value": "12",
        "param_order": params,
        "param_labels": {"Bat1": "bat1", "Bat2": "bat2", "Bat3": "bat3"},
    }

def _emit_get(emit: Dict[str, Any], base_key: str, s_map: Dict[str, Any], default: Optional[str] = None) -> str:
    col_key = f"{base_key}_from"
    if col_key in emit and str(emit[col_key]):
        return str(s_map.get(str(emit[col_key]), "") or "")
    if base_key in emit and str(emit[base_key]):
        return str(emit[base_key])
    return "" if default is None else str(default)


def _compose_d_from_s_line(tokens: List[str], lookup: Dict[str, Any], missing: str) -> str:
    _, s_map, _logger_display, payload_dt = _build_row_for_S(tokens, lookup, missing)
    lookup_S = lookup.get("S", {})
    emit = dict(lookup_S.get("emit_d") or _default_emit_config_S_to_D(lookup_S))

    xyz = _emit_get(emit, "xyz", s_map, default=None)
    if not xyz:
        xf = str(emit.get("xyz_from", "") or "")
        xyz = s_map.get(xf, "") if xf else ""

    tag = _emit_get(emit, "tag", s_map, default=None)
    if not tag:
        tf = str(emit.get("tag_from", "") or "")
        tag = s_map.get(tf, "") if tf else ""

    ts_src = str(emit.get("timestamp_field", "") or "")
    ts_raw = s_map.get(ts_src, "") if ts_src else ""
    if not ts_raw:
        ts_raw = payload_dt
    ts12 = normalize_ts_len12(ts_raw)

    k1 = _emit_get(emit, "k1", s_map, default="K1")
    m2 = _emit_get(emit, "m2", s_map, default="M2")
    bat_lbl = _emit_get(emit, "battery_label", s_map, default="BATTERY")
    bat_val = _emit_get(emit, "battery_value", s_map, default="12")

    order: List[str] = [str(x) for x in (emit.get("param_order") or [])]
    labels: Dict[str, str] = {str(k): str(v) for k, v in (emit.get("param_labels") or {}).items()}

    parts: List[str] = [
        "#D", "100", "##",
        str(xyz or ""), str(tag or ""),
        k1, k1, m2, m2,
        ts12,
        bat_lbl, bat_val,
    ]
    for name in order:
        lbl = labels.get(name, name)
        val = s_map.get(name, missing)
        parts.append(lbl)
        parts.append(val)

    return ",".join(parts + ["**"])


def _compose_txt_payload_line(
    tag: str,
    tokens: List[str],
    lookup: Dict[str, Any],
    missing: str,
    *,
    cfg: EmailParserConfig,
    received_time: str,
    transmit_ts12: str = "",
) -> str:
    """
    Build one export line. Timestamp override is delegated to timeshifter.compute_effective_payload_ts12
    so both inbound #D and S→D behave identically.
    """

    if tag == "D":
        # copy as-is, then replace the timestamp column (if we can find it)
        line = "#D," + ",".join(tokens + ["**"])
        parts = line.split(",")

        t_idx = find_ts_idx_in_D_tokens(tokens)   # token index
        csv_idx = (t_idx + 1) if t_idx >= 0 else -1  # parts has '#D' prefix

        if 0 < csv_idx < len(parts):
            current = parts[csv_idx]
            new_ts = compute_effective_payload_ts12(
                tag=tag,
                received_time=received_time,
                transmit_ts12=transmit_ts12,
                lookup=lookup,
                cfg=cfg,
                current_ts12=current,
            )
            if new_ts:
                parts[csv_idx] = new_ts
        return ",".join(parts)

    # S → canonical #D
    line = _compose_d_from_s_line(tokens, lookup, missing)
    parts = line.split(",")
    if len(parts) >= 10 and parts[0] == "#D":
        current = parts[9]  # ts12 lives here in canonical D lines
        new_ts = compute_effective_payload_ts12(
            tag="S",
            received_time=received_time,
            transmit_ts12=transmit_ts12,
            lookup=lookup,
            cfg=cfg,
            current_ts12=current,
        )
        if new_ts:
            parts[9] = new_ts
        return ",".join(parts)

    return line


def folder_output(cfg: EmailParserConfig, path: Sequence[str]) -> Tuple[str, str]:
    """(filename pattern, granularity) for one folder: its own setting, else the parser's."""
    o = (getattr(cfg, "folder_outputs", None) or {}).get(folder_key(cfg, path)) or {}
    pat = (o.get("filename_pattern") or cfg.filename_pattern or "(payload_datetime)").strip()
    gran = (o.get("file_granularity") or cfg.file_granularity or "day").lower()
    if gran not in {"email", "day", "week", "month"}:
        gran = "day"
    return pat, gran


def _compose_out_name(
    cfg: EmailParserConfig, *, gran: str, ext: str, received_time: str, sender: str,
    folder_tag: str, pdt_for_name: str, extra_tokens: Dict[str, Any], pattern: Optional[str] = None,
) -> str:
    """Output file name for one email (same call for real runs and the preview)."""
    return compose_filename_tokens(
        pattern if pattern is not None else cfg.filename_pattern,
        granularity=gran,
        received_time=received_time,
        sender_slug=_sanitize_slug(sender),
        folder_slug=_sanitize_slug(folder_tag),
        payload_date_time_ts12=pdt_for_name,
        ext=ext,
        extra_tokens=extra_tokens,
        apply_shift=getattr(cfg, "shift_filename_time", False),
        shift_hhmm=getattr(cfg, "filename_time_shift", ""),
        shift_minutes=getattr(cfg, "filename_time_shift_minutes", 0),
        apply_tz=(getattr(cfg, "shift_filename_time", False) and getattr(cfg, "use_timezone_shift", False)),
        tz_name=getattr(cfg, "timezone_name", ""),
    )


def _empty_email_ts12(lookup: Dict[str, Any], cfg: EmailParserConfig, received_time: str, tx_ts12: str) -> str:
    """Timestamp for the '#S,<ts>,EMPTY,**' line written for an email without payload."""
    if lookup_uses_transmit_time(lookup) and tx_ts12:
        return tx_ts12
    if lookup_uses_transmit_last10(lookup) and tx_ts12:
        return compute_effective_payload_ts12(
            tag="S", received_time=received_time, transmit_ts12=tx_ts12,
            lookup={"timestamp_field": "tx_last10"}, cfg=cfg,
            current_ts12=yymmddhhmm_from_received(received_time) + "00",
        )
    if lookup_uses_received_last10(lookup):
        return received_prev10_ts12_from_received_time(received_time)
    return yymmddhhmm_from_received(received_time) + "00"


def _transmit_tokens(tx_iso: str, tx_ts12: str) -> Dict[str, str]:
    if not (tx_iso or tx_ts12):
        return {}
    return {
        "transmit_time_iso": tx_iso,   # raw ISO
        "transmit_iso": tx_iso,        # alias
        "transmit_ts12": tx_ts12,      # YYMMDDHHMMSS (no tz math)
        "transmit_time": tx_ts12,      # convenient short name
        "transit_time_iso": tx_iso,    # typo-friendly
        "transit_ts12": tx_ts12,
    }


def _payloads_from_body(body: str) -> Tuple[str, List[Tuple[str, List[str]]]]:
    """Plain #S/#D lines, or a decoded compressed blob. Returns (body, payloads)."""
    payloads = _iter_payload_lines(body)
    if not payloads:
        for cand in _find_encoded_payload_candidates(body):
            decoded = _maybe_decode_compressed_payload(cand)
            if decoded:
                body = (body or "").rstrip() + "\n" + decoded + "\n"
                payloads = _iter_payload_lines(body)
                break
    return body, payloads


# --------------------- File writers ---------------------
def _write_row_csv(path: str, headers: List[str], row: Dict[str, Any], write_header_if_new: bool = True):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    file_exists = os.path.isfile(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["subject", "sender", "received_time"] + headers)
        if write_header_if_new and not file_exists:
            w.writeheader()
        w.writerow(row)


def _write_payload_txt_line(path: str, line: str):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write((line or "") + "\n")


def _ensure_vrf_for_txt(txt_path: str) -> str:
    """
    Make an empty .vrf file next to the given .txt file and return its path.
    If it already exists, we leave it as-is.
    """
    base, _ = os.path.splitext(txt_path)
    vrf_path = base + ".vrf"
    os.makedirs(os.path.dirname(os.path.abspath(vrf_path)) or ".", exist_ok=True)
    # create empty (or touch existing)
    with open(vrf_path, "a", encoding="utf-8"):
        pass
    return vrf_path


# --------------------- BDC Backup source ---------------------

def _extract_bdc_sender(message: str) -> str:
    """Extract the TAG field from a #D line (position ##+2) to use as the lookup key."""
    for raw in (message or "").splitlines():
        line = raw.strip().strip('"').strip("'")
        m = PAYLOAD_RE.match(line)
        if not m:
            continue
        tag = m.group(1)
        if tag != "D":
            continue
        rest = m.group(2)
        toks = [t.strip() for t in rest.split(",")]
        try:
            i_hash = toks.index("##")
            if i_hash + 2 < len(toks):
                return toks[i_hash + 2]  # TAG field
        except ValueError:
            pass
    return "bdc-backup"


def _parse_bdc_json_records(content: str) -> List[Dict[str, Any]]:
    """
    Parse comma-separated JSON objects, with or without outer [].
    Returns list of dicts.
    """
    content = content.strip()
    if content.startswith("["):
        try:
            return json.loads(content)
        except Exception:
            pass
        # strip brackets and fall through
        content = content[1:]
        if content.endswith("]"):
            content = content[:-1]

    # Split on },{
    records = []
    depth = 0
    start = 0
    for i, ch in enumerate(content):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                chunk = content[start:i + 1].strip()
                try:
                    records.append(json.loads(chunk))
                except Exception:
                    pass
    return records


def _bdc_backup_iter_messages(
    cfg: "EmailParserConfig",
    folder_tag: str,
    dt_cutoff: Optional[datetime],
    logger: Optional[Callable[[str], None]],
) -> List[Any]:
    """Read .txt BDC backup files and return _MailRecord list (newest→oldest)."""

    @dataclass
    class _MailRecord:
        subject: str
        sender: str
        received_time: str
        body: str
        entry_id: str

    def log(msg: str):
        if logger:
            logger(msg)

    folder = (cfg.bdc_backup_folder or "").strip()
    if not folder or not os.path.isdir(folder):
        log(f"BDC backup folder not found: {folder!r}")
        return []

    recs: List[_MailRecord] = []
    for fname in sorted(os.listdir(folder)):
        if not fname.lower().endswith(".txt"):
            continue
        fpath = os.path.join(folder, fname)
        try:
            with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except Exception as e:
            log(f"BDC backup: cannot read {fname}: {e}")
            continue

        records = _parse_bdc_json_records(content)
        log(f"BDC backup: {fname} -> {len(records)} records")

        for rec in records:
            status = str(rec.get("status", "")).lower()
            if status not in ("failed", "pending"):
                continue

            message = str(rec.get("message", "")).strip()
            if not message:
                continue

            rec_id = str(rec.get("id", "")).strip()
            added_str = str(rec.get("added", "")).strip()

            # Parse received_time from "added" field (ISO format)
            received_time = ""
            if added_str:
                try:
                    dt = datetime.fromisoformat(added_str.replace("Z", "+00:00"))
                    received_time = dt.replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
                except Exception:
                    received_time = added_str[:19].replace("T", " ")

            if not received_time:
                received_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            # Apply cutoff filter
            if dt_cutoff is not None and received_time:
                try:
                    dt_rec = datetime.strptime(received_time, "%Y-%m-%d %H:%M:%S")
                    if dt_rec < dt_cutoff:
                        continue
                except Exception:
                    pass

            sender = _extract_bdc_sender(message)
            subject = f"BDC:{rec_id}" if rec_id else f"BDC:{status}"
            entry_id = rec_id or f"BDC:{fname}:{added_str}"

            recs.append(_MailRecord(
                subject=subject,
                sender=sender,
                received_time=received_time,
                body=message,
                entry_id=entry_id,
            ))

    recs.sort(key=lambda r: r.received_time, reverse=True)
    return recs


# --------------------- CSV source ---------------------

_CSV_TS_FORMATS = [
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
    "%Y%m%d%H%M%S",
]

_CSV_NAN_VALUES = {"", "nan", "NaN", "NAN", "n/a", "N/A", "NA", "null", "NULL", "None", "none", "#N/A", "#NA"}


def _parse_csv_ts(value: str, fmt: str) -> Optional[tuple]:
    """
    Returns (datetime, ts12_str) or None if unparseable.
    fmt="auto" tries _CSV_TS_FORMATS in order.
    ts12 is YYMMDDHHMMSS.
    """
    v = (value or "").strip()
    if not v:
        return None
    formats = _CSV_TS_FORMATS if fmt.lower() == "auto" else [fmt]
    for f in formats:
        try:
            dt = datetime.strptime(v, f)
            ts12 = dt.strftime("%y%m%d%H%M%S")
            return dt, ts12
        except Exception:
            continue
    return None


def _sanitize_d_key(name: str) -> str:
    """Remove characters that would break #D CSV format."""
    return re.sub(r"[,*]+", "_", (name or "").strip())


def _load_csv_header_cfg(config_path: str, filename: str, defaults: Dict[str, Any]) -> Dict[str, Any]:
    """
    Load per-pattern config JSON for a given filename.
    JSON structure:
      {
        "*.csv": { "xyz": "EW1", "tag": "SBC1W", ... },
        "Alpha_*.csv": { "xyz": "AL", "tag": "ALPHA" },
        "default": { ... }
      }
    Keys are fnmatch patterns checked in order; "default" is fallback.
    Returns merged dict: defaults overridden by matched section.
    """
    if not config_path or not os.path.isfile(config_path):
        return dict(defaults)
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            blob = json.load(f)
        if not isinstance(blob, dict):
            return dict(defaults)
        # Try patterns in order (skip "default")
        for pattern, section in blob.items():
            if pattern == "default":
                continue
            if fnmatch.fnmatch(filename, pattern):
                merged = dict(defaults)
                if isinstance(section, dict):
                    merged.update({k: v for k, v in section.items() if v is not None and v != ""})
                return merged
        # Fallback to "default" key
        if "default" in blob and isinstance(blob["default"], dict):
            merged = dict(defaults)
            merged.update({k: v for k, v in blob["default"].items() if v is not None and v != ""})
            return merged
    except Exception:
        pass
    return dict(defaults)


def _csv_source_iter_messages(
    cfg: "EmailParserConfig",
    folder_tag: str,
    dt_cutoff: Optional[datetime],
    logger: Optional[Callable[[str], None]],
) -> List[Any]:
    """Read .csv files from csv_source_folder and build #D _MailRecord list (newest→oldest)."""

    @dataclass
    class _MailRecord:
        subject: str
        sender: str
        received_time: str
        body: str
        entry_id: str

    def log(msg: str):
        if logger:
            logger(msg)

    folder = (cfg.csv_source_folder or "").strip()
    if not folder or not os.path.isdir(folder):
        log(f"CSV source folder not found: {folder!r}")
        return []

    # Build defaults from cfg
    cfg_defaults = {
        "xyz": cfg.csv_xyz or "",
        "tag": cfg.csv_tag or "",
        "k1": cfg.csv_k1 or "K1",
        "m2": cfg.csv_m2 or "MW",
        "battery_label": cfg.csv_battery_label or "Battery",
        "battery_value": cfg.csv_battery_value or "12.0",
        "timestamp_col": cfg.csv_timestamp_col or "timestamp",
        "timestamp_format": cfg.csv_timestamp_format or "auto",
        "skip_cols": cfg.csv_skip_cols or "",
        "skip_nan": cfg.csv_skip_nan,
        "seq_start": int(cfg.csv_seq_start or 1),
    }

    skip_cols_global = {s.strip() for s in (cfg.csv_skip_cols or "").split(",") if s.strip()}

    recs = []

    for fname in sorted(os.listdir(folder)):
        if not fname.lower().endswith(".csv"):
            continue
        fpath = os.path.join(folder, fname)

        # Load per-pattern overrides
        h = _load_csv_header_cfg(cfg.csv_source_config, fname, cfg_defaults)

        xyz = str(h.get("xyz", "") or "")
        tag = str(h.get("tag", "") or "")
        k1 = str(h.get("k1", "K1") or "K1")
        m2 = str(h.get("m2", "MW") or "MW")
        bat_lbl = str(h.get("battery_label", "Battery") or "Battery")
        bat_val = str(h.get("battery_value", "12.0") or "12.0")
        ts_col = str(h.get("timestamp_col", "timestamp") or "timestamp")
        ts_fmt = str(h.get("timestamp_format", "auto") or "auto")
        skip_nan = bool(h.get("skip_nan", True))
        seq = int(h.get("seq_start", 1) or 1)

        # Build skip set for this file
        skip_extra = str(h.get("skip_cols", "") or "")
        skip_cols = set(skip_cols_global)
        for s in skip_extra.split(","):
            s = s.strip()
            if s:
                skip_cols.add(s)

        try:
            with open(fpath, "r", encoding="utf-8", errors="replace", newline="") as f:
                reader = csv.DictReader(f)
                rows = list(reader)
        except Exception as e:
            log(f"CSV source: cannot read {fname}: {e}")
            continue

        log(f"CSV source: {fname} -> {len(rows)} rows")

        for row in rows:
            ts_raw = str(row.get(ts_col, "") or "").strip()
            parsed = _parse_csv_ts(ts_raw, ts_fmt)
            if parsed is None:
                continue
            dt_row, ts12 = parsed

            # Cutoff filter
            if dt_cutoff is not None and dt_row < dt_cutoff:
                continue

            received_time = dt_row.strftime("%Y-%m-%d %H:%M:%S")

            # Build key-value pairs
            kv_parts = []
            for col, val in row.items():
                if col is None:
                    continue
                col_s = str(col).strip()
                if not col_s:
                    continue
                if col_s == ts_col:
                    continue
                if col_s in skip_cols:
                    continue
                val_s = str(val).strip() if val is not None else ""
                if skip_nan and val_s in _CSV_NAN_VALUES:
                    continue
                key = _sanitize_d_key(col_s)
                kv_parts.append(key)
                kv_parts.append(val_s)

            d_parts = (
                ["#D", str(seq), "##", xyz, tag, k1, k1, m2, m2, ts12, bat_lbl, bat_val]
                + kv_parts
            )
            body = ",".join(d_parts)

            entry_id = f"CSV:{fname}:{ts_raw}:{seq}"
            subject = f"CSV:{fname}:{ts12}"
            sender = tag if tag else fname

            recs.append(_MailRecord(
                subject=subject,
                sender=sender,
                received_time=received_time,
                body=body,
                entry_id=entry_id,
            ))
            seq += 1

    recs.sort(key=lambda r: r.received_time, reverse=True)
    return recs


# --------------------- Runner ---------------------
def _uses_outlook(cfg: EmailParserConfig) -> bool:
    if getattr(cfg, "webhook_enabled", False) or getattr(cfg, "bdc_backup_enabled", False)             or getattr(cfg, "csv_source_enabled", False):
        return False
    return (getattr(cfg, "source_type", "outlook") or "outlook").lower() != "imap"


def run_parser(cfg: EmailParserConfig, logger: Optional[Callable[[str], None]] = None,
               on_state_reset: Optional[Callable[[], None]] = None,
               should_yield: Optional[Callable[[], bool]] = None, start_folder: int = 0) -> Dict[str, Any]:
    """Run one parser pass.

    Outlook runs are wrapped in outlook_com_session(): COM is initialised on the
    worker thread and every Outlook object is released when the run ends, so
    MAPI objects don't pile up inside Outlook between runs.
    on_state_reset: called right after a one-shot 'reload all emails' reset (cfg.reset_state_before_run
    is then already False), so the caller can save that straight away, not only when the long run ends.
    should_yield: asked before each folder after the first; True = stop here (finished folders keep their
    checkpoints) and return with results['__paused__'] = {'remaining': n, 'next': i}, so a waiting parser can
    run. start_folder: carry on a paused run from that folder (earlier folders were done).
    """
    try:
        if not _uses_outlook(cfg):
            return _run_parser_impl(cfg, logger, on_state_reset, should_yield, start_folder)

        err_text = None
        with outlook_com_session():
            try:
                return _run_parser_impl(cfg, logger, on_state_reset, should_yield, start_folder)
            except Exception as e:
                # Keep the message (the manager matches on it) but drop the
                # traceback: its frames hold live Outlook objects.
                err_text = f"{type(e).__module__}.{type(e).__name__}: {e}"
        raise RuntimeError(err_text)
    finally:
        try:
            _cleanup_local_output(cfg, logger)
        except Exception:
            pass


def _cleanup_local_output(cfg: EmailParserConfig, logger: Optional[Callable[[str], None]] = None) -> None:
    """Auto-delete exported files older than cfg.local_retention_days from output_dir.

    Only top-level .txt / .csv / .vrf files in the parser's own output folder
    are removed, at most once an hour per folder. Never runs when the output
    folder is (or contains) a BDC/CSV *source* folder.
    """
    days = int(getattr(cfg, "local_retention_days", 0) or 0)
    fmt = (cfg.output_format or "db").lower()
    out_dir = (cfg.output_dir or "").strip()
    if days <= 0 or fmt not in ("csv", "txt") or not cfg.use_local_output or not out_dir:
        return
    out_abs = os.path.normcase(os.path.abspath(out_dir))
    if not os.path.isdir(out_abs) or os.path.dirname(out_abs) == out_abs:  # missing or a drive root
        return
    for src in (getattr(cfg, "bdc_backup_folder", ""), getattr(cfg, "csv_source_folder", "")):
        src = (src or "").strip()
        if src:
            src_abs = os.path.normcase(os.path.abspath(src))
            try:
                if os.path.commonpath([src_abs, out_abs]) in (src_abs, out_abs):
                    return
            except ValueError:
                pass

    now = time.time()
    if now - _LAST_OUTPUT_CLEANUP.get(out_abs, 0.0) < 3600:
        return
    _LAST_OUTPUT_CLEANUP[out_abs] = now

    cutoff = now - days * 86400
    removed = 0
    freed = 0
    with os.scandir(out_abs) as it:
        for entry in it:
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                if os.path.splitext(entry.name)[1].lower() not in (".txt", ".csv", ".vrf"):
                    continue
                st = entry.stat(follow_symlinks=False)
                if st.st_mtime >= cutoff:
                    continue
                os.remove(entry.path)
                removed += 1
                freed += st.st_size
            except OSError:
                continue  # in use / permission: try again next time
    if removed and logger and not getattr(cfg, "quiet", False):
        logger(f"Auto-delete: removed {removed} file(s) older than {days} d from {out_dir} "
               f"({freed / 1e6:.1f} MB)")


_LAST_OUTPUT_CLEANUP: Dict[str, float] = {}


def _run_parser_impl(cfg: EmailParserConfig, logger: Optional[Callable[[str], None]] = None,
                     on_state_reset: Optional[Callable[[], None]] = None,
                     should_yield: Optional[Callable[[], bool]] = None, start_folder: int = 0) -> Dict[str, Any]:
    def log(msg: str):
        if getattr(cfg, "quiet", True):
            return
        if logger:
            logger(msg)

    # Normalize once per run (covers live GUI edits)
    normalize_time_shifts_inplace(cfg)

    fmt = (cfg.output_format or "db").lower()

    """
    Fast run WITHOUT Outlook.Restrict:
      • Sort newest→oldest, compute cutoff = checkpoint − lookback_hours, and STOP when older.
      • DB mode: growing schema + _dedupe_index; checkpoint still maintained.
      • File modes (csv/txt):
          - Bracketed filename tokens (now includes transmit-time tokens, if present in email body).
          - Per-folder checkpoints (state DB in project folder, named per parser).
          - Exports table prevents duplicate rows; processed EntryIDs avoid re-reading bodies.
      • TXT:
          - '#D' payloads copied as-is (optionally override timestamp with Transmit Time or received_last10).
          - '#S' payloads are converted to canonical '#D' lines as configured.
          - Optional overrides: Transmit Time (exact, no tz math) or received time floored to previous 10 minutes.
      • Optional FTP upload (FTP or FTPS). Enable local output, FTP output, or both.
    """

    if fmt == "db":
        if not cfg.db_path:
            raise ValueError("EmailParserConfig.db_path is empty.")
        os.makedirs(os.path.dirname(os.path.abspath(cfg.db_path) or "."), exist_ok=True)
        log(f"Running email parser → DB: {cfg.db_path} | source: {('WEBHOOK' if getattr(cfg, 'webhook_enabled', False) else cfg.mailbox)} | {len(cfg.folder_paths or [])} folder(s)")
    else:
        # Destinations
        if not (cfg.use_local_output or cfg.use_ftp_output):
            raise ValueError("No output destination selected. Enable use_local_output and/or use_ftp_output.")
        if cfg.use_local_output and not cfg.output_dir:
            raise ValueError("output_dir is empty while local output is enabled.")

    # Determine destination directory for FILE outputs (csv/txt)
    dest_dir: Optional[str] = None
    temp_dir_for_run: Optional[str] = None
    if fmt in ("csv", "txt"):
        if cfg.use_local_output:
            dest_dir = cfg.output_dir
            os.makedirs(dest_dir, exist_ok=True)
        else:
            temp_dir_for_run = tempfile.mkdtemp(prefix="email_parser_tmp_")
            dest_dir = temp_dir_for_run
        log(
            f"Running email parser → {fmt.upper()} to "
            f"{'LOCAL' if cfg.use_local_output else 'TEMP'} dir: {dest_dir} | "
            f"FTP={'ON' if cfg.use_ftp_output else 'OFF'} | "
            f"source: {('WEBHOOK' if getattr(cfg, 'webhook_enabled', False) else cfg.mailbox)} | "
            f"{len(cfg.folder_paths or [])} folder(s)"
        )

    use_webhook = bool(getattr(cfg, "webhook_enabled", False))
    use_bdc = bool(getattr(cfg, "bdc_backup_enabled", False))
    use_csv = bool(getattr(cfg, "csv_source_enabled", False))
    _use_messages = use_webhook or use_bdc or use_csv

    # Optional FTP pre-check
    ftp_session: Optional[FTPSession] = None
    if fmt in ("csv", "txt") and cfg.use_ftp_output:
        ftp_session = FTPSession(cfg, logger)
        if cfg.ftp_check_on_start:
            ok, err = ftp_session.test_connection()
            if ok:
                log("FTP connection OK.")
            else:
                log(f"FTP connection check failed: {err}")

    # Email mailbox handle if not a file/webhook source — select backend based on source_type
    _use_imap = (getattr(cfg, "source_type", "outlook") or "outlook").lower() == "imap"
    if not _use_messages:
        if _use_imap:
            from utils.Email_parser import email_parser_imap as _imap_mod
            _imap_mod.configure(
                host=cfg.imap_host,
                port=cfg.imap_port,
                use_ssl=cfg.imap_use_ssl,
                username=cfg.imap_username,
                password=cfg.imap_password,
            )
            mailbox = _imap_mod.resolve_mailbox(cfg.mailbox)
            _resolve_folder_path = _imap_mod.resolve_folder_path
            _get_sender_email_fn = _imap_mod.get_sender_email
            log(f"IMAP backend: {cfg.imap_host} as {cfg.imap_username}")
        else:
            mailbox = resolve_mailbox(cfg.mailbox)
            _ = _get_namespace()  # ensure Outlook COM objects are created
            _resolve_folder_path = resolve_folder_path
            _get_sender_email_fn = _get_sender_email

    # ---------- Resolve a SAFE state base (never inside the output directory) ----------
    def _abs(p: Optional[str]) -> str:
        return os.path.abspath(p) if p else ""

    def _is_within(child: str, parent: str) -> bool:
        try:
            c = _abs(child)
            p = _abs(parent)
            if not c or not p:
                return False
            return os.path.commonpath([c, p]) == p
        except Exception:
            return False

    # Same rules as state_db_path() (used by the export monitor)
    base_for_state = resolve_state_dir(cfg, dest_dir)

    state_conn = _open_state_db(base_for_state, cfg.parser_name or "default")
    export_rows: Dict[str, List[int]] = {}   # output file -> export_log ids (for the FTP result)

    def _log_export(folder_tag_: str, path_: Sequence[str], out_path_: str, **kw) -> None:
        rid = _record_export(state_conn, folder_tag_, folder_key(cfg, path_), out_path_, **kw)
        if rid is not None:
            export_rows.setdefault(out_path_, []).append(rid)

    # Manual window (one run): parse once
    dt_manual_from = _parse_local_dt(getattr(cfg, "manual_from", ""))
    dt_manual_to = _parse_local_dt(getattr(cfg, "manual_to", ""))  # None = up to now
    respect_ckpt = bool(getattr(cfg, "respect_checkpoint", True))
    update_ckpt = bool(getattr(cfg, "update_checkpoint", True))

    # Optional state reset (whole parser)
    if getattr(cfg, "reset_state_before_run", False):
        try:
            reset_state(base_for_state, cfg.parser_name or "default")
            log("State reset: cleared checkpoints/dedupe for this parser.")
            # One-shot: the next scheduled run resumes from the new checkpoints
            cfg.reset_state_before_run = False
            if on_state_reset:
                try:
                    on_state_reset()        # save "done" now: a reload can take long and be interrupted
                except Exception:
                    pass
        except Exception as e:
            log(f"State reset failed: {e}")

    conn = None
    cursor = None

    # Track files touched per folder (for FTP upload later)
    touched_files_per_folder: Dict[str, set[str]] = {}

    try:
        if fmt == "db":
            conn = sqlite3.connect(cfg.db_path)
            cursor = conn.cursor()
            _ensure_db_dedupe_table(conn)

        results: Dict[str, Dict[str, int]] = {}

        all_paths = list(cfg.folder_paths or [])
        start_folder = start_folder if 0 <= int(start_folder or 0) < len(all_paths) else 0
        if start_folder and logger:
            logger(f"Continuing from folder {start_folder + 1} of {len(all_paths)} (the earlier ones were done).")
        for fi, raw_path in enumerate(all_paths):
            if fi < start_folder:
                continue
            # Give way between folders (never inside one: a half-read folder would leave a gap)
            if fi > start_folder and should_yield is not None:
                try:
                    stop = bool(should_yield())
                except Exception:
                    stop = False
                if stop:
                    remaining = len(all_paths) - fi
                    if logger:
                        logger(f"Pausing for a waiting parser; {remaining} folder(s) continue on the next run.")
                    results["__paused__"] = {"remaining": remaining, "next": fi}
                    break

            # Normalize path; also strip mailbox prefix if present
            path = list(raw_path or [])
            if path and path[0].strip().lower() == (cfg.mailbox or DEFAULT_MAILBOX).strip().lower():
                path = path[1:]

            table = _table_name_from_path(path)
            folder_tag = table

            touched_files_per_folder.setdefault(folder_tag, set())

            # Determine cutoff from checkpoint (used by both modes)
            last_checkpoint = _get_checkpoint(state_conn, folder_tag)

            # Checkpoint written for a different database / output folder? Then the new output
            # has never seen this folder's older emails: back-fill instead of resuming.
            target_now = _output_target(cfg)
            target_was = _get_output_target(state_conn, folder_tag)
            new_output = bool(last_checkpoint) and (
                (target_was is not None and target_was != target_now)
                or (target_was is None and fmt == "db" and not _table_exists(conn, table))
            )
            if new_output:
                since = f"{dt_manual_from:%Y-%m-%d %H:%M}" if dt_manual_from else "the oldest email in the folder"
                log(f"New output for {table}: loading all emails since {since} "
                    f"(previous checkpoint {last_checkpoint} belonged to another output).")
                last_checkpoint = ""

            # Lower bound (oldest we will read)
            dt_cutoff = None
            if dt_manual_from:
                if respect_ckpt and last_checkpoint:
                    dt_cutoff = dt_manual_from
                    try:
                        dt_chk = datetime.strptime(last_checkpoint, "%Y-%m-%d %H:%M:%S")
                        dt_look = dt_chk - _td(hours=max(0, int(cfg.lookback_hours or 0)))
                        if dt_look > dt_cutoff:
                            dt_cutoff = dt_look
                    except Exception:
                        pass
                else:
                    dt_cutoff = dt_manual_from
            else:
                if last_checkpoint:
                    try:
                        dt_chk = datetime.strptime(last_checkpoint, "%Y-%m-%d %H:%M:%S")
                        dt_cutoff = dt_chk - _td(hours=max(0, int(cfg.lookback_hours or 0)))
                        log(f"Cutoff from checkpoint {dt_chk:%Y-%m-%d %H:%M:%S} with lookback {cfg.lookback_hours}h → {dt_cutoff:%Y-%m-%d %H:%M:%S}")
                    except Exception as e:
                        log(f"Bad checkpoint '{last_checkpoint}' ({e}); scanning from newest.")

            # Upper bound (newest we will include)
            dt_upper = dt_manual_to  # None means "up to now"

            preloaded_keys: set[str] = set()
            if fmt in ("csv", "txt"):
                preloaded_keys = _load_export_keys(state_conn, folder_tag)
            processed_ids: set[str] = _load_processed_ids(state_conn, folder_tag)
            if new_output:
                preloaded_keys, processed_ids = set(), set()

            # --------- Source-specific message enumeration ----------
            messages = []
            if use_webhook:
                try:
                    messages = _webhook_iter_messages(cfg, folder_tag, dt_cutoff, logger)
                    log(f"Polling WEBHOOK {cfg.webhook_url} | {len(messages)} items (newest->oldest)")
                except Exception as e:
                    log(f"Webhook fetch failed: {e}")
                    results[' > '.join(path)] = {"inserted": 0, "skipped": 0}
                    continue
            elif use_bdc:
                try:
                    messages = _bdc_backup_iter_messages(cfg, folder_tag, dt_cutoff, logger)
                    log(f"BDC backup folder {cfg.bdc_backup_folder} | {len(messages)} messages")
                except Exception as e:
                    log(f"BDC backup read failed: {e}")
                    results[' > '.join(path)] = {"inserted": 0, "skipped": 0}
                    continue
            elif use_csv:
                try:
                    messages = _csv_source_iter_messages(cfg, folder_tag, dt_cutoff, logger)
                    log(f"CSV source folder {cfg.csv_source_folder} | {len(messages)} messages")
                except Exception as e:
                    log(f"CSV source read failed: {e}")
                    results[' > '.join(path)] = {"inserted": 0, "skipped": 0}
                    continue
            else:
                try:
                    folder = _resolve_folder_path(mailbox, path)
                except Exception as e:
                    # Log first for visibility
                    log(f"Folder not found: {cfg.mailbox} > " + " > ".join(path) + f" ({e})")

                    # If this looks like a transient Outlook/MAPI/COM problem, bubble it up so the manager
                    # can trigger the Outlook restart + retry (and possibly app restart).
                    emsg = (str(e) or "").lower()
                    if (
                            "microsoft outlook" in emsg
                            or "mapi" in emsg
                            or "the attempted operation failed" in emsg
                            or "object could not be found" in emsg
                            or "rpc_e_server_unavailable" in emsg
                            or "-2147221233" in emsg  # common HRESULT for this case
                            or "-2147352567" in emsg  # COM wrapper code often accompanying it
                    ):
                        raise RuntimeError(f"Outlook folder access error: {e}") from e

                    # Otherwise treat as a genuine path/folder config issue and keep going
                    results[" > ".join(path)] = {"inserted": 0, "skipped": 1}
                    continue

                try:
                    items = folder.Items
                except Exception as e:
                    log(f"Failed to read items: {e}")
                    results[" > ".join(path)] = {"inserted": 0, "skipped": 0}
                    continue
                try:
                    items.Sort("[ReceivedTime]", True)
                except Exception:
                    pass

            iterable = messages if _use_messages else items
            count = len(messages) if _use_messages else getattr(items, "Count", -1)
            if use_webhook:
                source_label = "WEBHOOK"
            elif use_bdc:
                source_label = "BDC_BACKUP"
            elif use_csv:
                source_label = "CSV_SOURCE"
            else:
                source_label = cfg.mailbox
            log(f"Scanning {source_label} > " + " > ".join(path) + (f" | {count} items" if isinstance(count, int) and count >= 0 else ""))

            inserted = 0
            skipped_total = 0
            skip_counts: Dict[str, int] = {}
            skip_sample: Dict[str, str] = {}
            max_received_seen: Optional[str] = None
            earliest_failed: Optional[str] = None  # oldest email that could not be written

            ext = ".csv" if fmt == "csv" else ".txt" if fmt == "txt" else ""
            name_pattern, gran = folder_output(cfg, path)   # per-folder file name

            for msg in iterable:
                exported_any_for_message = False
                already_stored = False  # every payload of this email is already in the DB
                write_failed = False
                entry_id = ""
                try:
                    if _use_messages:
                        # msg is a _MailRecord (webhook / BDC backup / CSV source)
                        subject = msg.subject or ""
                        sender_name = msg.sender or ""
                        sender_email = msg.sender or ""
                        entry_id = msg.entry_id or ""
                        received_time = msg.received_time or ""
                        body = msg.body or ""
                    else:
                        entry_id = _get_entry_id(msg)
                        try:
                            received_time = msg.ReceivedTime.strftime("%Y-%m-%d %H:%M:%S")
                        except Exception:
                            received_time = ""
                        # Subject/sender/body are read only after the cutoff and
                        # processed-id checks below (fewer MAPI calls per run).
                        subject = sender_name = sender_email = body = None

                        # Upper bound (manual_to)
                        if dt_upper is not None and received_time:
                            try:
                                dt_rec = datetime.strptime(received_time, "%Y-%m-%d %H:%M:%S")
                                if dt_rec > dt_upper:
                                    continue
                            except Exception:
                                pass

                    # Cutoff (older bound)
                    if dt_cutoff is not None and received_time:
                        try:
                            dt_rec = datetime.strptime(received_time, "%Y-%m-%d %H:%M:%S")
                            if dt_rec < dt_cutoff:
                                log(f"Reached cutoff {dt_cutoff:%Y-%m-%d %H:%M:%S}; stopping early.")
                                break
                        except Exception:
                            pass

                    if entry_id and entry_id in processed_ids:
                        continue

                    if body is None:  # Outlook item: fetch the remaining fields now
                        subject = getattr(msg, "Subject", "") or ""
                        sender_name = getattr(msg, "SenderName", "") or ""
                        sender_email = _get_sender_email_fn(msg)
                        body = getattr(msg, "Body", "") or ""

                    if received_time:
                        if (max_received_seen is None) or (received_time > max_received_seen):
                            max_received_seen = received_time

                    # Parse Transmit Time from the email body (if present)
                    tx_iso, tx_ts12 = extract_transmit_time_from_body(body)
                    tx_tokens: Dict[str, str] = _transmit_tokens(tx_iso, tx_ts12)

                    lookup = _load_lookup_bundle(cfg.lookup_path, sender_email, logger)

                    # Plain #S/#D lines first, else a compressed/encoded blob near the "Data:" section
                    body, payloads = _payloads_from_body(body)

                    # ---------- No payload ----------
                    if not payloads:
                        pref_cols = list(lookup.get("S", {}).get("columns") or lookup.get("D", {}).get("columns") or [])
                        headers_for_row = _uniquify(pref_cols if pref_cols else ["col1"])
                        data_map = {h: cfg.missing_value for h in headers_for_row}
                        values_for_hash = [data_map[h] for h in headers_for_row]
                        dedupe_key = _make_dedupe_key(entry_id, subject, sender_email or sender_name, received_time, values_for_hash)

                        if cursor is not None:
                            if _db_index_has(conn, folder_tag, dedupe_key):
                                reason = "duplicate"
                                already_stored = True
                                skipped_total += 1
                                skip_counts[reason] = skip_counts.get(reason, 0) + 1
                                skip_sample.setdefault(reason, f"subj='{subject}' from='{sender_email or sender_name}' when='{received_time}'")
                            else:
                                _ensure_table_with_columns(cursor, table, headers_for_row)
                                insert_cols = ["subject", "sender", "received_time"] + headers_for_row
                                placeholders = ", ".join(["?"] * len(insert_cols))
                                sql = f'INSERT INTO "{table}" (' + ", ".join([f'"{c}"' for c in insert_cols]) + f") VALUES ({placeholders})"
                                params = [subject, sender_email or sender_name, received_time] + [data_map[h] for h in headers_for_row]
                                cursor.execute(sql, params)
                                _db_index_mark(conn, folder_tag, dedupe_key)
                                inserted += 1
                                exported_any_for_message = True
                        else:
                            if dedupe_key in preloaded_keys:
                                reason = "already_exported"
                                skipped_total += 1
                                skip_counts[reason] = skip_counts.get(reason, 0) + 1
                                skip_sample.setdefault(reason, f"subj='{subject}' from='{sender_email or sender_name}' when='{received_time}'")
                            else:
                                # Compose filename, merging transmit-time tokens if present
                                pdt_for_name = ""
                                if fmt == "txt" and lookup_uses_received_last10(lookup):
                                    pdt_for_name = received_prev10_ts12_from_received_time(received_time)

                                extra_for_name = make_filename_extra_tokens(received_time, tx_tokens)
                                out_name = _compose_out_name(
                                    cfg, gran=gran, ext=ext, received_time=received_time,
                                    sender=sender_email or sender_name, folder_tag=folder_tag,
                                    pdt_for_name=pdt_for_name, extra_tokens=extra_for_name,
                                    pattern=name_pattern,
                                )

                                out_path = os.path.join(dest_dir, out_name)

                                if fmt == "csv":
                                    row = {"subject": subject, "sender": sender_email or sender_name, "received_time": received_time, **data_map}
                                    _write_row_csv(out_path, headers_for_row, row, write_header_if_new=not os.path.exists(out_path))
                                elif fmt == "txt":
                                    ts12 = _empty_email_ts12(lookup, cfg, received_time, tx_ts12)
                                    _write_payload_txt_line(out_path, f"#S,{ts12},EMPTY,**")
                                    _log_export(folder_tag, path, out_path, lines=1, empty=True,
                                                data_ts12=ts12, received_time=received_time)

                                    # make matching .vrf if requested (TXT + FTP only)
                                    if cfg.use_ftp_output and getattr(cfg, "ftp_make_vrf_files", False):
                                        vrf_path = _ensure_vrf_for_txt(out_path)
                                        touched_files_per_folder[folder_tag].add(vrf_path)

                                _index_mark(state_conn, folder_tag, dedupe_key)
                                preloaded_keys.add(dedupe_key)
                                touched_files_per_folder[folder_tag].add(out_path)
                                inserted += 1
                                exported_any_for_message = True
                        continue

                    # ---------- Has one or more payload lines ----------
                    use_entry_id = entry_id if len(payloads) <= 1 else ""

                    out_path: Optional[str] = None
                    txt_lines_written = 0
                    txt_first_ts12 = ""
                    file_headers_for_this_email: Optional[List[str]] = None
                    first_payload_extra_tokens: Optional[Dict[str, Any]] = None
                    first_payload_dt: str = ""

                    for (tag, toks) in payloads:
                        if tag == "S":
                            headers_for_row, data_map, _logger_display, payload_dt = _build_row_for_S(toks, lookup, cfg.missing_value)
                        else:
                            headers_for_row, data_map, _logger_display, payload_dt = _build_row_for_D(toks, lookup, cfg.missing_value)

                        if first_payload_extra_tokens is None:
                            first_payload_extra_tokens = dict(data_map)
                            first_payload_dt = payload_dt or ""

                            # NEW: expose lookup prefixes for filename patterns
                            s_prefix = (lookup.get("S") or {}).get("prefix", "")
                            d_prefix = (lookup.get("D") or {}).get("prefix", "")

                            # Generic token everyone can use: (prefix)
                            if tag == "S":
                                first_payload_extra_tokens.setdefault("prefix", s_prefix)
                            else:
                                first_payload_extra_tokens.setdefault("prefix", d_prefix)

                            # Optional: expose both for completeness
                            first_payload_extra_tokens.setdefault("s_prefix", s_prefix)
                            first_payload_extra_tokens.setdefault("d_prefix", d_prefix)

                            if tx_tokens:
                                first_payload_extra_tokens.update(tx_tokens)

                        values_for_hash = [data_map.get(h, "") for h in headers_for_row]
                        dedupe_key = _make_dedupe_key(use_entry_id, subject, sender_email or sender_name, received_time, values_for_hash)

                        if cursor is not None:
                            if _db_index_has(conn, folder_tag, dedupe_key):
                                reason = "duplicate"
                                already_stored = True
                                skipped_total += 1
                                skip_counts[reason] = skip_counts.get(reason, 0) + 1
                                skip_sample.setdefault(reason, f"subj='{subject}' from='{sender_email or sender_name}' when='{received_time}'")
                                continue

                            out_hdrs = _output_headers(headers_for_row, tag, lookup)
                            _ensure_table_with_columns(cursor, table, out_hdrs)
                            insert_cols = ["subject", "sender", "received_time"] + out_hdrs
                            placeholders = ", ".join(["?"] * len(insert_cols))
                            sql = f'INSERT INTO "{table}" (' + ", ".join([f'"{c}"' for c in insert_cols]) + f") VALUES ({placeholders})"
                            params = [subject, sender_email or sender_name, received_time] + [data_map.get(h, cfg.missing_value) for h in out_hdrs]
                            cursor.execute(sql, params)
                            _db_index_mark(conn, folder_tag, dedupe_key)
                            inserted += 1
                            exported_any_for_message = True
                            continue

                        if dedupe_key in preloaded_keys:
                            reason = "already_exported"
                            skipped_total += 1
                            skip_counts[reason] = skip_counts.get(reason, 0) + 1
                            skip_sample.setdefault(reason, f"subj='{subject}' from='{sender_email or sender_name}' when='{received_time}'")
                            continue

                        if out_path is None:
                            # Possibly override (payload_datetime) in filename for TXT
                            pdt_for_name = first_payload_dt
                            if fmt == "txt" and lookup_uses_received_last10(lookup):
                                pdt_for_name = received_prev10_ts12_from_received_time(received_time)

                            # Merge payload tokens with (received_last10min) + transmit tokens
                            extra_for_name = make_filename_extra_tokens(received_time, first_payload_extra_tokens or {})

                            out_name = _compose_out_name(
                                cfg, gran=gran, ext=ext, received_time=received_time,
                                sender=sender_email or sender_name, folder_tag=folder_tag,
                                pdt_for_name=pdt_for_name, extra_tokens=extra_for_name,
                                pattern=name_pattern,
                            )

                            out_path = os.path.join(dest_dir, out_name)
                            file_headers_for_this_email = _output_headers(headers_for_row, tag, lookup)

                        if fmt == "txt":
                            line_txt = _compose_txt_payload_line(
                                tag, toks, lookup, cfg.missing_value,
                                cfg=cfg, received_time=received_time, transmit_ts12=tx_ts12
                            )
                            _write_payload_txt_line(out_path, line_txt)
                            txt_lines_written += 1
                            if not txt_first_ts12:
                                txt_first_ts12 = data_ts12_from_line(line_txt)

                            _index_mark(state_conn, folder_tag, dedupe_key)
                            preloaded_keys.add(dedupe_key)
                            touched_files_per_folder[folder_tag].add(out_path)
                            inserted += 1
                            exported_any_for_message = True
                            continue

                        headers_for_write = file_headers_for_this_email or headers_for_row
                        row = {
                            "subject": subject,
                            "sender": sender_email or sender_name,
                            "received_time": received_time,
                            **{h: data_map.get(h, "") for h in headers_for_write},
                        }
                        _write_row_csv(out_path, headers_for_write, row, write_header_if_new=not os.path.exists(out_path))
                        _index_mark(state_conn, folder_tag, dedupe_key)
                        preloaded_keys.add(dedupe_key)
                        touched_files_per_folder[folder_tag].add(out_path)
                        inserted += 1
                        exported_any_for_message = True

                    if fmt == "txt" and out_path and txt_lines_written:
                        _log_export(folder_tag, path, out_path, lines=txt_lines_written, empty=False,
                                    data_ts12=txt_first_ts12, received_time=received_time)

                    # After writing all payload lines, create .vrf if requested (TXT + FTP only)
                    if fmt == "txt" and out_path and cfg.use_ftp_output and getattr(cfg, "ftp_make_vrf_files", False):
                        vrf_path = _ensure_vrf_for_txt(out_path)
                        touched_files_per_folder[folder_tag].add(vrf_path)

                except Exception as e:
                    reason = "write_error"
                    write_failed = True
                    if received_time and (earliest_failed is None or received_time < earliest_failed):
                        earliest_failed = received_time
                    skipped_total += 1
                    skip_counts[reason] = skip_counts.get(reason, 0) + 1
                    skip_sample.setdefault(reason, str(e))
                finally:
                    # Already-stored emails are marked too, so later runs skip them without
                    # reading the body again (a long lookback re-read them on every run)
                    if (exported_any_for_message or (already_stored and not write_failed)) and entry_id:
                        _mark_processed_id(state_conn, folder_tag, entry_id)
                        processed_ids.add(entry_id)

            # Release this folder's Outlook objects before moving on
            msg = None
            items = None
            folder = None

            if conn:
                conn.commit()

            # Only advance checkpoint if we’re going "to now" (no manual upper bound) and allowed
            if max_received_seen and update_ckpt and (dt_manual_to is None):
                ckpt = max_received_seen
                # Never move the checkpoint past an email that failed to write: it is retried next run
                if earliest_failed and earliest_failed < ckpt:
                    ckpt = earliest_failed
                    log(f"Checkpoint held at {ckpt} so the emails that failed to write are retried.")
                _set_checkpoint(state_conn, folder_tag, ckpt)
            if update_ckpt and target_now:
                _set_output_target(state_conn, folder_tag, target_now)

            state_conn.commit()

            summary = f"Inserted {inserted}, skipped {skipped_total}"
            if skip_counts:
                parts = [f"{k}: {v}" for k, v in skip_counts.items()]
                summary += " (" + ", ".join(parts) + ")"
            log(summary + f" → {table if cursor is not None else fmt.upper()}")

            for reason, example in (skip_sample or {}).items():
                log(f"• skipped[{reason}] example: {example}")

            results[" > ".join(path)] = {"inserted": inserted, "skipped": skipped_total}

            # ── FTP upload for this folder (if enabled) ──
            if fmt in ("csv", "txt") and cfg.use_ftp_output and ftp_session and touched_files_per_folder[folder_tag]:
                for local_path in sorted(touched_files_per_folder[folder_tag]):
                    ftp_result = "ok"
                    try:
                        ftp_session.upload(local_path, os.path.basename(local_path))
                        if cfg.ftp_delete_local_after_upload or (cfg.use_ftp_output and not cfg.use_local_output):
                            try:
                                os.remove(local_path)
                            except Exception:
                                pass
                    except Exception as e:
                        ftp_result = "failed"
                        log(f"FTP upload failed for '{local_path}': {e}")
                    ids = export_rows.pop(local_path, None)
                    if ids:
                        try:
                            state_conn.executemany("UPDATE export_log SET ftp=? WHERE id=?",
                                                   [(ftp_result, i) for i in ids])
                        except Exception:
                            pass
                try:
                    state_conn.commit()
                except Exception:
                    pass

        return results

    finally:
        # Close DB/state
        if conn:
            conn.close()
        if state_conn:
            state_conn.close()
        # Close FTP
        if fmt in ("csv", "txt") and ftp_session:
            ftp_session.close()
        # Cleanup temp dir if we created one and didn't keep files
        if temp_dir_for_run and os.path.isdir(temp_dir_for_run):
            try:
                shutil.rmtree(temp_dir_for_run, ignore_errors=True)
            except Exception:
                pass


# =====================================================================
# Header-mapping dialog support (Dec 2026)
#   - preview_message_output(): what the parser would write for ONE email,
#     built with the same helpers as the run loop above.
#   - list_recent_senders() / fetch_recent_messages(): read-only access to the
#     newest emails of the parser's source, for the mapping dialog.
# =====================================================================

LOOKUP_DEFAULTS: Dict[str, Any] = {
    "S": {"columns": [], "prefix": "F5"},
    "D": {"columns": [], "label_map": {}, "prefix": "F5"},
}


def lookup_bundle_from_entry(entry: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Normalise one sender entry (as stored in the lookup JSON) into the bundle the parser uses."""
    defaults = {"S": dict(LOOKUP_DEFAULTS["S"]), "D": dict(LOOKUP_DEFAULTS["D"], label_map={})}
    return _normalize_lookup_payload(entry or {}, defaults)


def preview_message_output(
    cfg: EmailParserConfig,
    *,
    subject: str,
    sender: str,
    received_time: str,
    body: str,
    lookup: Dict[str, Any],
    folder_path: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Return what one run would write for this email (nothing is written).

    Keys: format, ext, file_name, table, payloads [(tag, tokens)], rows
    [{tag, tokens, headers, out_headers, data_map, line}], content (text),
    name_tokens {token: value}, transmit_ts12, body.
    """
    normalize_time_shifts_inplace(cfg)
    fmt = (cfg.output_format or "db").lower()
    ext = ".csv" if fmt == "csv" else ".txt" if fmt == "txt" else ""
    name_pattern, gran = folder_output(cfg, folder_path or [])
    path = list(folder_path or [])
    if path and path[0].strip().lower() == (cfg.mailbox or DEFAULT_MAILBOX).strip().lower():
        path = path[1:]
    folder_tag = _table_name_from_path(path) if path else "PREVIEW"
    missing = cfg.missing_value

    tx_iso, tx_ts12 = extract_transmit_time_from_body(body)
    tx_tokens = _transmit_tokens(tx_iso, tx_ts12)
    body, payloads = _payloads_from_body(body)

    res: Dict[str, Any] = {
        "format": fmt, "ext": ext, "file_name": "", "table": folder_tag,
        "payloads": payloads, "rows": [], "content": "", "name_tokens": {},
        "transmit_ts12": tx_ts12, "body": body,
    }

    first_extra: Optional[Dict[str, Any]] = None
    first_dt = ""
    for tag, toks in payloads:
        if tag == "S":
            headers, data_map, _disp, payload_dt = _build_row_for_S(toks, lookup, missing)
        else:
            headers, data_map, _disp, payload_dt = _build_row_for_D(toks, lookup, missing)
        if first_extra is None:
            first_extra = dict(data_map)
            first_dt = payload_dt or ""
            s_prefix = (lookup.get("S") or {}).get("prefix", "")
            d_prefix = (lookup.get("D") or {}).get("prefix", "")
            first_extra.setdefault("prefix", s_prefix if tag == "S" else d_prefix)
            first_extra.setdefault("s_prefix", s_prefix)
            first_extra.setdefault("d_prefix", d_prefix)
            first_extra.update(tx_tokens)
        line = ""
        if fmt == "txt":
            line = _compose_txt_payload_line(tag, toks, lookup, missing, cfg=cfg,
                                             received_time=received_time, transmit_ts12=tx_ts12)
        res["rows"].append({
            "tag": tag, "tokens": toks, "headers": headers,
            "out_headers": _output_headers(headers, tag, lookup),
            "data_map": data_map, "line": line,
        })

    if payloads:
        pdt_for_name = first_dt
        if fmt == "txt" and lookup_uses_received_last10(lookup):
            pdt_for_name = received_prev10_ts12_from_received_time(received_time)
        extra = make_filename_extra_tokens(received_time, first_extra or {})
    else:
        pdt_for_name = ""
        if fmt == "txt" and lookup_uses_received_last10(lookup):
            pdt_for_name = received_prev10_ts12_from_received_time(received_time)
        extra = make_filename_extra_tokens(received_time, tx_tokens)

    if fmt in ("csv", "txt"):
        res["file_name"] = _compose_out_name(
            cfg, gran=gran, ext=ext, received_time=received_time, sender=sender,
            folder_tag=folder_tag, pdt_for_name=pdt_for_name, extra_tokens=extra, pattern=name_pattern,
        )

    # Value of every token this email offers, for the "Insert token" menu
    names = ["payload_datetime", "date", "time", "datetime", "sender", "folder"] + \
            [k for k in extra.keys() if k not in ("payload_date_time",)]
    def _tok(pattern: str) -> str:
        return compose_filename_tokens(
            pattern, granularity=gran, received_time=received_time,
            sender_slug=_sanitize_slug(sender), folder_slug=_sanitize_slug(folder_tag),
            payload_date_time_ts12=pdt_for_name, ext="", extra_tokens=extra,
        )

    # "X" alone shows the suffix added for granularity=email when no time token is used
    try:
        auto_suffix = _tok("X")[1:]
    except Exception:
        auto_suffix = ""
    seen: set = set()
    for k in names:
        kl = k.lower()
        if kl in seen:
            continue
        seen.add(kl)
        try:
            v = _tok(f"X({k})")[1:]
            if auto_suffix and v.endswith(auto_suffix):
                v = v[: len(v) - len(auto_suffix)]
            v = v.strip("_")
        except Exception:
            v = ""
        res["name_tokens"][k] = v

    # File content as it would be written
    if fmt == "txt":
        if payloads:
            res["content"] = "\n".join(r["line"] for r in res["rows"])
        else:
            res["content"] = f"#S,{_empty_email_ts12(lookup, cfg, received_time, tx_ts12)},EMPTY,**"
    elif fmt == "csv":
        import io
        buf = io.StringIO()
        if res["rows"]:
            hdrs = res["rows"][0]["out_headers"]
            w = csv.writer(buf, lineterminator="\n")
            w.writerow(["subject", "sender", "received_time"] + hdrs)
            for r in res["rows"]:
                w.writerow([subject, sender, received_time] + [r["data_map"].get(h, "") for h in hdrs])
        res["content"] = buf.getvalue().rstrip("\n")
    else:
        lines = []
        for r in res["rows"]:
            cols = ["subject", "sender", "received_time"] + r["out_headers"]
            vals = [subject, sender, received_time] + [r["data_map"].get(h, missing) for h in r["out_headers"]]
            width = max(len(c) for c in cols)
            lines.append("\n".join(f"{c.ljust(width)} = {v}" for c, v in zip(cols, vals)))
        res["content"] = ("\n\n").join(lines)
    return res


def _source_kind(cfg: EmailParserConfig) -> str:
    if getattr(cfg, "webhook_enabled", False):
        return "webhook"
    if getattr(cfg, "bdc_backup_enabled", False):
        return "bdc"
    if getattr(cfg, "csv_source_enabled", False):
        return "csv"
    if (getattr(cfg, "source_type", "outlook") or "outlook").lower() == "imap":
        return "imap"
    return "outlook"


def _file_source_records(cfg: EmailParserConfig) -> List[Dict[str, Any]]:
    kind = _source_kind(cfg)
    if kind == "webhook":
        recs = _webhook_iter_messages(cfg, "WEBHOOK", None, None)
        folder = ["WEBHOOK"]
    elif kind == "bdc":
        recs = _bdc_backup_iter_messages(cfg, "BDC_BACKUP", None, None)
        folder = ["BDC_BACKUP"]
    else:
        recs = _csv_source_iter_messages(cfg, "CSV_SOURCE", None, None)
        folder = ["CSV_SOURCE"]
    out = [{
        "subject": r.subject or "", "sender": r.sender or "", "received_time": r.received_time or "",
        "body": r.body or "", "folder_path": folder,
    } for r in recs]
    out.sort(key=lambda d: d["received_time"], reverse=True)
    return out


def _outlook_scan(cfg: EmailParserConfig, *, sender: str, per_folder_scan: int,
                  max_results: int, with_body: bool) -> List[Dict[str, Any]]:
    from utils.Email_parser.email_parser_outlook import outlook_is_running
    if not outlook_is_running():
        raise RuntimeError("Outlook is not open on this PC. Open Outlook, let it finish loading, then try again.")
    want = (sender or "").strip().lower()
    out: List[Dict[str, Any]] = []
    with outlook_com_session():
        mailbox = folder = items = it = None
        try:
            mailbox = resolve_mailbox(cfg.mailbox or DEFAULT_MAILBOX)
            for raw_path in (cfg.folder_paths or []):
                path = list(raw_path or [])
                if path and path[0].strip().lower() == (cfg.mailbox or DEFAULT_MAILBOX).strip().lower():
                    path = path[1:]
                try:
                    folder = resolve_folder_path(mailbox, path)
                    items = folder.Items
                    items.Sort("[ReceivedTime]", True)
                    n = min(int(items.Count), per_folder_scan)
                except Exception:
                    folder = items = None
                    continue
                found = 0
                for i in range(1, n + 1):
                    try:
                        it = items.Item(i)
                        s_email = _get_sender_email(it)
                        if want and s_email.strip().lower() != want:
                            continue
                        rec = {
                            "subject": getattr(it, "Subject", "") or "",
                            "sender": s_email,
                            "received_time": it.ReceivedTime.strftime("%Y-%m-%d %H:%M:%S"),
                            "body": (getattr(it, "Body", "") or "") if with_body else "",
                            "folder_path": path,
                        }
                    except Exception:
                        continue
                    finally:
                        it = None
                    out.append(rec)
                    found += 1
                    if want and found >= max_results:
                        break
                items = None
                folder = None
        finally:
            it = items = folder = mailbox = None
    out.sort(key=lambda d: d["received_time"], reverse=True)
    return out


def list_recent_senders(cfg: EmailParserConfig, per_folder_scan: int = 40) -> List[Dict[str, Any]]:
    """Senders seen in the newest emails of the parser's source (read-only).
    Returns [{sender, count, latest, folders}] newest first."""
    kind = _source_kind(cfg)
    if kind == "imap":
        raise RuntimeError("Reading samples is not available for IMAP sources; paste a sample instead.")
    if kind == "outlook":
        msgs = _outlook_scan(cfg, sender="", per_folder_scan=per_folder_scan, max_results=0, with_body=False)
    else:
        msgs = _file_source_records(cfg)
    by: Dict[str, Dict[str, Any]] = {}
    for m in msgs:
        key = (m["sender"] or "").strip()
        if not key:
            continue
        d = by.setdefault(key.lower(), {"sender": key, "count": 0, "latest": "", "folders": []})
        d["count"] += 1
        if m["received_time"] > d["latest"]:
            d["latest"] = m["received_time"]
        fp = " > ".join(m.get("folder_path") or [])
        if fp and fp not in d["folders"]:
            d["folders"].append(fp)
    return sorted(by.values(), key=lambda d: d["latest"], reverse=True)


def folder_key(cfg: EmailParserConfig, path: Sequence[str]) -> str:
    """'Inbox > Ecowende > L9' for a configured folder path (mailbox prefix removed)."""
    p = list(path or [])
    if p and p[0].strip().lower() == (cfg.mailbox or DEFAULT_MAILBOX).strip().lower():
        p = p[1:]
    return " > ".join(p)


def list_senders_by_folder(cfg: EmailParserConfig, per_folder_scan: int = 40) -> Dict[str, List[Dict[str, Any]]]:
    """{folder key: [{sender, count, latest}] newest first} for each folder of the parser (read-only)."""
    kind = _source_kind(cfg)
    if kind == "imap":
        raise RuntimeError("Reading samples is not available for IMAP sources; paste a sample instead.")
    if kind == "outlook":
        msgs = _outlook_scan(cfg, sender="", per_folder_scan=per_folder_scan, max_results=0, with_body=False)
    else:
        msgs = _file_source_records(cfg)
    out: Dict[str, Dict[str, Dict[str, Any]]] = {folder_key(cfg, p): {} for p in (cfg.folder_paths or [])}
    for m in msgs:
        s = (m["sender"] or "").strip()
        if not s:
            continue
        fk = " > ".join(m.get("folder_path") or [])
        d = out.setdefault(fk, {}).setdefault(s.lower(), {"sender": s, "count": 0, "latest": ""})
        d["count"] += 1
        d["latest"] = max(d["latest"], m["received_time"])
    return {fk: sorted(v.values(), key=lambda d: d["latest"], reverse=True) for fk, v in out.items()}


def fetch_recent_messages(cfg: EmailParserConfig, sender: str, max_results: int = 10,
                          per_folder_scan: int = 300) -> List[Dict[str, Any]]:
    """Newest emails (with body) from *sender* in the parser's source, newest first (read-only)."""
    kind = _source_kind(cfg)
    if kind == "imap":
        raise RuntimeError("Reading samples is not available for IMAP sources; paste a sample instead.")
    if kind == "outlook":
        msgs = _outlook_scan(cfg, sender=sender, per_folder_scan=per_folder_scan,
                             max_results=max_results, with_body=True)
    else:
        want = (sender or "").strip().lower()
        msgs = [m for m in _file_source_records(cfg) if not want or m["sender"].strip().lower() == want]
    return msgs[:max_results]

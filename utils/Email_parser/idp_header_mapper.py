# utils/Email_parser/idp_header_mapper.py
"""
IDP Header Mapper
-----------------
Scans CSV source folders and/or reads IDP instrument-config JSON files to build
a header mapping table (original long column name → short reusable name).

The mapping table is saved / loaded as JSON so it can be re-applied across runs.
"""
from __future__ import annotations

import csv
import json
import os
import re
from datetime import datetime
from typing import Dict, List, Optional

# ---------------------------------------------------------------------------
# Known IDP parameter abbreviations (base field name → short code)
# ---------------------------------------------------------------------------
_PARAM_SHORT: Dict[str, str] = {
    "hws": "ws",
    "hwd": "wd",
    "horizontalwindspeed": "ws",
    "horizontalwinddirection": "wd",
    "sigwaveheight": "swh",
    "significantwaveheight": "swh",
    "peakperiod": "tp",
    "meanperiod": "tm",
    "maxwaveheight": "mwh",
    "wavedirection": "wdir",
    "spreadingfactor": "sprd",
    "currentspeed": "cs",
    "currentdirection": "cd",
    "temperature": "temp",
    "pressure": "pres",
    "humidity": "rh",
    "relativehumidity": "rh",
    "salinity": "sal",
    "conductivity": "cond",
    "depth": "dep",
    "latitude": "lat",
    "longitude": "lon",
    "heading": "hdg",
    "pitch": "pit",
    "roll": "rol",
    "speed": "spd",
    "direction": "dir",
    "voltage": "volt",
    "battery": "bat",
    "precipitation": "prec",
    "turbidity": "turb",
    "dissolvedoxygen": "do",
    "chlorophyll": "chl",
    "turbulenceintensity": "ti",
    "airtemperature": "atemp",
    "watertemperature": "wtemp",
    "seatemperature": "sstemp",
    "windspeed": "ws",
    "winddirection": "wd",
    "timestamp": "ts",
    "log_no": "log",
    "c_s": "cs",
    "source": "src",
    "date": "date",
    "time": "time",
}

# Stat suffix mapping: IDP long → short
_STAT_SHORT: Dict[str, str] = {
    "_avg": "_av",
    "_max": "_mx",
    "_min": "_mn",
    "_sd": "_sd",
    "_std": "_sd",
    "_mean": "_av",
    "_count": "_n",
}

# Instrument type tokens in column names → abbreviations
_INST_SHORT: Dict[str, str] = {
    "airmar": "air",
    "vaisala": "vai",
    "dgps": "gps",
    "zx300": "zx",
    "zx": "zx",
    "wls70": "wls",
    "wls": "wls",
    "dwr4": "dwr",
    "dwr3": "dwr",
    "dwrg": "dwrg",
    "dwr": "dwr",
    "aquanode": "aqn",
    "rbrduo": "ctd",
    "aquadopp": "adp",
    "sig500": "sig",
    "sig250": "sig",
    "echorange": "dep",
}

# Regex patterns for height/bin extraction from IDP column names
_HEIGHT_RE = re.compile(r"_(\d+)m(?:_|$)", re.IGNORECASE)
_BIN_RE = re.compile(r"_bin(\d+)(?:_|$)", re.IGNORECASE)
_DEPTH_RE = re.compile(r"_(-?\d+)m(?:_|$)", re.IGNORECASE)


def _auto_shorten(name: str) -> str:
    """
    Auto-generate a concise short name from an IDP CSV column header.

    Strategy:
      1. Strip known stat suffix (_avg, _max, _min, _sd).
      2. Extract height (e.g. _38m_) or bin (e.g. _bin3_) token.
      3. Match known IDP parameter names → abbreviation.
      4. Build: {param_abbrev}_{height|bin}_{stat_abbrev}
      5. Fallback: take first 3 words truncated to 4 chars each.
    """
    n = name.strip()

    # --- 1. Stat suffix ---
    stat_sfx = ""
    for long_s, short_s in _STAT_SHORT.items():
        if n.lower().endswith(long_s):
            stat_sfx = short_s.lstrip("_")
            n = n[: -len(long_s)]
            break

    low = n.lower()

    # --- 2. Height / bin token ---
    loc_token = ""
    m = _HEIGHT_RE.search(low)
    if m:
        loc_token = m.group(1)
    else:
        m = _BIN_RE.search(low)
        if m:
            loc_token = f"b{m.group(1)}"

    # --- 3. Match known parameter ---
    param_abbrev = ""
    best_pos = len(n) + 1
    for param, abbrev in _PARAM_SHORT.items():
        idx = low.find(param)
        if idx >= 0 and idx < best_pos:
            best_pos = idx
            param_abbrev = abbrev

    # --- 4. Build short name ---
    parts = []
    if param_abbrev:
        parts.append(param_abbrev)
    else:
        # Fallback: split on _ and take first word truncated
        tokens = [t for t in re.split(r"[_\-\s]+", n) if t and not t.isdigit()]
        parts = [t[:5].lower() for t in tokens[:2]]

    if loc_token:
        parts.append(loc_token)
    if stat_sfx:
        parts.append(stat_sfx)

    result = "_".join(parts) if parts else n[:12].lower()

    # Cap at 20 chars
    return result[:20]


class IDPHeaderMapper:
    """
    Builds, edits, saves, and reloads a header mapping table for IDP CSV files.

    Mapping JSON on disk:
    {
      "generated":     "ISO-datetime",
      "source_folder": "/path/to/csvs",
      "idp_config":    "/path/to/idp-config.json",
      "timestamp_col": "timestamp",
      "mappings":  { "original_long_name": "short_name", ... },
      "disabled":  ["col_to_skip", ...]
    }
    """

    def __init__(self) -> None:
        self.mappings: Dict[str, str] = {}
        self.disabled: List[str] = []
        self.timestamp_col: str = "timestamp"
        self.source_folder: str = ""
        self.idp_config_path: str = ""
        self.idp_config: Optional[dict] = None
        # Per-file header info populated by scan_csv_folder
        self.all_headers: List[str] = []
        self.file_info: Dict[str, List[str]] = {}  # fname → [header, ...]
        self.total_file_count: int = 0             # total .csv files in folder (fast count)

    # ------------------------------------------------------------------
    # IDP config
    # ------------------------------------------------------------------
    def load_idp_config(self, path: str) -> bool:
        """Load an IDP instrument-config JSON. Returns True on success."""
        try:
            with open(path, "r", encoding="utf-8") as fh:
                self.idp_config = json.load(fh)
            self.idp_config_path = path
            return True
        except Exception:
            return False

    def get_idp_metadata(self) -> Dict[str, str]:
        """Return a dict of human-readable project metadata from the loaded IDP config."""
        if not self.idp_config:
            return {}
        info = self.idp_config.get("PROJECT_INFO", {})
        sensor = self.idp_config.get("SENSOR_INFO", {})
        instruments: List[str] = []
        avg_times: List[int] = []
        for sdata in sensor.values():
            for t in sdata.get("instrument_type", []):
                instruments.append(str(t))
            for t in sdata.get("averaging_time", []):
                try:
                    avg_times.append(int(t))
                except Exception:
                    pass
        gran = ""
        if avg_times:
            unique = sorted(set(avg_times))
            gran = "/".join(f"{t}min" for t in unique)
        return {
            "project_name": info.get("project_name", ""),
            "buoy_id": str(info.get("buoy_id", "")),
            "buoy_type": info.get("buoy_type", ""),
            "instruments": ", ".join(dict.fromkeys(instruments)),
            "granularity": gran,
        }

    # ------------------------------------------------------------------
    # CSV scanning
    # ------------------------------------------------------------------
    def scan_csv_folder(
        self,
        folder: str,
        timestamp_col: str = "timestamp",
        max_sample_files: int = 5,
    ) -> List[str]:
        """
        Discover column headers from a CSV source folder WITHOUT reading every file.

        Only the header row of up to *max_sample_files* files is read — so even a
        folder with 10 000 files returns instantly.  self.total_file_count holds the
        full count of .csv files found (via a directory listing only).

        Returns sorted list of data headers (timestamp column excluded).
        Also populates self.file_info (sampled files only) and self.all_headers.
        """
        self.source_folder = folder
        self.timestamp_col = timestamp_col
        self.file_info = {}
        self.total_file_count = 0
        header_set: set = set()

        if not folder or not os.path.isdir(folder):
            return []

        all_csv = sorted(f for f in os.listdir(folder) if f.lower().endswith(".csv"))
        self.total_file_count = len(all_csv)

        for fname in all_csv[:max_sample_files]:
            fpath = os.path.join(folder, fname)
            try:
                with open(fpath, "r", encoding="utf-8", errors="replace", newline="") as fh:
                    reader = csv.reader(fh)
                    raw_headers = next(reader, [])
                headers = [h.strip() for h in raw_headers if h.strip()]
                file_hdrs = [h for h in headers if h != timestamp_col]
                self.file_info[fname] = file_hdrs
                header_set.update(file_hdrs)
            except Exception:
                continue

        self.all_headers = sorted(header_set)
        return self.all_headers

    def read_preview_rows(
        self,
        folder: str,
        fname: str,
        n_rows: int = 10,
    ) -> tuple:
        """
        Read up to *n_rows* data rows from *fname* inside *folder*.

        Returns (headers_list, rows_list_of_dicts) with the timestamp column
        kept first.  Does NOT apply any mapping — caller applies mapping for display.
        """
        fpath = os.path.join(folder, fname)
        try:
            with open(fpath, "r", encoding="utf-8", errors="replace", newline="") as fh:
                reader = csv.DictReader(fh)
                rows = []
                for i, row in enumerate(reader):
                    if i >= n_rows:
                        break
                    rows.append({k.strip(): v for k, v in row.items() if k})
            headers = list(rows[0].keys()) if rows else []
            return headers, rows
        except Exception:
            return [], []

    # ------------------------------------------------------------------
    # Mapping generation
    # ------------------------------------------------------------------
    def build_mapping(
        self, existing: Optional[Dict[str, str]] = None, overwrite: bool = False
    ) -> Dict[str, str]:
        """
        Auto-generate short names for all headers in self.all_headers.

        existing  – pre-existing mapping entries to preserve (unless overwrite=True).
        overwrite – if True, regenerate even headers that already have a mapping.
        """
        if existing and not overwrite:
            self.mappings = dict(existing)

        # Build reverse index to detect collisions
        used_short: Dict[str, str] = {v: k for k, v in self.mappings.items()}

        for header in self.all_headers:
            if not overwrite and header in self.mappings:
                continue
            short = _auto_shorten(header)
            # Resolve collisions by appending a counter
            base = short
            counter = 2
            while short in used_short and used_short[short] != header:
                short = f"{base[:17]}_{counter}"
                counter += 1
            self.mappings[header] = short
            used_short[short] = header

        return self.mappings

    # ------------------------------------------------------------------
    # Runtime usage
    # ------------------------------------------------------------------
    def get_short(self, original: str) -> Optional[str]:
        """
        Return the short name for *original*, or None if the column is disabled.
        Falls back to the original name if no mapping exists.
        """
        if original in self.disabled:
            return None
        return self.mappings.get(original, original)

    def apply_to_row(self, row: Dict[str, str]) -> Dict[str, str]:
        """Rename keys in a CSV row dict using the mapping; drop disabled columns."""
        result: Dict[str, str] = {}
        for orig, val in row.items():
            if orig in self.disabled:
                continue
            short = self.mappings.get(orig, orig)
            result[short] = val
        return result

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def save_mapping(self, path: str) -> bool:
        """Write the mapping table to a JSON file. Returns True on success."""
        try:
            data = {
                "generated": datetime.utcnow().isoformat(timespec="seconds"),
                "source_folder": self.source_folder,
                "idp_config": self.idp_config_path,
                "timestamp_col": self.timestamp_col,
                "mappings": self.mappings,
                "disabled": self.disabled,
            }
            parent = os.path.dirname(os.path.abspath(path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            return True
        except Exception:
            return False

    def load_mapping(self, path: str) -> bool:
        """Load a previously saved mapping JSON. Returns True on success."""
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            self.mappings = data.get("mappings", {})
            self.disabled = list(data.get("disabled", []))
            self.timestamp_col = data.get("timestamp_col", "timestamp")
            self.source_folder = data.get("source_folder", "")
            self.idp_config_path = data.get("idp_config", "")
            return True
        except Exception:
            return False

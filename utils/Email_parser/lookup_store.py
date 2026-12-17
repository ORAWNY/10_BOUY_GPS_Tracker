"""
utils/Email_parser/lookup_store.py
==================================
Read and save per-sender header mappings in a lookup JSON.

A lookup can be:
  * one file with {"senders": {"<sender>": {"formats": {"S": {...}, "D": {...}}}}}
  * a folder of per-sender files "<sender>.json" holding that same entry.

The header-mapping dialog edits one sender's entry and saves it back here; the
parser reads the same file on every run, so the saved file is always the
latest mapping. Saving keeps everything else in the file (other senders,
_meta, unknown keys) and writes a "<file>.bak" copy of the previous version.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
from typing import Any, Dict, List, Optional, Tuple


class LookupFileError(ValueError):
    pass


def _is_sender_blob(blob: Any) -> bool:
    return isinstance(blob, dict) and isinstance(blob.get("senders", {}), dict) and "senders" in blob


def read_lookup_file(path: str) -> Dict[str, Any]:
    """Return the JSON in *path*; a missing or empty file gives an empty sender lookup."""
    if not path or not os.path.isfile(path) or os.path.getsize(path) == 0:
        return {"senders": {}}
    with open(path, "r", encoding="utf-8") as f:
        blob = json.load(f)
    if not _is_sender_blob(blob):
        raise LookupFileError(
            f"'{os.path.basename(path)}' is not a sender lookup file (it has no \"senders\" section). "
            "Choose another file, or save the mapping as a new lookup file."
        )
    return blob


def list_senders(path: str) -> List[str]:
    """Sender keys configured in a lookup file or folder."""
    if not path:
        return []
    if os.path.isdir(path):
        return sorted(os.path.splitext(n)[0] for n in os.listdir(path) if n.lower().endswith(".json"))
    try:
        return sorted((read_lookup_file(path).get("senders") or {}).keys())
    except Exception:
        return []


def _find_key(senders: Dict[str, Any], sender: str) -> Optional[str]:
    if sender in senders:
        return sender
    low = (sender or "").strip().lower()
    for k in senders:
        if (k or "").strip().lower() == low:
            return k
    return None


def get_sender_entry(path: str, sender: str) -> Optional[Dict[str, Any]]:
    """The stored entry for *sender* (deep copy), or None when the sender is not mapped yet."""
    if not path or not sender:
        return None
    if os.path.isdir(path):
        cand = os.path.join(path, f"{sender}.json")
        if not os.path.isfile(cand):
            return None
        with open(cand, "r", encoding="utf-8") as f:
            return copy.deepcopy(json.load(f))
    senders = read_lookup_file(path).get("senders") or {}
    key = _find_key(senders, sender)
    return copy.deepcopy(senders[key]) if key is not None else None


def _atomic_write_json(path: str, data: Any) -> Optional[str]:
    """Write *data* to *path* via a temp file; keep the previous file as <path>.bak."""
    folder = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(folder, exist_ok=True)
    backup = None
    if os.path.isfile(path):
        backup = path + ".bak"
        shutil.copy2(path, backup)
    fd, tmp = tempfile.mkstemp(prefix=".lookup_", suffix=".json", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return backup


def save_sender_entry(path: str, sender: str, entry: Dict[str, Any]) -> Tuple[str, Optional[str]]:
    """Save *entry* for *sender*. Returns (file written, backup path or None)."""
    if not sender:
        raise LookupFileError("No sender selected.")
    if not path:
        raise LookupFileError("No lookup file chosen.")
    if os.path.isdir(path):
        target = os.path.join(path, f"{sender}.json")
        return target, _atomic_write_json(target, entry)
    blob = read_lookup_file(path)
    senders = blob.setdefault("senders", {})
    key = _find_key(senders, sender) or sender
    senders[key] = entry
    return path, _atomic_write_json(path, blob)

"""
utils/Email_parser/email_parser_outlook.py
==========================================
Outlook / MAPI access helpers.

Wraps win32com so callers never import it directly.  Gracefully raises
RuntimeError when pywin32 is not installed.

Previously inlined in email_parser_core.py.
"""
from __future__ import annotations

import gc
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from typing import List

try:
    import win32com.client  # type: ignore
    import pythoncom  # type: ignore
except Exception:
    win32com = None  # type: ignore
    pythoncom = None  # type: ignore


# ---------------------------------------------------------------------------
# COM lifetime
#
# The parser runs on a QThreadPool worker thread. Two problems came from how
# Outlook was reached before (Dec 2026):
#   1. Dispatch("Outlook.Application") with Outlook closed starts a hidden
#      Outlook that exits again when the run's references are dropped, so every
#      run (every 3-5 min) started a NEW Outlook process. Each Outlook process
#      writes its own trace file to %TEMP%\Outlook Logging (~15 MB each,
#      288/day = ~4 GB/day seen on one PC).
#   2. COM was never initialised/uninitialised on the worker thread and item
#      references were left to the garbage collector, so MAPI objects could
#      pile up inside Outlook until it reports
#      "Outlook has exhausted all shared resources".
# Fix: attach to the running Outlook (start it once as a normal, persistent
# process if needed) and wrap each run in outlook_com_session(), which
# initialises COM and releases every reference at the end of the run.
# ---------------------------------------------------------------------------

_tls = threading.local()


def _outlook_process_running() -> bool:
    if not sys.platform.startswith("win"):
        return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq OUTLOOK.EXE", "/NH"],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout or ""
        return "outlook.exe" in out.lower()
    except Exception:
        return False


def start_outlook_process() -> None:
    """Start Outlook as a normal (persistent) process, minimised."""
    try:
        subprocess.Popen(
            ["cmd", "/c", "start", "", "/min", "outlook.exe", "/recycle"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        try:
            os.startfile("outlook")  # type: ignore[attr-defined]
        except Exception:
            pass


def _get_application(start_timeout_s: float = 120.0):
    """Return Outlook.Application, attached to the RUNNING Outlook.

    If Outlook is not running it is started once as a normal process (so it
    stays open between parser runs) and we wait until it has registered
    itself, instead of letting COM start a hidden, short-lived Outlook.
    Dispatch() then attaches to that running instance (Outlook is single
    instance) and gives a properly bound object.
    """
    if win32com is None:
        raise RuntimeError("pywin32 is not available. Install 'pywin32' to use the Outlook parser.")

    def _registered() -> bool:
        try:
            win32com.client.GetActiveObject("Outlook.Application")
            return True
        except Exception:
            return False

    if not _registered():
        if not _outlook_process_running():
            start_outlook_process()
        deadline = time.time() + start_timeout_s
        while time.time() < deadline and not _registered():
            time.sleep(2.0)
        if not _registered():
            raise RuntimeError(
                "Microsoft Outlook did not start within "
                f"{int(start_timeout_s)} s (MAPI). Check that Outlook opens normally on this PC."
            )
    return win32com.client.Dispatch("Outlook.Application")


def outlook_is_running() -> bool:
    """True when an Outlook instance is registered with COM (never starts one)."""
    if win32com is None:
        return False
    _ensure_com_initialised()
    try:
        win32com.client.GetActiveObject("Outlook.Application")
        return True
    except Exception:
        return False


def _ensure_com_initialised() -> None:
    if pythoncom is None:
        return
    if not getattr(_tls, "com_init", False):
        pythoncom.CoInitialize()
        _tls.com_init = True


@contextmanager
def outlook_com_session():
    """Initialise COM for this thread for one parser run and release everything after.

    Callers must drop their own references (set them to None) before the block
    exits; this then collects leftovers and uninitialises COM on the thread.
    """
    owned = False
    if pythoncom is not None and not getattr(_tls, "com_init", False):
        pythoncom.CoInitialize()
        _tls.com_init = True
        owned = True
    try:
        yield
    finally:
        _tls.namespace = None
        gc.collect()
        if owned and pythoncom is not None:
            _tls.com_init = False
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


def _get_namespace():
    _ensure_com_initialised()
    ns = getattr(_tls, "namespace", None)
    if ns is not None:
        return ns
    last_err = None
    for _ in range(10):  # Outlook can refuse calls for a few seconds while it finishes starting
        try:
            ns = _get_application().GetNamespace("MAPI")
            _tls.namespace = ns
            return ns
        except Exception as e:
            last_err = e
            time.sleep(3.0)
    raise RuntimeError(f"Microsoft Outlook MAPI namespace unavailable: {last_err}")


def quit_outlook_gracefully(wait_s: float = 30.0) -> bool:
    """Ask a running Outlook to close (so it can release resources and flush its
    store) and wait for the process to exit. Returns True if it exited."""
    if win32com is None:
        return not _outlook_process_running()
    owned = False
    try:
        if pythoncom is not None:
            pythoncom.CoInitialize()
            owned = True
        try:
            app = win32com.client.GetActiveObject("Outlook.Application")
            app.Quit()
            app = None
        except Exception:
            pass
    finally:
        gc.collect()
        if owned:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if not _outlook_process_running():
            return True
        time.sleep(1.0)
    return False


def get_sender_email(msg) -> str:
    """Extract the SMTP sender address from an Outlook mail item; falls back to SenderName."""
    try:
        addr = getattr(msg, "SenderEmailAddress", "") or ""
        if addr:
            return addr.strip()
    except Exception:
        pass
    try:
        sender = getattr(msg, "Sender", None)
        if sender:
            ex_user = sender.GetExchangeUser()
            if ex_user:
                smtp = ex_user.PrimarySmtpAddress
                if smtp:
                    return smtp.strip()
    except Exception:
        pass
    try:
        return (getattr(msg, "SenderName", "") or "").strip()
    except Exception:
        return ""


def resolve_mailbox(mailbox_name: str):
    """Return the Outlook Folder object for *mailbox_name*, retrying up to ~3 s."""
    ns = _get_namespace()
    last_err = None
    for _ in range(6):
        try:
            return ns.Folders.Item(mailbox_name)
        except Exception as e:
            last_err = e
            time.sleep(0.5)
    raise RuntimeError(f"Mailbox '{mailbox_name}' not found or busy:\n{last_err}")


def _resolve_child(mailbox, parent, name: str):
    """Case-insensitive, Inbox-safe child folder resolution."""
    target = (name or "").strip()
    if not target:
        return parent
    try:
        if target.lower() == "inbox":
            return mailbox.GetDefaultFolder(6)
    except Exception:
        pass
    try:
        return parent.Folders[target]
    except Exception:
        try:
            for i in range(1, parent.Folders.Count + 1):
                f = parent.Folders.Item(i)
                if f.Name.strip().lower() == target.lower():
                    return f
        except Exception:
            pass
        raise


def resolve_folder_path(mailbox, path: List[str]):
    """Walk *path* segments from *mailbox* root and return the target folder."""
    f = mailbox
    for seg in path:
        f = _resolve_child(mailbox, f, seg)
    return f


def list_outlook_folder_paths(mailbox_name: str,
                              max_depth: int = 6,
                              max_count: int = 2000) -> List[List[str]]:
    """Return all folder paths under *mailbox_name* up to *max_depth* levels deep."""
    m = resolve_mailbox(mailbox_name)
    paths: List[List[str]] = []

    def walk(folder, prefix: List[str], depth: int):
        if depth > max_depth:
            return
        try:
            count = folder.Folders.Count
        except Exception:
            return
        for i in range(1, count + 1):
            if len(paths) >= max_count:
                return
            child = folder.Folders.Item(i)
            name  = (child.Name or "").strip()
            cur   = prefix + [name]
            paths.append(cur)
            walk(child, cur, depth + 1)

    walk(m, [], 0)
    return paths


# ---------------------------------------------------------------------------
# %TEMP%\Outlook Logging housekeeping
# ---------------------------------------------------------------------------
_last_log_cleanup = 0.0


def cleanup_outlook_logging(max_age_days: float = 2.0, min_interval_s: float = 3600.0) -> tuple[int, int]:
    """Delete Office trace files (*.etl) older than *max_age_days* from
    %TEMP%/Outlook Logging. Files still in use are skipped. Runs at most once
    per *min_interval_s*. Returns (files_removed, bytes_freed)."""
    global _last_log_cleanup
    now = time.time()
    if now - _last_log_cleanup < min_interval_s:
        return 0, 0
    _last_log_cleanup = now

    folder = os.path.join(os.environ.get("TEMP") or os.environ.get("TMP") or "", "Outlook Logging")
    if not os.path.isdir(folder):
        return 0, 0
    cutoff = now - max_age_days * 86400
    removed = freed = 0
    with os.scandir(folder) as it:
        for entry in it:
            try:
                if not entry.is_file(follow_symlinks=False) or not entry.name.lower().endswith(".etl"):
                    continue
                st = entry.stat(follow_symlinks=False)
                if st.st_mtime >= cutoff:
                    continue
                os.remove(entry.path)
                removed += 1
                freed += st.st_size
            except OSError:
                continue
    return removed, freed

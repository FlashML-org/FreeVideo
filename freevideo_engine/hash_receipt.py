"""A SHA-256 that is worked out once per file as it is, not on every request.

A user's LoRA (hundreds of MB) was hashed in full on each request that used it, to prove it is the file that was
inspected. The receipt keeps, per path, the size, modification time and file id the file had when it was hashed, and
its SHA-256; a file that still has them is not read again. A file that differs in any of them, or that was written a
moment ago (a clock tick shared with the write), is hashed as before, so the answer is the same bytes' answer. An
unreadable or unwritable receipt only means the file is hashed.
"""
import hashlib
import json
import time
from pathlib import Path

NAME = 'file-hash-receipts.json'
# More than one request can name (its text holds about 1500 LoRAs): with fewer, a longer list would push out its own
# first files each time and be hashed whole at every request.
KEEP = 2048
# A file modified this recently may share a filesystem clock tick with a later write: it is hashed, not receipted.
SETTLE_NS = 2 * 10**9


def _identity(path):
    status = path.stat()
    return dict(size=status.st_size, mtime_ns=status.st_mtime_ns, file_id=status.st_ino), status


def _file(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _ledger():
    from .paths import data_root
    return data_root() / NAME


def digest(path):
    """The file's SHA-256 (as media_request.digest gives it), from the receipt when the file is the one it describes."""
    path = Path(path)
    try:
        identity, status = _identity(path)
        key = str(path.resolve())
        ledger = _ledger()
        try:
            known = json.loads(ledger.read_text(encoding='utf-8')) if ledger.is_file() else {}
        except (OSError, ValueError):
            known = {}
        if not isinstance(known, dict):
            known = {}
        row = known.get(key)
        if isinstance(row, dict) and all(row.get(name) == value for name, value in identity.items()) and isinstance(row.get('sha256'), str):
            return row['sha256']
    except (OSError, ValueError, RuntimeError):
        return _file(path)
    value = _file(path)
    try:
        if _identity(path)[0] == identity and status.st_mtime_ns < time.time_ns() - SETTLE_NS:
            from .monitoring import save
            known.pop(key, None)
            known[key] = dict(identity, sha256=value)
            while len(known) > KEEP:
                known.pop(next(iter(known)))
            save(ledger, known)
    except (OSError, ValueError, RuntimeError):
        pass    # without a receipt it is only hashed again next time
    return value

"""Chat images in the retained input assets directory, with server-owned filenames."""
import filecmp
import json
import os
from pathlib import Path
import re
import threading
import uuid

from .. import private_store, shared_file
from . import media, schema

FOLDER = 'freevideo/agent/assets'
_LOCK = threading.RLock()
_LOOKED = {}      # what each stored picture was found to be: path -> (size, time written, info). They are large to decode, and many


def path(input_root, name):
    if not isinstance(name, str) or not re.fullmatch(schema.CHAT_ATTACHMENT_NAME['pattern'], name):
        raise ValueError('Invalid attachment name')
    root = Path(input_root).resolve()
    target = root / FOLDER / name
    # Reject links, including links to another location inside the input directory.
    for part in (target, *target.parents):
        if part == root:
            break
        if part.is_symlink():
            raise ValueError('Attachment paths cannot contain links')
    if target.resolve() != target:
        raise ValueError('Attachment leaves assets')
    return target


def _metadata(target):
    result = target.with_name('.' + target.name + '.json')
    if result.is_symlink():
        raise ValueError('Invalid attachment metadata')
    return result


def publish(input_root, temporary, name, original_name, info=None):
    """Publish decoded bytes atomically; the first filename for identical content wins. info: what decoding them told."""
    with _LOCK, private_store.LOCK:
        private_store.claim([('asset', name[:64])])
        target = path(input_root, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        metadata = _metadata(target)
        if not metadata.exists():
            pending = metadata.with_name('.attachment-' + uuid.uuid4().hex + '.tmp')
            try:
                pending.write_text(json.dumps(dict(original_name=original_name), ensure_ascii=False), encoding='utf-8')
                shared_file.replace(pending, metadata)
            finally:
                pending.unlink(missing_ok=True)
        # Identical bytes are already in place; replacing a file the page is reading fails on Windows.
        if target.is_file() and filecmp.cmp(temporary, target, shallow=False):
            Path(temporary).unlink(missing_ok=True)
        else:
            os.replace(temporary, target)
        if info is not None:
            now = target.stat()
            _LOOKED[target] = now.st_size, now.st_mtime_ns, info
        return json.loads(metadata.read_text(encoding='utf-8'))['original_name']


def read(input_root, name):
    """Reinspect stored bytes; never use dimensions or filenames sent with a message."""
    with _LOCK:
        target = path(input_root, name)
        if not target.is_file() or target.stat().st_size > schema.MAX_CHAT_ATTACHMENT_BYTES:
            raise ValueError('No saved attachment within the upload limit')
        private_store.claim([('asset', name[:64])])  # a message is being sent with it: a running cleanup keeps it
        found = target.stat()
        known = _LOOKED.get(target)
        if known is None or known[:2] != (found.st_size, found.st_mtime_ns):
            info, suffix = media.validate_upload(target)
            if suffix not in ('.png', '.jpg', '.webp') or info['kind'] != 'image':
                raise ValueError('Not a chat image')
            if len(_LOOKED) >= 4096:
                _LOOKED.clear()
            known = _LOOKED[target] = found.st_size, found.st_mtime_ns, info
        info = known[2]
        metadata = _metadata(target)
        original_name = json.loads(metadata.read_text(encoding='utf-8'))['original_name'] if metadata.exists() else name
        return dict(name=name, original_name=original_name, width=info['width'], height=info['height'])

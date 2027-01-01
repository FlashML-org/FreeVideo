"""The name and the icon of a plugin the person made, as they change them on its card in the make panel (AI chose both; they
stay changeable until and after it is published). Written into plugin.json as a new version, like how to use it (plugin_usage)."""
import base64
import binascii
import hashlib
import json
import re

from . import plugin_host
from .plugin_icon import MAX_BYTES, PNG_SIGNATURE, problem
from .plugin_registry import impersonation, plain_text

NAME = 80
OURS = re.compile(r'icon-[0-9a-f]{12}\.png')      # an icon this page put there


def save(plugin_id, name=None, icon=None):
    """name: its new name, or None; icon: base64 of a square PNG, or None. Returns {name, version?}: what it is called now."""
    from . import plugin_git, plugin_mine, plugin_publishing
    from .plugin_usage import _write
    if name is not None:
        name = ' '.join(plain_text(name).split()) if isinstance(name, str) else ''
        if not name or len(name) > NAME:
            raise plugin_mine.Failed('bad_name')
    data = None
    if icon is not None:
        try:
            data = base64.b64decode(icon, validate=True) if isinstance(icon, str) else b''
        except (ValueError, binascii.Error):
            data = b''
        if not data.startswith(PNG_SIGNATURE) or len(data) > MAX_BYTES:
            raise plugin_mine.Failed('bad_picture')
    if name is None and data is None:
        raise plugin_mine.Failed('bad_name')
    lock = plugin_publishing.shared().lock      # a publish holds the same repository
    if not lock.acquire(blocking=False):
        raise plugin_mine.Failed('busy')
    try:
        plugin_id, folder = plugin_mine._own_folder(plugin_id)
        if name is not None and impersonation(plugin_id, name):
            raise plugin_mine.Failed('bad_name')
        manifest = folder / 'plugin.json'
        try:
            value = json.loads(manifest.read_text(encoding='utf-8'))
            plugin_host.read_manifest(folder)
        except (OSError, ValueError):
            raise plugin_mine.Failed('manifest') from None
        plugin_mine._repository(folder)
        plugin_git.save_version(folder, 'Changes before its name or icon')
        before = value.get('icon')
        try:
            if data is not None:
                file = 'icon-%s.png' % hashlib.sha256(data).hexdigest()[:12]
                fresh = not (folder / file).exists()
                _write(folder / file, data)
                if problem(folder, file):
                    if fresh:
                        (folder / file).unlink(missing_ok=True)
                    raise plugin_mine.Failed('bad_picture')
                value['icon'] = file
            if name is not None:
                value['name'] = name
                # They translated the name before, and are what the page shows: gone also where the new name is the one underneath.
                if isinstance(value.get('i18n'), dict):
                    for words in value['i18n'].values():
                        if isinstance(words, dict):
                            words.pop('name', None)
            _write(manifest, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
            if isinstance(before, str) and before != value.get('icon') and OURS.fullmatch(before):
                (folder / before).unlink(missing_ok=True)      # every version keeps its own
        except OSError:
            raise plugin_mine.Failed('not_saved') from None
        plugin_git.save_version(folder, 'Its name or icon')
        return dict(name=value['name'])
    finally:
        lock.release()

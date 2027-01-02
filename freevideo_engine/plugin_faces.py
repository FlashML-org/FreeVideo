"""The picture of a plugin's author, kept on this computer (internal): beside the author's name, and as the icon of a plugin that brings none.

GET /freevideo/plugins/catalog/avatar?id=<number> or ?login=<name>. It is the account's picture on GitHub and comes from
avatars.githubusercontent.com only, without following a redirect; it is decoded here and written anew as a small PNG, so the page never gets the
bytes that came. Kept for AGAIN_SECONDS, then fetched anew, and the old one stays where that fails: it shows offline.

Who the author is (`login`) is never the plugin's own word. The signed list names the account of a plugin in it; of one installed from an address
it is the owner of that repository."""
import contextlib
import io
import os
import re
import threading
import time

from . import plugin_host

KEPT = '.catalog_faces'          # id-<number>.png, login-<name>.png
AGAIN_SECONDS, MISSED_SECONDS = 30 * 86400, 600
MOST_BYTES, MOST_PX, SIDE = 2_000_000, 2048, 160
SECONDS = 6
MOST_KEPT = 400
NUMBER = re.compile(r'[1-9][0-9]{0,11}')
_lock, _locks, _missed = threading.Lock(), {}, {}


def address(account=None, login=None):
    """Where the page gets it, or None."""
    from .plugin_registry import LOGIN
    if account is not None and NUMBER.fullmatch(str(account)):
        return '/freevideo/plugins/catalog/avatar?id=%s' % account
    return '/freevideo/plugins/catalog/avatar?login=%s' % login.lower() if isinstance(login, str) and LOGIN.fullmatch(login.lower()) else None


def picture(account=None, login=None, *, download=None):
    """Its PNG, a file here, or None."""
    from .plugin_registry import LOGIN
    if account is not None and NUMBER.fullmatch(account):
        name, where = 'id-' + account, 'https://avatars.githubusercontent.com/u/%s?v=4&s=%d' % (account, SIDE)
    elif isinstance(login, str) and LOGIN.fullmatch(login.lower()):
        name, where = 'login-' + login.lower(), 'https://avatars.githubusercontent.com/%s?s=%d' % (login.lower(), SIDE)
    else:
        return None
    path = plugin_host.root() / KEPT / (name + '.png')
    with contextlib.suppress(OSError):
        if time.time() - path.stat().st_mtime < AGAIN_SECONDS:
            return path
    with _lock:
        one = _locks.setdefault(name, threading.Lock())
    with one:            # two cards of the same author: fetched once
        if path.is_file() and time.time() - path.stat().st_mtime < AGAIN_SECONDS:
            return path
        if time.monotonic() - _missed.get(name, -MISSED_SECONDS) >= MISSED_SECONDS:
            data = _small(_come(where, download))
            if data is None or not _keep(path, data):
                _missed[name] = time.monotonic()
    return path if path.is_file() else None


def _come(where, download):
    from . import plugin_catalog, plugin_install
    try:
        return plugin_install._within(SECONDS, lambda _until: (download or plugin_catalog._download)(where))
    except Exception:   # noqa: BLE001 - offline, cut short: none this time
        return None


def _small(data):
    from .picture_open import open_stored
    if not isinstance(data, bytes) or not 0 < len(data) <= MOST_BYTES:
        return None
    try:
        with open_stored(io.BytesIO(data), ('PNG', 'JPEG', 'GIF', 'WEBP')) as image:
            if not 0 < max(image.size) <= MOST_PX:
                return None
            small = image.convert('RGBA')
        small.thumbnail((SIDE, SIDE))
        out = io.BytesIO()
        small.save(out, 'PNG')
        return out.getvalue()
    except Exception:   # noqa: BLE001 - whatever is wrong with it, it is not shown
        return None


def _keep(path, data):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + '.part')
        part.write_bytes(data)
        os.replace(part, path)
        rows = sorted((one.stat().st_mtime, one) for one in path.parent.glob('*.png'))
        for _, old in rows[:-MOST_KEPT]:
            old.unlink(missing_ok=True)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- whose it is

def of_row(row):
    """{login, avatar} of the signed list's row, as far as it says."""
    from . import plugin_catalog, plugin_registry
    face, name = row.get('avatar'), row.get('author')
    if face == plugin_registry.AVATAR % plugin_registry.OFFICIAL_ACCOUNT['id']:
        face = plugin_catalog.OFFICIAL_AVATAR
    elif isinstance(face, str) and plugin_registry.AVATAR_RE.fullmatch(face):
        face = address(face.rpartition('/')[2].partition('?')[0])
    else:
        face = None
    return dict(avatar=face, **(dict(login=name) if face and isinstance(name, str) and plugin_registry.LOGIN.fullmatch(name.lower()) else {}))


def of_installed(plugin_id, source, rows):
    """The same for one that is here: by the repository it came from, else by the list. {} for one made here and known to nobody."""
    from . import plugin_github, plugin_install
    if source.get('kind') == 'github':
        with contextlib.suppress(plugin_install.Refused):
            return of_owner(plugin_github.parse(source.get('url'))[0])
    row = rows.get(plugin_id)
    return of_row(row) if source.get('kind') == 'registry' and isinstance(row, dict) else {}


def of_owner(owner):
    """The same for the owner of a repository on GitHub."""
    from . import plugin_catalog, plugin_registry
    if owner.lower() == plugin_registry.OFFICIAL_ACCOUNT['login'].lower():
        return dict(login=owner, avatar=plugin_catalog.OFFICIAL_AVATAR)
    face = address(login=owner)
    return dict(login=owner, avatar=face) if face else {}


def file_at(where):
    """The picture behind one of the addresses above, or None."""
    from . import plugin_catalog
    if where == plugin_catalog.OFFICIAL_AVATAR:
        return plugin_catalog.OFFICIAL_AVATAR_FILE
    key, _, value = (where or '').partition('?')[2].partition('=')
    return picture(**{dict(id='account', login='login')[key]: value}) if key in ('id', 'login') else None

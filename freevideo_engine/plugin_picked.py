"""What a person chose for a plugin with a pick node of its page (internal; plugins are private for now).

A plugin's page code only ever has an id: "input:<file>" (a file in the input folder: a picture of the works, or one
chosen from the computer and uploaded) or "work:<file>" (a finished video in the output folder). FreeVideo's own page
says here, at the moment a person chooses one, that this plugin was given it (record, from a route only that page can
use); the plugin's engine code reads it with api.material(id), and only those. Nothing a plugin writes (its cards'
settings, the value of its view) records anything.

The record is in memory only: a restart forgets it, and so does the plugin being turned off, removed, reinstalled or
reloaded (each record belongs to the loaded plugin it was made for). At most MOST ids a plugin; the oldest go first.
The plugin's engine code runs in FreeVideo's process and could open any file anyway: this is what keeps its page code,
and engine code that keeps to the interface, to what a person chose."""
import mimetypes
import threading
from collections import OrderedDict
from pathlib import Path

MOST = 200
ACCEPTS = ('image', 'video', 'audio', 'any')
_lock = threading.Lock()
_records = {}     # plugin id -> (the Loaded it belongs to, OrderedDict id -> kind)


def _roots():
    from . import host
    folders = host.folders()
    return {'input': folders.get_input_directory(), 'work': folders.get_output_directory()}


def kind_of(path):
    """'image', 'video' or 'audio' by the file's name, else None."""
    found = mimetypes.guess_type(str(path))[0] or ''
    kind = found.split('/')[0]
    return kind if kind in ('image', 'video', 'audio') else None


def path_of(ref):
    """The file an id names, inside the folder its prefix says (after links are followed), or None."""
    if not isinstance(ref, str) or len(ref) > 600 or ':' not in ref:
        return None
    prefix, name = ref.split(':', 1)
    if prefix not in ('input', 'work') or not name or '\\' in name or '\x00' in name or name.startswith('/') \
            or any(part in ('', '.', '..') for part in name.split('/')):
        return None
    try:
        root = _roots()[prefix]
        if not root:
            return None
        base = Path(root).resolve()
        path = (base / name).resolve()
    except (ImportError, OSError, RuntimeError, ValueError):
        return None
    return path if path.is_relative_to(base) and path.is_file() else None


def _current(plugin_id):
    from . import plugin_host
    loaded = plugin_host._loaded.get(plugin_id)
    held = _records.get(plugin_id)
    if held is not None and (loaded is None or held[0] is not loaded):
        _records.pop(plugin_id, None)
        held = None
    return loaded, held


def record(plugin_id, ref, accept='any'):
    """A person chose `ref` for the plugin: the kind it is. Raises ValueError when it is not a file of the input or
    output folder, or not of the kind the pick asked for, and LookupError when the plugin is not loaded."""
    accept = accept if accept in ACCEPTS else 'any'
    path = path_of(ref)
    if path is None:
        raise ValueError('not a file of the works or the inputs')
    kind = kind_of(path)
    if kind is None or (accept != 'any' and kind != accept):
        raise ValueError('not %s' % ('a picture, a video or a sound' if accept == 'any' else 'a ' + accept))
    with _lock:
        loaded, held = _current(plugin_id)
        if loaded is None:
            raise LookupError('the plugin is not on')
        if held is None:
            held = _records[plugin_id] = (loaded, OrderedDict())
        chosen = held[1]
        chosen.pop(ref, None)
        chosen[ref] = kind
        while len(chosen) > MOST:
            chosen.popitem(last=False)
    return kind


def chosen(plugin_id):
    """{id: kind} of what was chosen for the plugin, oldest first."""
    with _lock:
        held = _current(plugin_id)[1]
        return dict(held[1]) if held else {}


def material(plugin_id, ref):
    """The Path of what a person chose for the plugin; PermissionError for anything else."""
    with _lock:
        held = _current(plugin_id)[1]
        kind = held[1].get(ref) if held else None
    path = path_of(ref) if kind else None
    if path is None or kind_of(path) != kind:
        raise PermissionError('%s was not chosen for this plugin' % str(ref)[:80])
    return path

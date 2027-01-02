"""The accelerations a plugin brings the code of ("schemes" in plugin.json), as pieces of the acceleration page.

    "schemes": [{"file": "cache.json", "code": "cache.py"}]

`file` says what it is, in the plugin's folder:

    {"id": "often", "slot": "step_cache", "name": "Often", "models": ["vdn"], "steps_from": 5}

`name` is how the piece is called on the page, in every language; `models` are the models of schemes/specs it was made for; below
`steps_from` steps it is not used. `code` is a file of its own (plugin_code: only PyTorch and what comes with Python), whose class is
described in step_cache_plugin; with "slot": "step_rule" it takes each step of the sampling (step_rule_plugin), and the page has that
place only while a plugin brings something for it. Open to plugins are these two places of the video models.

A piece is there while plugins are open and its plugin runs. One that was there stays known (pieces.json beside the files): a level that
has it shows it by its name and says that the plugin is off or was removed, and its videos are made without it."""
import json
import logging
import re
import sys
import time
from pathlib import Path

from .accel_sets import OFFICIAL

PREFIX = 'plugin/'
LISTED = 8          # of one plugin
KEPT, DAYS = 32, 90   # pieces that are known after their plugin went, and for how long after they were last there
RULE = 'step_rule'
CLASSES = {'step_cache': 'StepCache', RULE: 'StepRule'}      # of the code for each place that is open
SLOTS = tuple(CLASSES)
SHORT = re.compile(r'[a-z0-9][a-z0-9._-]{0,40}')
FORM = '"schemes": [{"file": "cache.json", "code": "cache.py"}]'
SAYS = '{"id": "often", "slot": "step_cache", "name": "Often", "models": ["vdn"], "steps_from": 5}'


def _inside(folder, name, suffix):
    """The file of that name straight in the plugin's folder or in one below it; None for anything else."""
    if not isinstance(name, str) or not name.endswith(suffix) or '\\' in name or ':' in name:
        return None
    parts = name.split('/')
    if any(part in ('', '.', '..') or part.startswith('.') for part in parts):
        return None
    folder = Path(folder).resolve()
    path = (folder / name).resolve()
    return path if path.is_relative_to(folder) and path.is_file() else None


def _models(slot):
    """The models that have that place."""
    from .schemes import read
    data = read.load(family=None)           # as it came: what is asked here is asked while the plugins' own are being joined to it
    if slot == RULE:            # a place of no spec: joined() gives it to these
        return sorted(read.of_family(data, read.OWN)['specs'])
    return sorted(name for name, spec in data['specs'].items() if any(one['id'] == slot for one in spec['slots']))


def look(folder, value, version=None):
    """([(file, code, what it says)], [(where, problem, fix)]) of a manifest's value, and of its version where that is given."""
    from .plugin_code import LARGEST, VERSION, Bad, check
    from .plugin_registry import plain_text
    if not isinstance(value, list) or not value:
        return [], [('schemes', 'schemes is a list with one at least', FORM)]
    good, bad, used = [], [], set()
    if version is not None and not (isinstance(version, str) and VERSION.fullmatch(version)):
        return [], [('version', 'a video is asked for with the version in the name of the code, and this one cannot be in it', '"version": "1.0.0"')]
    if len(value) > LISTED:
        bad.append(('schemes', 'more than %d' % LISTED, 'keep those that differ most'))
    for number, row in enumerate(value[:LISTED]):
        where, before = 'schemes[%d]' % number, len(bad)

        def say(problem, fix):
            bad.append((where, problem, fix))
        if not isinstance(row, dict) or set(row) != {'file', 'code'}:
            say('has "file" and "code" and nothing else', FORM)
            continue
        about, code = _inside(folder, row['file'], '.json'), _inside(folder, row['code'], '.py')
        if about is None or code is None:
            say('%s is not a file of this plugin' % str(row['file' if about is None else 'code'])[:80], FORM)
            continue
        try:
            said = json.loads(about.read_text(encoding='utf-8')) if about.stat().st_size < 20000 else None
        except (OSError, ValueError):
            said = None
        if not isinstance(said, dict) or not {'id', 'slot', 'name', 'models'} <= set(said) <= {'id', 'slot', 'name', 'models', 'steps_from'}:
            say('%s says: id, slot, name, models and, where it needs some, steps_from' % row['file'], SAYS)
            continue
        if not isinstance(said['id'], str) or not SHORT.fullmatch(said['id']) or said['id'] in used:
            say('id is a short name of its own in small letters', SAYS)
        if not isinstance(said['slot'], str) or said['slot'] not in SLOTS:
            say('the place %r is not open to plugins' % str(said['slot'])[:40], '"slot": "step_cache" or "step_rule"')
        elif not isinstance(said['models'], list) or not said['models'] or not all(name in _models(said['slot']) for name in said['models']):
            say('models names those it was made for', 'of ' + ', '.join(_models(said['slot'])))
        name, wanted = said['name'], CLASSES.get(str(said['slot']), 'StepCache')
        if not isinstance(name, str) or not 0 < len(name) <= 24 or plain_text(name).strip() != name or OFFICIAL.search(name):
            say('name is at most 24 plain characters and does not call itself official', '"name": "Often"')
        if 'steps_from' in said and not (type(said['steps_from']) is int and 1 <= said['steps_from'] <= 100):
            say('steps_from is a whole number from 1 to 100', '"steps_from": 5')
        try:
            if code.stat().st_size > LARGEST:
                raise Bad('it is larger than %d KB' % (LARGEST // 1024))
            check(code.read_text(encoding='utf-8'), wanted)
        except (Bad, OSError, UnicodeDecodeError) as error:
            say('%s: %s' % (row['code'], error), 'one file with the class %s, which imports only torch and what comes with Python' % wanted)
        if len(bad) == before:
            used.add(said['id'])
            good.append((about, code, said))
    return good, bad


def problems(folder, value, permissions=(), version=None):
    """Code inside the engine can read and write files: the plugin says so, and the page with it before it is installed."""
    if value is None:
        return []
    silent = [] if isinstance(permissions, (list, tuple)) and 'files' in permissions else [
        ('permissions', 'code that takes part in making a video can read and write files, and the plugin does not say so', '"permissions": ["files"]')]
    return silent + look(folder, value, version)[1]


def piece(plugin, version, said, name, title=None):
    """What schemes.read has of a piece; `name`: what the engine is asked for (plugin_code). `title`: what its plugin is called, {name, i18n}."""
    return dict(id='%s%s/%s' % (PREFIX, plugin, said['id']), version=1, slots=[said['slot']], layer='pass', bind='none', picture='changes', saves=['steps'],
                show=dict(name=said['name'], line=dict(words='scheme.%s.plugin' % said['slot'])), where={'pass': [1]}, fits=dict(model=list(said['models'])),
                brought=dict(plugin=plugin, version=version, name=name, title=title or dict(name=plugin, i18n={})), **({'idle': [dict(steps_below=said['steps_from'])]} if 'steps_from' in said else {}))


_read = [None, ()]


def installed():
    """{id: piece} of the plugins that are turned on, their files kept for the engine. What the files say is remembered until one of
    them is another; whether plugins are open here and whether this one runs is asked each time (as plugin_accelerations)."""
    from . import plugin_code, plugin_host, plugin_stop
    from .plugin_accelerations import _stamp
    if sys.platform == 'darwin' or not plugin_stop.opened():     # the Mac's engine has its own step cache and no place for another
        return {}
    stamp = _stamp([Path(plugin_host.official_root()), Path(plugin_host.root())])
    if stamp != _read[0]:
        _read[:] = stamp, [(Path(folder), manifest) for folder, manifest, _ in plugin_host.discover() if manifest and manifest.get('schemes')]
    if not _read[1]:
        return {}
    state, out = plugin_host.read_state(), {}
    for folder, manifest in _read[1]:
        entry = state.get(manifest['id'])
        if plugin_host._state_of(manifest, entry if isinstance(entry, dict) else {}) not in ('enabled', 'trial'):
            continue
        try:
            out.update({made['id']: made for made in _made(folder, manifest)})
        except Exception as error:      # noqa: BLE001 - what the others bring is there all the same
            logging.warning('[FreeVideo] The pieces of a plugin could not be read (%s).', type(error).__name__)
    from .plugin_trouble import given_up
    for identity, made in out.items():
        if given_up(plugin_code.about(made['brought']['name'])['sha256']):
            out[identity] = dict(made, brought=dict(made['brought'], failed=True))      # until its next version
    names = [made['brought']['name'] for made in out.values()]
    if names != _names:
        _names[:] = names
        plugin_code.tidy(names)
    return out


_names = []         # of the files that are there, when those that went were last taken away


_done = {}          # {a plugin's folder: (its version and when its files were written, the pieces)}


def _made(folder, manifest):
    """The pieces of one plugin, its code kept. Looked at again only where one of its files is another: the page asks several times a minute."""
    from . import plugin_code
    stamp = [manifest['version'], str(plugin_code.root())]
    for row in manifest['schemes'] if isinstance(manifest['schemes'], list) else ():
        for name, suffix in ((row.get('file'), '.json'), (row.get('code'), '.py')) if isinstance(row, dict) else ():
            path = _inside(folder, name, suffix)
            info = path.stat() if path else None
            stamp.append(info and (info.st_mtime_ns, info.st_size))
    if _done.get(str(folder), (None,))[0] != stamp:
        made = []
        for _, code, said in look(folder, manifest['schemes'], manifest['version'])[0]:
            name = plugin_code.keep(code, '%s/%s' % (manifest['id'], said['id']), manifest['version'], CLASSES[said['slot']])
            made.append(piece(manifest['id'], manifest['version'], said, name, dict(name=manifest['name'], i18n=manifest['i18n'])))
        _done[str(folder)] = stamp, made
    return _done[str(folder)][1]


_known = [None, {}]


def _remembered():
    """{id: {piece, seen}} of what was there once, made anew from what is on the disk: a file that somebody changed gives pieces of our form or none."""
    from . import plugin_code
    path = plugin_code.root() / 'pieces.json'
    try:
        info = path.stat()
        stamp = str(path), info.st_mtime_ns, info.st_size
        if stamp != _known[0]:
            rows = json.loads(path.read_text(encoding='utf-8'))
            _known[:] = stamp, {row['piece']['id']: row for row in map(_row, rows if isinstance(rows, list) else []) if row}
    except (OSError, ValueError):
        _known[:] = None, {}
    return _known[1]


def _row(row):
    from .plugin_code import about
    said, name, seen, title = (row.get(key) if isinstance(row, dict) else None for key in ('says', 'name', 'seen', 'title'))
    known = about(name)
    if known is None or type(seen) is not int or not isinstance(said, dict) or said.get('slot') not in SLOTS or not isinstance(said.get('name'), str) \
            or not isinstance(said.get('models'), list) or not all(isinstance(one, str) for one in said['models']) or type(said.get('steps_from', 1)) is not int:
        return None
    title = title if isinstance(title, dict) and isinstance(title.get('name'), str) and isinstance(title.get('i18n'), dict) \
        and all(isinstance(one, dict) and all(isinstance(text, str) for text in one.values()) for one in title['i18n'].values()) else dict(name=known['plugin'], i18n={})
    return dict(piece=piece(known['plugin'], known['version'], dict(said, id=known['id'].rpartition('/')[2], name=said['name'][:24]), name, dict(name=title['name'], i18n=title['i18n'])), seen=seen)


def remember(made):
    """Keeps what the pieces are, for the day their plugin is off or gone. Written where one is new or another, or once a day."""
    from . import plugin_code
    from .monitoring import save
    kept, today = _remembered(), int(time.time() // 86400)
    plain = {name: dict(one, brought={key: value for key, value in one['brought'].items() if key != 'failed'}) for name, one in made.items()}
    if all(name in kept and kept[name]['piece'] == one and kept[name]['seen'] == today for name, one in plain.items()):
        return
    rows = dict(kept, **{name: dict(piece=one, seen=today) for name, one in plain.items()})
    last = sorted((name for name, row in rows.items() if today - row['seen'] <= DAYS), key=lambda name: rows[name]['seen'], reverse=True)[:KEPT]
    says = lambda one: dict(slot=one['slots'][0], name=one['show']['name'], models=one['fits']['model'], **({'steps_from': one['idle'][0]['steps_below']} if 'idle' in one else {}))
    try:
        save(plugin_code.root() / 'pieces.json', [dict(name=rows[name]['piece']['brought']['name'], says=says(rows[name]['piece']), title=rows[name]['piece']['brought']['title'], seen=rows[name]['seen']) for name in sorted(last)],
             plain_paths=False)
    except OSError:
        pass                    # it is said without its name then


def gone(made):
    """The pieces that were there and are not, each with `brought.gone`: 'off' where turning its plugin on brings it back, 'stopped' where the
    plugin is on this computer and may not run (taken back, stopped after a crash, for another version of FreeVideo), else 'removed'."""
    from . import plugin_host, plugin_stop
    rows = {name: row['piece'] for name, row in _remembered().items() if name not in made}
    if not rows or sys.platform == 'darwin':
        return {}
    off, here, state = set(), {}, plugin_host.read_state() if plugin_stop.opened() else {}
    for folder, manifest in _read[1] if plugin_stop.opened() else ():
        entry = state.get(manifest['id'])
        if plugin_host._state_of(manifest, entry if isinstance(entry, dict) else {}) == 'disabled':
            off.update(one['id'] for one in _made(folder, manifest))
    for plugin in {one['brought']['plugin'] for one in rows.values()}:
        folder = plugin_host.folder_of(plugin)
        here[plugin] = folder is not None and folder.is_dir()
    # Planned, as the page calls what is not offered: in no list but where a level has it.
    return {name: dict(one, state='planned', brought=dict(one['brought'], gone='off' if name in off else 'stopped' if here[one['brought']['plugin']] else 'removed')) for name, one in rows.items()}


def there(name):
    """Whether a request may name that file: it is the one of the version that is on this computer, and its plugin is turned on. A kept
    file of an earlier version, or of a plugin that was taken away, is no answer to a name that came with a shared set or an old record."""
    from . import plugin_code
    made = next((made for made in installed().values() if made['brought']['name'] == name), None)
    if made is None:
        return False
    if not (plugin_code.root() / plugin_code.about(name)['sha256'] / 'code.py').is_file():
        _done.clear()           # its file is kept again
        return any(made['brought']['name'] == name for made in installed().values())
    return True


def joined(data):
    """The data of schemes.read with the pieces that plugins bring to its models; itself where there is none."""
    found = brought(data)
    if not found:
        return data
    rules = {name for name, one in found.items() if one['slots'] == [RULE]}
    if not rules:
        return dict(data, pieces=dict(data['pieces'], **found))
    # Steps that put new noise on a finished picture are a rule of their own, and so are those of the fastest mode (step_grid.check_options).
    from .accel_known import KNOWN
    from .schemes.read import loras
    renoised = {row['id'] for row in loras() if row.get('renoise')}, {sha for row in KNOWN if row.get('renoise') for sha in row['files']}
    barred = {name: dict(one, excludes=[*one.get('excludes', []), dict(slot=RULE, source=dict(file='step_grid.py', says='Steps that draw new noise are a rule of their own'))])
              for name, one in data['pieces'].items() if 'sampler' in one['slots'] and (
                  name in renoised[0] or (one.get('source') or {}).get('sha256') in renoised[1] or one.get('download') == 'fast')}
    place = dict(id=RULE, name='Sampler', required=False, many=False, fallback=[], by=[], params={})
    wanted = {model for name in rules for model in found[name]['fits']['model']}
    return dict(data, pieces=dict(data['pieces'], **barred, **found),
                specs={name: dict(spec, slots=[*spec['slots'], place]) if name in wanted else spec for name, spec in data['specs'].items()})


def apart(data):
    """The data without what joined() put in."""
    from .schemes.read import PLUGIN

    def own(piece):
        rules = piece.get('excludes', ())
        kept = [rule for rule in rules if rule['slot'] != RULE]
        return piece if len(kept) == len(rules) else dict({name: value for name, value in piece.items() if name != 'excludes'}, **({'excludes': kept} if kept else {}))
    return dict(data, pieces={name: own(piece) for name, piece in data['pieces'].items() if not name.startswith(PLUGIN)},
                specs={name: dict(spec, slots=[slot for slot in spec['slots'] if slot['id'] != RULE]) for name, spec in data['specs'].items()})


def brought(data):
    """{id: piece} of what plugins bring to the models of this data, and of what they did once."""
    try:
        here = installed()
        if here:
            remember(here)
        return {name: made for name, made in {**gone(here), **here}.items() if set(made['fits']['model']) & set(data['specs'])}
    except Exception as error:      # noqa: BLE001 - whatever is wrong with a plugin's folder, what comes with the program is there
        logging.warning('[FreeVideo] The accelerations of the plugins could not be read (%s)', type(error).__name__)     # its words may name one
        return {}

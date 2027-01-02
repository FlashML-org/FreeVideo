"""What the acceleration page keeps: the stack videos are made with, the sets a person saved and what the estimate is asked for.

One small file in the installation, `accel.json`, written whole under a lock and flushed to the disk. A file that is not
readable JSON is set aside under another name before a new one is written, never overwritten, and what was saved last is read
from the copy beside it, `accel.json.kept`; one that another program holds is an error for the caller to say. What a newer FreeVideo added to it is kept. Another video model than the usual one has a
file of its own beside it, `accel-<model>.json`: its levels are no levels of the usual one.
"""
from contextlib import suppress
import functools
import json
import os
from pathlib import Path
import re
import secrets
import time

from . import shared_file
from .long_paths import io_path
from .schemes.read import OWN

FILE = 'accel.json'
LEFT_SECONDS = 600     # a write takes far less: what is older was left behind
KEPT = '.kept'      # what was saved last once more, for a file that is damaged later
FACTS = 'accel-computer.json'        # the computer as it was last read: thrown away without loss
NOT_OPENED = 'accel-not-opened.json'     # that the page could not be shown, for a report
NOT_KEPT = 'accel-not-kept.json'     # that a change could not be written down, for a report
SCHEMA = 1
NAME = 40           # characters of a set's name
SETS = 200          # sets kept; more is a mistake of some program
ASK = dict(seconds=5, ratio='16:9', pixels=.98)
RATIOS = ('16:9', '9:16', '1:1', '4:3', '3:4', '3:2', '2:3', '21:9')
PIXELS = (.5, .75, .98, 1.5, 2)
SECONDS = (2, 7200)
FIELDS = ('slot', 'id', 'by', 'params', 'where', 'on')

OFFICIAL = re.compile(r'(?i)\bofficial\b|官方')      # what a plugin and its pieces do not call themselves


def named(name, taken=()):
    """A name as it may be kept: one line of at most NAME characters, a number added when it is taken; '' for nothing.
    Marks that turn the writing direction round are left out: they make one name look like another."""
    text = ''.join(ch if ch.isprintable() else ' ' for ch in str(name) if not re.match('[\u200b-\u200f\u061c\u202a-\u202e\u2060-\u2069\ufeff]', ch))
    text = ' '.join(text.split())[:NAME].strip()
    taken = {one.casefold() for one in taken}
    if not text or text.casefold() not in taken:
        return text
    number = 2
    while ('%s %d' % (text[:NAME - 4].strip(), number)).casefold() in taken:
        number += 1
    return '%s %d' % (text[:NAME - 4].strip(), number)


@functools.lru_cache(maxsize=1)
def level_names():
    """What the five quality levels are called, in every language of the pages: a set of that name could not be told from them."""
    from .i18n import language_file, language_tags
    names = {'Fast', 'Light', 'Medium', 'High', 'Max', '极速', '轻量', '标准', '精细', '极致'}
    for tag in language_tags():
        try:
            words = language_file(tag)
        except (OSError, ValueError):
            continue
        names.update(word for key in ('Fast', 'Max', *('\u241f'.join(pair) for pair in (('Light', '轻量'), ('Medium', '标准'), ('High', '精细')))) if isinstance(word := words.get(key), str))
    return frozenset(names)


def free_name(value, name, row=None):
    """`name` as it may be kept beside the levels and the other sets of the file (but `row`); '' for nothing."""
    return named(name, [*level_names(), *(one['name'] for one in value['sets'] if one is not row)])


def new_set(value, name, stack):
    uid = secrets.token_hex(6)
    return dict(uid=uid, name=free_name(value, name) or uid, stack=_stack(stack))


def asked(value):
    """The estimate's choices, each one that cannot be read replaced by the usual one."""
    value = value if isinstance(value, dict) else {}
    seconds, ratio, pixels = (value.get(name) for name in ('seconds', 'ratio', 'pixels'))
    whole = type(seconds) in (int, float) and SECONDS[0] <= seconds <= SECONDS[1]
    return dict(seconds=int(seconds) if whole else ASK['seconds'], ratio=ratio if ratio in RATIOS else ASK['ratio'],
                pixels=pixels if type(pixels) in (int, float) and pixels in PIXELS else ASK['pixels'])


_not_kept = {}      # {file: the same as NOT_KEPT}: where nothing can be written in that folder, only this process knows


def not_kept(folder):
    """{count, error, first, last, kept_since?} of the changes that could not be written down; {} when there was none. Times are
    seconds since 1970."""
    return _noted(Path(folder) / NOT_KEPT, _not_kept)


_not_opened = {}    # {file: the same as NOT_OPENED}


def not_opened(folder):
    """{error, at, last, shown_since?} of the page that could not be shown; {} when it always was. `at`: where in this program."""
    return _noted(Path(folder) / NOT_OPENED, _not_opened)


def not_shown(folder, error):
    """Notes why the page could not be shown (None: it was, after that), for a report: the error's name and the lines of this
    program it came through. The same one again is not written again."""
    from .monitoring import save
    path, before = Path(folder) / NOT_OPENED, not_opened(folder)
    if error is None:
        if not before or before.get('shown_since'):
            return
        value = dict(before, shown_since=True)
    else:
        why, now = trace(error), int(time.time())
        if not before.get('shown_since') and (before.get('error'), before.get('at')) == (why['error'], why['at']):
            return
        value = dict(why, last=now)
    _not_opened[str(path)] = value
    try:
        save(path, value, plain_paths=False)
    except OSError:             # this process remembers it
        pass


def files():
    """The name of each file kept here that has one of its own: for every video model the record and its copy, then the notes."""
    from .video_models import rows
    records = [FILE, *('accel-%s.json' % row['id'] for row in rows() if row['id'] != OWN)]
    return (*records, *(name + KEPT for name in records), NOT_KEPT, FACTS)


def tidy(folder, now=None):
    """What a write left beside these files when the computer went off in the middle of it: gone after the next start. Only
    plain files with exactly the names `monitoring.save` gives them, straight in this folder, that nobody has written to for
    some minutes. How many were deleted."""
    names, gone = '|'.join(map(re.escape, files())), 0
    try:
        with os.scandir(io_path(folder)) as found:
            left = [entry for entry in found if re.fullmatch('(%s)[.][a-z0-9_]{8}[.]tmp' % names, entry.name)]
        for entry in left:
            with suppress(OSError):
                if entry.is_file(follow_symlinks=False) and (now or time.time()) - entry.stat(follow_symlinks=False).st_mtime > LEFT_SECONDS:
                    os.unlink(entry.path)
                    gone += 1
    except OSError:
        pass
    return gone


def _noted(path, here):
    try:
        value = json.loads(io_path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        value = None
    rows = [row for row in (value, here.get(str(path))) if isinstance(row, dict) and type(row.get('last')) is int]
    return dict(max(rows, key=lambda row: row['last'])) if rows else {}


def trace(error):
    """{error, at} of an exception, for a report: its name, and the last lines of this program it came through, the innermost
    first. Not what it says, which can hold a folder of this computer."""
    import traceback
    from .failure_details import error_name
    lines = [(row.filename.replace('\\', '/').rsplit('/', 1)[-1], row.lineno, row.name) for row in traceback.extract_tb(error.__traceback__)
             if 'freevideo_engine' in row.filename.replace('\\', '/').split('/')]
    return dict(error=error_name(error), at=' < '.join('%s:%s %s' % row for row in lines[:-5:-1]))


def _stack(value):
    """A stack as it is written down; what the engine cannot read in it is the engine's to say (resolve)."""
    return [{name: entry[name] for name in FIELDS if name in entry} for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


class Sets:
    def __init__(self, folder, family=OWN):
        self.family = family
        self.path = Path(folder) / (FILE if family == OWN else 'accel-%s.json' % family)

    def _lock(self):
        from .locking import runtime_lock
        return runtime_lock(self.path.with_name(FILE + '.lock'), inherit=False, wait_seconds=5)

    def read(self):
        """{schema, using, sets, ask}. OSError when the file is there and cannot be read now. `damaged`: it is no record, and there is
        no copy of it; `from_copy`: it is none, and this is the copy."""
        try:
            value = json.loads(shared_file.read_text(io_path(self.path), tries=3))
        except FileNotFoundError:
            value = {}
        except ValueError:
            value = None
        copy = None if isinstance(value, dict) else self._copy()
        damaged = not isinstance(value, dict) and copy is None
        value = {} if damaged else value if copy is None else dict(copy, from_copy=True)
        rows, seen = [], set()
        for row in value.get('sets') if isinstance(value.get('sets'), list) else []:
            if isinstance(row, dict) and isinstance(row.get('uid'), str) and row['uid'] not in seen and _stack(row.get('stack')):
                seen.add(row['uid'])
                rows.append(dict(row, name=named(row.get('name') or '') or row['uid'], stack=_stack(row['stack'])))
        using = value.get('using') if isinstance(value.get('using'), dict) else {}
        stack = _stack(using.get('stack'))
        wanted = value.pop('wanted', None)
        if isinstance(wanted, dict) and _stack(wanted.get('stack')) and all(isinstance(wanted.get(k), list) for k in ('rows', 'ours')):
            value['wanted'] = dict(wanted, stack=_stack(wanted['stack']))
        waiting = value.pop('waiting', None)
        if isinstance(waiting, dict):   # {level: the stack it is to have once the `rows` of the download queue are here}
            value['waiting'] = {level: dict(row, stack=_stack(row['stack'])) for level, row in waiting.items()
                                if isinstance(row, dict) and _stack(row.get('stack')) and all(isinstance(row.get(k), list) for k in ('rows', 'ours'))}
        if 'added' in value:            # {piece, public, official} of what was added with a link; the piece itself is read by accel_link
            value['added'] = [row for row in value['added'] if isinstance(row, dict) and isinstance(row.get('piece'), dict)
                              and isinstance(row['piece'].get('id'), str)] if isinstance(value['added'], list) else []
        return dict(value, schema=value.get('schema', SCHEMA), using=dict(using, stack=stack) if stack else None, sets=rows[:SETS],
                    ask=asked(value.get('ask')), **(dict(damaged=True) if damaged else {}))

    def _copy(self):
        """What was saved last, or None."""
        try:
            value = json.loads(io_path(self.path.with_name(self.path.name + KEPT)).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def stamp(self):
        """Changes whenever the file does; None when there is none."""
        try:
            said = io_path(self.path).stat()
        except OSError:
            return None
        return said.st_mtime_ns, said.st_size

    def change(self, change):
        """Read, change and write; `change(value)` returns what the caller wants back. OSError when it was not kept."""
        from .monitoring import save
        try:
            with self._lock():
                value = self.read()
                if value.pop('damaged', False):
                    self._set_aside()
                    value['set_aside'] = True      # said on the page until it is closed there (told)
                elif value.pop('from_copy', False):
                    self._set_aside()              # nothing is lost: nothing is said
                answer = change(value)
                save(self.path, value, plain_paths=False, durable=True)
                with suppress(OSError):
                    save(self.path.with_name(self.path.name + KEPT), value, plain_paths=False, durable=True)
        except OSError as error:
            self._lost(error)
            raise
        self._lost(None)
        return answer

    def _lost(self, error):
        """Notes that a change was not written down, or that one was again. Otherwise a level that is back as it was looks, in a
        report, like one that nobody changed."""
        from .failure_details import error_name
        from .monitoring import save
        path, before = self.path.with_name(NOT_KEPT), not_kept(self.path.parent)
        if error is None:
            if not before or before.get('kept_since'):
                return
            value = dict(before, kept_since=True)
        else:
            now, count = int(time.time()), before.get('count')
            value = dict(count=(count if type(count) is int else 0) + 1, error=error_name(error), first=before.get('first', now), last=now)
        _not_kept[str(path)] = value
        try:
            save(path, value, plain_paths=False)
        except OSError:             # nothing can be written there: this process remembers it
            pass

    def _set_aside(self):
        """A copy of what cannot be read, for whoever wants to look. The file itself stays where it is until the new one takes its
        place in one step: with none there, a computer that goes off in between would read as one where nothing was ever saved."""
        bad, number = shared_file.patiently(lambda: io_path(self.path).read_bytes(), tries=3), 1
        while os.path.lexists(there := io_path(self.path.with_name('accel-unreadable-%d.json' % number))):
            with suppress(OSError):
                if there.read_bytes() == bad:       # the same one again, as the last change was not written down
                    return
            number += 1
        there.write_bytes(bad)

    # --- what the computer said last -------------------------------------------------------------------------------------
    def remembered(self):
        """{machine, estimate} as it was read the last time, to show until it is read again; {} when there is none."""
        try:
            value = json.loads(io_path(self.path.with_name(FACTS)).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) and value.get('schema') == SCHEMA and isinstance(value.get('machine'), dict) else {}

    def remember(self, machine=None, estimate=None, level=None):
        """The computer, or the level that was looked at last."""
        from .monitoring import save
        before = self.remembered()
        value = dict(before, schema=SCHEMA, **(dict(level=level) if level else dict(machine=machine, estimate=estimate)))
        if value != before and 'machine' in value:
            save(self.path.with_name(FACTS), value, plain_paths=False)

    # --- what a person does ----------------------------------------------------------------------------------------
    def moved_in(self, using, wanted, rows):
        """What was in use, or waited to be, before the levels were chosen in Create becomes levels. `rows`: for each of the two that is
        there, the level that is the same, (name, stack) for one of its own, or None for the one before it. `moved` says which level a choice made before is now.
        The ids; None when something else was chosen meanwhile."""
        def change(value):
            if (value.get('using'), value.get('wanted')) != (using, wanted):
                return None
            made = []
            for old, row in zip([one for one in (using, wanted) if one], rows):
                if row is None:
                    row = made[-1]
                elif not isinstance(row, str):
                    row = new_set(value, *row)
                    value['sets'], row = value['sets'] + [row], row['uid']
                made.append(row)
                if old is wanted:       # its download goes on
                    value.setdefault('waiting', {}).setdefault(row, dict(stack=wanted['stack'], rows=wanted['rows'], ours=wanted['ours']))
                elif old.get('at'):
                    moved = value.get('moved') if isinstance(value.get('moved'), dict) else {}
                    value['moved'] = dict(list(moved.items())[-SETS:], **{str(old['at']): row})
            value['using'] = None
            value.pop('wanted', None)
            return made
        return self.change(change)

    def arrived(self, wanted):
        """Everything the `wanted` that was read needs is here: it is used from now on, unless something else was chosen since."""
        def change(value):
            if value.get('wanted') != wanted:
                return False
            value['using'] = dict(stack=_stack(wanted['stack']), at=secrets.token_hex(4))
            del value['wanted']
            return True
        return self.change(change)

    def told(self):
        """It was read that the file before this one could not be."""
        self.change(lambda value: value.pop('set_aside', None))

    def hinted(self):
        """The one hint of the page was read, and does not come again."""
        self.change(lambda value: value.update(hinted=True))

    def want(self, level, stack, rows=(), ours=(), before=None):
        """The level is to have this stack once the `rows` of the download queue are here; `ours`: those the page asked for;
        `before`: as in keep. Without a stack it waits for nothing any more."""
        def change(value):
            waiting = value.setdefault('waiting', {})
            waiting.pop(level, None)
            if stack:
                waiting[level] = dict(stack=_stack(stack), rows=list(rows), ours=list(ours), **(dict(before=before) if before else {}))
            if not waiting:
                del value['waiting']
        self.change(change)

    def keep(self, name, stack, before=None, brought=None):
        """A set of one's own; `before`: what its count of steps took away (level_choices.move). `brought`: which set of a plugin it was
        made of (accel_page.Page.wear_set)."""
        def change(value):
            row = dict(new_set(value, name, stack), **(dict(before=before) if before else {}), **(dict(brought=brought) if brought else {}))
            value['sets'] = value['sets'] + [row]
            return row
        return self.change(change)

    def add(self, row):
        """A piece added with a link ({piece, public, official}); the same file again takes the place of the old row."""
        def change(value):
            value['added'] = [old for old in value.get('added', []) if old['piece']['id'] != row['piece']['id']] + [row]
        self.change(change)

    def drop(self, identity):
        def change(value):
            value['added'] = [row for row in value.get('added') or [] if row['piece']['id'] != identity]
        self.change(change)

    def _one(self, value, uid):
        return next((row for row in value['sets'] if row['uid'] == uid), None)

    def rename(self, uid, name):
        """The set with its new name; an empty one leaves the old."""
        def change(value):
            row = self._one(value, uid)
            if row is not None:
                row['name'] = free_name(value, name, row) or row['name']
            return row
        return self.change(change)

    def remove(self, uid):
        """(the set taken out, where it stood) for put_back, or None. The stack in use is kept on its own and stays."""
        def change(value):
            row = self._one(value, uid)
            if row is None:
                return None
            at = value['sets'].index(row)
            value['sets'].remove(row)
            return row, at
        return self.change(change)

    def put_back(self, row, at):
        def change(value):
            if self._one(value, row['uid']) is None:
                value['sets'].insert(at, dict(row, name=free_name(value, row['name']) or row['uid']))
        self.change(change)

    def ask(self, **choices):
        def change(value):
            value['ask'] = asked(dict(value['ask'], **choices))
            return value['ask']
        return self.change(change)

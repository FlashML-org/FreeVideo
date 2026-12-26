"""What the acceleration page keeps: the stack videos are made with, the sets a person saved and what the estimate is asked for.

One small file in the installation, `accel.json`, written whole under a lock and flushed to the disk. A file that is not
readable JSON is set aside under another name before a new one is written, never overwritten; one that another program holds
is an error for the caller to say. What a newer FreeVideo added to it is kept.
"""
import json
import os
from pathlib import Path
import re
import secrets

from .long_paths import io_path

FILE = 'accel.json'
FACTS = 'accel-computer.json'        # the computer as it was last read: thrown away without loss
SCHEMA = 1
NAME = 40           # characters of a set's name
SETS = 200          # sets kept; more is a mistake of some program
ASK = dict(seconds=5, ratio='16:9', pixels=.98)
RATIOS = ('16:9', '9:16', '1:1', '4:3', '3:4', '3:2', '2:3', '21:9')
PIXELS = (.5, .75, .98, 1.5, 2)
SECONDS = (2, 7200)
FIELDS = ('slot', 'id', 'by', 'params', 'where', 'on')


def named(name, taken=()):
    """A name as it may be kept: one line of at most NAME characters, a number added when it is taken; '' for nothing.
    Marks that turn the writing direction round are left out: they make one name look like another."""
    text = ''.join(ch if ch.isprintable() else ' ' for ch in str(name) if not re.match('[\u200b-\u200f\u061c\u202a-\u202e\u2060-\u2069\ufeff]', ch))
    text = ' '.join(text.split())[:NAME].strip()
    if not text or text not in taken:
        return text
    number = 2
    while '%s %d' % (text[:NAME - 4].strip(), number) in taken:
        number += 1
    return '%s %d' % (text[:NAME - 4].strip(), number)


def asked(value):
    """The estimate's choices, each one that cannot be read replaced by the usual one."""
    value = value if isinstance(value, dict) else {}
    seconds, ratio, pixels = (value.get(name) for name in ('seconds', 'ratio', 'pixels'))
    whole = type(seconds) in (int, float) and SECONDS[0] <= seconds <= SECONDS[1]
    return dict(seconds=int(seconds) if whole else ASK['seconds'], ratio=ratio if ratio in RATIOS else ASK['ratio'],
                pixels=pixels if type(pixels) in (int, float) and pixels in PIXELS else ASK['pixels'])


def _stack(value):
    """A stack as it is written down; what the engine cannot read in it is the engine's to say (resolve)."""
    return [{name: entry[name] for name in FIELDS if name in entry} for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


class Sets:
    def __init__(self, folder):
        self.path = Path(folder) / FILE

    def _lock(self):
        from .locking import runtime_lock
        return runtime_lock(self.path.with_name(FILE + '.lock'), inherit=False, wait_seconds=5)

    def read(self):
        """{schema, using, sets, ask}. OSError when the file is there and cannot be read now."""
        try:
            value = json.loads(io_path(self.path).read_text(encoding='utf-8'))
        except FileNotFoundError:
            value = {}
        except ValueError:
            value = None
        damaged = not isinstance(value, dict)
        value = {} if damaged else value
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
        if 'added' in value:            # {piece, public, official} of what was added with a link; the piece itself is read by accel_link
            value['added'] = [row for row in value['added'] if isinstance(row, dict) and isinstance(row.get('piece'), dict)
                              and isinstance(row['piece'].get('id'), str)] if isinstance(value['added'], list) else []
        return dict(value, schema=value.get('schema', SCHEMA), using=dict(using, stack=stack) if stack else None, sets=rows[:SETS],
                    ask=asked(value.get('ask')), **(dict(damaged=True) if damaged else {}))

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
        with self._lock():
            value = self.read()
            if value.pop('damaged', False):
                self._set_aside()
            answer = change(value)
            save(self.path, value, plain_paths=False, durable=True)
            return answer

    def _set_aside(self):
        number = 1
        while os.path.lexists(io_path(self.path.with_name('accel-unreadable-%d.json' % number))):
            number += 1
        os.replace(io_path(self.path), io_path(self.path.with_name('accel-unreadable-%d.json' % number)))

    # --- what the computer said last -------------------------------------------------------------------------------------
    def remembered(self):
        """{machine, estimate} as it was read the last time, to show until it is read again; {} when there is none."""
        try:
            value = json.loads(io_path(self.path.with_name(FACTS)).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) and value.get('schema') == SCHEMA and isinstance(value.get('machine'), dict) else {}

    def remember(self, machine, estimate):
        from .monitoring import save
        value = dict(schema=SCHEMA, machine=machine, estimate=estimate)
        if value != self.remembered():
            save(self.path.with_name(FACTS), value, plain_paths=False)

    # --- what a person does ----------------------------------------------------------------------------------------
    def use(self, stack):
        """The next video is made with this stack; None for the recommended one. Whatever was waited for is over."""
        def change(value):
            # `at` is new each time, so that Create sees a set chosen again after another level was.
            value['using'] = dict(stack=_stack(stack), at=secrets.token_hex(4)) if stack else None
            value.pop('wanted', None)
        self.change(change)

    def arrived(self, wanted):
        """Everything the `wanted` that was read needs is here: it is used from now on, unless something else was chosen since."""
        def change(value):
            if value.get('wanted') != wanted:
                return False
            value['using'] = dict(stack=_stack(wanted['stack']), at=secrets.token_hex(4))
            del value['wanted']
            return True
        return self.change(change)

    def hinted(self):
        """The one hint of the page was read, and does not come again."""
        self.change(lambda value: value.update(hinted=True))

    def want(self, stack, rows=(), ours=()):
        """This stack is to be used once the `rows` of the download queue are here; `ours`: those this page asked for. None: no more."""
        def change(value):
            value.pop('wanted', None)
            if stack:
                value['wanted'] = dict(stack=_stack(stack), rows=list(rows), ours=list(ours))
        self.change(change)

    def keep(self, name, stack):
        def change(value):
            if len(value['sets']) >= SETS:
                return None                 # none that is there goes for it
            row = dict(uid=secrets.token_hex(6), name=named(name, [r['name'] for r in value['sets']]), stack=_stack(stack))
            row['name'] = row['name'] or row['uid']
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
                row['name'] = named(name, [r['name'] for r in value['sets'] if r is not row]) or row['name']
            return row
        return self.change(change)

    def update(self, uid, stack):
        def change(value):
            row = self._one(value, uid)
            if row is not None:
                row['stack'] = _stack(stack)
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
                value['sets'].insert(at, dict(row, name=named(row['name'], [r['name'] for r in value['sets']]) or row['uid']))
        self.change(change)

    def ask(self, **choices):
        def change(value):
            value['ask'] = asked(dict(value['ask'], **choices))
            return value['ask']
        return self.change(change)

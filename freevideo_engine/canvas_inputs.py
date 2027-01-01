"""What each new version of a canvas card was made from, for "Upstream changed" (app/API.md, "Running").

A run records, for each card it gives a new version, a mark of every card the new version takes something from (a
link of a FOLLOWS use that is on): that card's current version, else the object it shows, else its text, as
canvas_objects.input_mark makes it. The page reads the records of the cards' current versions and compares them with
the marks of the canvas now (app/src/runs/inputs.ts): a mark that differs, or a link added or taken away since, means
the version was made from something that has changed. A prompt enhance card that the same run writes again is marked by
that rewrite until its words are there. A version made before this record existed has none, and the
page says nothing about it.

With it goes the card's own part (`own`): the settings it was made with, and the names its prompt calls the characters by. A card
whose own words or settings were changed since is made again by Run all. That is in a table beside the first one, whose rows an
earlier FreeVideo goes on writing: a row of it counts only with the first table's row of the same `at`, since a version's id is
given again once that version was deleted. These are the person's words, so they go with the canvas (canvas_store._erase).

The records sit in a table of their own in the canvas store's file (canvas.db). They are small (one row per version, a
mark per link into it); the rows of versions a canvas no longer has are dropped when that canvas's records are read.
"""
from __future__ import annotations

import functools
import json
import sqlite3
import threading
import time

TABLES = ('canvas_version_inputs', 'canvas_version_own')
# Settings a version is not made with: what the page or the service keeps on the card for itself.
KEPT_ASIDE = {'aspect_before', 'aspect_drawn', 'aspect_free', 'drama', 'enhance', 'force_regenerate', 'freevideo_enhance', 'from', 'joined',
              'level_note', 'level_values', 'prompt_by', 'run', 'script', 'wants', 'wants_from'}
# A card takes things from at most this many cards in one record (the store's own link limits are far lower per card).


class VersionInputs:
    """The records of every canvas in one table. Safe to share between threads."""

    def __init__(self, path, *, clock=time.time):
        self.path, self.clock = path, clock
        self.lock = threading.Lock()

    @functools.cached_property
    def db(self):
        """Opened at the first use, as the canvas store's (every use holds the lock)."""
        db = sqlite3.connect(str(self.path), timeout=10, isolation_level=None, check_same_thread=False)
        try:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA busy_timeout=10000')
            db.execute('PRAGMA secure_delete=ON')      # as canvas_store: the person's words are in here
            db.execute('''CREATE TABLE IF NOT EXISTS canvas_version_inputs (
                canvas TEXT NOT NULL, card TEXT NOT NULL, version TEXT NOT NULL, marks TEXT NOT NULL, at REAL NOT NULL,
                PRIMARY KEY (canvas, card, version))''')
            db.execute('''CREATE TABLE IF NOT EXISTS canvas_version_own (
                canvas TEXT NOT NULL, card TEXT NOT NULL, version TEXT NOT NULL, own TEXT NOT NULL, at REAL NOT NULL,
                PRIMARY KEY (canvas, card, version))''')
            # A canvas removed for good by an earlier FreeVideo, which does not know these.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'canvases'").fetchone():
                for table in TABLES:
                    db.execute(f'DELETE FROM {table} WHERE canvas NOT IN (SELECT id FROM canvases)')
        except BaseException:
            db.close()
            raise
        return db

    def close(self):
        with self.lock:
            if 'db' in self.__dict__:
                self.db.close()

    def _write(self, act):
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                result = act(self.db)
                self.db.execute('COMMIT')
                return result
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute('ROLLBACK')
                raise

    def record(self, canvas, card, version, marks, own=None):
        """Keep what a new version is made from: {source card: mark or None}, and the card's `own` part: (settings, {source card:
        its name in the prompt}), None where that is not known."""
        if not all(isinstance(value, str) and value for value in (canvas, card, version)):
            raise ValueError('canvas, card and version are ids')
        if not isinstance(marks, dict):
            raise ValueError('marks are {card: mark}')
        clean = {str(source): (mark if isinstance(mark, str) else None) for source, mark in marks.items()}
        if own is not None:
            settings, names = own
            own = json.dumps(dict(settings={key: value for key, value in (settings or {}).items() if key not in KEPT_ASIDE}, names=dict(names or {})),
                             sort_keys=True, ensure_ascii=False)
        at, row = self.clock(), (canvas, card, version)

        def write(db):
            db.execute('INSERT OR REPLACE INTO canvas_version_inputs VALUES (?, ?, ?, ?, ?)', (*row, json.dumps(clean, sort_keys=True), at))
            db.execute('DELETE FROM canvas_version_own WHERE canvas = ? AND card = ? AND version = ?', row)
            if own is not None:
                db.execute('INSERT INTO canvas_version_own VALUES (?, ?, ?, ?, ?)', (*row, own, at))
        self._write(write)

    def carry(self, canvas, card, version, made):
        """`made` was made from `version` itself, not from the cards before it: what is known of `version` holds for it."""
        at, row = self.clock(), (canvas, card, version)

        def write(db):
            own = db.execute('SELECT own FROM canvas_version_own JOIN canvas_version_inputs USING (canvas, card, version, at) '
                             'WHERE canvas = ? AND card = ? AND version = ?', row).fetchone()
            marks = db.execute('SELECT marks FROM canvas_version_inputs WHERE canvas = ? AND card = ? AND version = ?', row).fetchone()
            if marks is None:
                return
            db.execute('INSERT OR REPLACE INTO canvas_version_inputs VALUES (?, ?, ?, ?, ?)', (canvas, card, made, marks[0], at))
            db.execute('DELETE FROM canvas_version_own WHERE canvas = ? AND card = ? AND version = ?', (canvas, card, made))
            if own is not None:
                db.execute('INSERT INTO canvas_version_own VALUES (?, ?, ?, ?, ?)', (canvas, card, made, own[0], at))
        self._write(write)

    def settle(self, canvas, awaited, mark):
        """Versions recorded while a rewrite was still to come (`awaited`, canvas_objects.AWAITED + its job) were made from `mark`.
        With {card: mark}: every mark that begins with `awaited` becomes that of the card it stands for (None: it is gone)."""
        each = isinstance(mark, dict)
        with self.lock:
            rows = self.db.execute('SELECT card, version, marks FROM canvas_version_inputs WHERE canvas = ? AND instr(marks, ?)',
                                   (canvas, json.dumps(awaited)[:-1] if each else json.dumps(awaited))).fetchall()
            for card, version, text in rows:
                marks = {source: (mark.get(source) if each and (value or '').startswith(awaited) else mark if value == awaited else value)
                         for source, value in json.loads(text).items()}
                self.db.execute('UPDATE canvas_version_inputs SET marks = ? WHERE canvas = ? AND card = ? AND version = ?',
                                (json.dumps(marks, sort_keys=True), canvas, card, version))

    def read(self, canvas, document, *, before=None):
        """{card: {version, marks, own?, last?}} for the cards of `document` whose current version has a record. `last`: the own
        part of the card's newest version ({own}), where it shows another. Records of versions
        the canvas holds nowhere (not on a card, not in its recently removed cards or versions) are dropped; with
        `before` (the clock when `document` was read), only those recorded before it: a run may write its versions and
        their records after the document was read, and those are not gone."""
        cards = document.get('cards') or {}
        cards = list(cards.values()) if isinstance(cards, dict) else list(cards)
        current = {card['id']: card.get('current') for card in cards if isinstance(card, dict) and card.get('current')}
        newest = {card['id']: card['versions'][-1].get('id') for card in cards if isinstance(card, dict) and card.get('versions')}
        held = held_versions(document)
        found, gone, own = {}, [], {}
        with self.lock:
            rows = self.db.execute('SELECT card, version, marks, at FROM canvas_version_inputs WHERE canvas = ?', (canvas,)).fetchall()
            for card, version, text, at in rows:
                if (card, version) not in held:
                    if before is None or at < before:
                        gone.append((canvas, card, version))
                    continue
                if current.get(card) != version:
                    continue
                try:
                    marks = json.loads(text)
                except ValueError:
                    continue
                if isinstance(marks, dict):
                    found[card] = dict(version=version, marks=marks)
            written = {(card, version): at for card, version, _, at in rows}
            for card, version, text, at in self.db.execute('SELECT card, version, own, at FROM canvas_version_own WHERE canvas = ?', (canvas,)).fetchall():
                if written.get((card, version)) != at:      # another version's, which had this id before
                    self.db.execute('DELETE FROM canvas_version_own WHERE canvas = ? AND card = ? AND version = ? AND at = ?', (canvas, card, version, at))
                    continue
                if card in found and version in (found[card]['version'], newest.get(card)):
                    try:
                        own[card, version] = json.loads(text)
                    except ValueError:
                        continue
            if gone:
                for table in TABLES:
                    self.db.executemany('DELETE FROM %s WHERE canvas = ? AND card = ? AND version = ?' % table, gone)
        for card, row in found.items():
            if (card, row['version']) in own:
                row['own'] = own[card, row['version']]
            if newest.get(card) != row['version'] and (card, newest.get(card)) in own:
                row['last'] = dict(own=own[card, newest[card]])
        return found


def held_versions(document):
    """(card, version) of every version a canvas can still show: on its cards, and in its recently removed cards and
    versions (those can come back)."""
    held = set()
    cards = document.get('cards') or {}
    for card in (cards.values() if isinstance(cards, dict) else cards):
        if isinstance(card, dict):
            held.update((card['id'], version.get('id')) for version in card.get('versions') or () if isinstance(version, dict))
    for identity, kept in (document.get('trash') or {}).items():
        for version in ((kept or {}).get('card') or {}).get('versions') or ():
            if isinstance(version, dict):
                held.add((identity, version.get('id')))
    for kept in (document.get('trash_versions') or {}).values():
        if isinstance(kept, dict) and isinstance(kept.get('card'), str) and isinstance((kept.get('version') or {}).get('id'), str):
            held.add((kept['card'], kept['version']['id']))
    return held

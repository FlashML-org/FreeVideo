"""A local file that is damaged, locked or cut short never keeps the launcher's window closed or a video from being made."""
from contextlib import closing, redirect_stderr
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from freevideo_engine import compatibility, installed_files, launcher_update, resource_history, shared_file
from freevideo_engine.compatibility import Store, check_installation
from freevideo_engine.launcher_session import Session
from freevideo_engine.launcher_settings import Store as Settings
from freevideo_engine.long_paths import plain

SOURCE = Path(compatibility.__file__).resolve().parents[1]
IDENTITY = dict(gpu_uuid='GPU-fixture', system=__import__('platform').system())
CONFIG = {'engine': {'head_chunk': 2, 'steps': 8}}
CANVAS = dict(width=1344, height=768, frames=243, steps=8)

# Changes every page of the database and ends without closing it, as a computer that goes off does.
CUT = '''import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute('PRAGMA cache_size=1')
db.execute('PRAGMA cache_spill=1')
db.execute('BEGIN IMMEDIATE')
db.execute('CREATE TABLE cut (value TEXT)')
for _ in range(400):
    db.execute('INSERT INTO cut VALUES (?)', ('x' * 4000,))
os._exit(9)
'''

# Writes both files again and again, as a video does that is interrupted and one that starts after it.
KILLED = '''import json, sys
from pathlib import Path
from freevideo_engine.compatibility import Store
from freevideo_engine.resource_history import ResourceHistory
import os
root, (identity, config, canvas) = Path(sys.argv[1]), json.loads(sys.argv[2])
history = ResourceHistory(root / 'resource-history.sqlite3')
print('ready', flush=True)
while True:
    attempt = history.begin(identity, config, canvas)
    history.attach_worker(attempt, os.getpid(), phase='video')
    history.finish(attempt, 'discarded', details={'kind': 'unknown_worker_exit'})
    Store(root).set(identity, 2, True)
'''


def cut_short(path):
    """Leaves `path` with the journal of a write that was never finished."""
    subprocess.run([sys.executable, '-I', '-c', CUT, str(path)], timeout=60)
    journal = path.with_name(path.name + '-journal')
    assert journal.is_file() and journal.stat().st_size > 512, 'no journal was left'
    return journal


def make_folder(path):
    path.unlink(missing_ok=True)
    path.mkdir()


def half(path):
    whole = path.read_bytes()
    path.write_bytes(whole[:len(whole) // 2])


KINDS = {'empty': lambda path: path.write_bytes(b''), 'garbage': lambda path: path.write_bytes(b'\x00\xffnot a file of ours' * 400),
         'half': half, 'cut short': cut_short, 'folder': make_folder, 'read-only': lambda path: path.chmod(0o444)}


class Files(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='FreeVideo 损坏 ', ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        errors = redirect_stderr(io.StringIO())
        self.said = errors.__enter__()
        self.addCleanup(errors.__exit__, None, None, None)

    def installation(self, name='engine'):
        """An installation whose compatibility setting is level 2 by hand, with one finished video in its history."""
        root = self.root / name
        root.mkdir(parents=True)
        (root / 'machine.json').write_text(json.dumps(IDENTITY), encoding='utf-8')
        history = resource_history.ResourceHistory(root / 'resource-history.sqlite3')
        history.finish(history.begin(IDENTITY, CONFIG, CANVAS), 'success')
        Store(root).set(IDENTITY, 2, False)
        return root


class CompatibilityFileTests(Files):
    def test_a_write_that_was_cut_short_is_finished_and_the_setting_kept(self):
        root = self.installation()
        path = root / 'compatibility.sqlite3'
        journal = cut_short(path)
        with closing(sqlite3.connect(compatibility._read_uri(path), uri=True)) as db:
            with self.assertRaisesRegex(sqlite3.OperationalError, 'readonly database'):     # what stopped the launcher
                db.execute('SELECT value FROM settings').fetchone()
        state = check_installation(root)
        self.assertEqual((state['level'], state['automatic'], state['available']), (2, False, True))
        self.assertNotIn('unreadable', state)
        self.assertFalse(journal.exists())
        self.assertEqual([item.name for item in root.glob('*.damaged-*')], [])

    def test_every_kind_of_unreadable_file_leaves_the_automatic_setting_and_a_video_possible(self):
        for number, (kind, spoil) in enumerate(KINDS.items()):
            with self.subTest(kind=kind):
                root = self.installation('engine-%d' % number)
                path = root / 'compatibility.sqlite3'
                before = path.read_bytes()
                spoil(path)
                state = check_installation(root)
                self.assertTrue(state['available'])
                self.assertEqual(state['level'], 2 if kind in ('cut short', 'read-only') else 0)
                compatibility.apply(dict(engine=dict(head_chunk=0, window_batch=4, head_parallelism=2)), state)
                kept = list(root.glob('compatibility.sqlite3.damaged-*'))
                self.assertEqual(len(kept), 1 if kind in ('garbage', 'half') else 0)
                if kind == 'garbage':
                    self.assertIn(b'not a file of ours', kept[0].read_bytes())
                    self.assertEqual(state['unreadable']['kept_as'], kept[0].name)
                if kind == 'read-only':
                    self.assertEqual(path.read_bytes(), before)
                if kind in ('empty', 'garbage', 'half'):
                    self.assertEqual(Store(root).set(IDENTITY, 3, True)['level'], 3)
                    self.assertEqual(check_installation(root)['level'], 3)

    def test_a_locked_file_is_left_alone_and_read_again_the_next_time(self):
        root = self.installation()
        path = root / 'compatibility.sqlite3'
        with closing(sqlite3.connect(path, isolation_level=None)) as other:
            other.execute('BEGIN EXCLUSIVE')
            state = check_installation(root, wait=.1)
            self.assertEqual((state['level'], state['unreadable']['reason']), (0, 'SQLITE_BUSY'))
            other.execute('ROLLBACK')
        self.assertEqual(check_installation(root)['level'], 2)
        self.assertEqual([item.name for item in root.glob('*.damaged-*')], [])

    def test_a_journal_that_another_program_holds_is_waited_out(self):
        """Security or backup software that has the journal open: SQLite can neither use it up nor delete it."""
        root = self.installation()
        journal = cut_short(root / 'compatibility.sqlite3')
        if os.name == 'nt':
            with journal.open('rb'):                # opened so, Windows does not let it be deleted
                state = check_installation(root, wait=.1)
        else:
            root.chmod(0o555)
            try:
                state = check_installation(root, wait=.1)
            finally:
                root.chmod(0o755)
        self.assertEqual((state['level'], state['available'], 'unreadable' in state), (0, True, True))
        self.assertTrue(journal.exists())
        self.assertEqual(check_installation(root)['level'], 2)
        self.assertEqual([item.name for item in root.glob('*.damaged-*')], [])

    def test_a_program_that_is_killed_while_it_writes_leaves_files_that_open(self):
        root = self.installation()
        for number in range(12):
            worker = subprocess.Popen([sys.executable, '-c', KILLED, str(root), json.dumps([IDENTITY, CONFIG, CANVAS])], cwd=SOURCE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
            self.assertEqual(worker.stdout.readline().strip(), b'ready')        # it writes from here on
            time.sleep(.005 * number)
            worker.kill()
            worker.wait(30)
            worker.stdout.close()
            state = check_installation(root)
            self.assertTrue(state['available'])
            self.assertNotIn('unreadable', state)
            resource_history.usable(root / 'resource-history.sqlite3').recover_pending()
        self.assertEqual([item.name for item in root.iterdir() if 'damaged' in item.name or 'second' in item.name], [])

    def test_a_row_that_cannot_be_understood_counts_as_none(self):
        root = self.installation()
        for value in ('{not json', '[]', '{}', 'null', '{"level": "2"}', '{"level": 2}', '{"level": 7, "automatic": true}', b'\xff\xfe{'):
            with self.subTest(value=value):
                with Store(root).transaction() as db:
                    db.execute('UPDATE settings SET value=CAST(? AS TEXT)', (value,))
                state = Store(root).status(IDENTITY)
                self.assertEqual(state['level'], 0)
                compatibility.apply(dict(engine=dict(head_chunk=0, window_batch=4, head_parallelism=2)), state)
                self.assertEqual(Store(root).set(IDENTITY, 1, True)['level'], 1)

    def test_an_interruption_waits_until_the_file_can_be_written(self):
        root = self.installation()
        Store(root).set(IDENTITY, 0, True)
        history = resource_history.ResourceHistory(root / 'resource-history.sqlite3', wait=.1)
        attempt = history.begin(IDENTITY, CONFIG, CANVAS)
        history.attach_worker(attempt, os.getpid(), phase='video')
        dead = patch.object(resource_history, 'process_state', return_value='dead')
        with closing(sqlite3.connect(root / 'compatibility.sqlite3', isolation_level=None)) as other:
            other.execute('BEGIN EXCLUSIVE')
            with dead:
                self.assertEqual(history.recover_pending(), [])
            history.begin(IDENTITY, CONFIG, CANVAS)         # the next video starts all the same
            other.execute('ROLLBACK')
        with dead:
            self.assertIn(attempt, history.recover_pending())
        self.assertEqual(Store(root).status(IDENTITY)['unknown_interruptions'], 1)


    def test_a_file_damaged_elsewhere_keeps_the_setting_that_can_still_be_read(self):
        root = self.installation()
        path = root / 'compatibility.sqlite3'
        with Store(root).transaction() as db:
            db.executemany('INSERT INTO incidents VALUES (?,?,?,?)', [(str(n), 'other', n, 'x' * 3000) for n in range(40)])
            page = db.execute("SELECT rootpage FROM sqlite_master WHERE name='incidents'").fetchone()[0]
            size = db.execute('PRAGMA page_size').fetchone()[0]
        with path.open('r+b') as file:
            file.seek((page - 1) * size)
            file.write(b'\xee' * size)
        row = dict(id='one', purpose='generation', worker=dict(pid=1), identity=IDENTITY, config={}, geometry={}, started=time.time())
        self.assertFalse(Store(root).incident(row, 'unknown_worker_exit'))
        self.assertEqual(len(list(root.glob('compatibility.sqlite3.damaged-*'))), 1)
        self.assertEqual((Store(root).status(IDENTITY)['level'], Store(root).status(IDENTITY)['automatic']), (2, False))
        self.assertTrue(Store(root).incident(row, 'unknown_worker_exit'))

    def test_a_sound_file_that_another_process_put_there_is_not_renamed(self):
        root = self.installation()
        path = root / 'compatibility.sqlite3'
        KINDS['garbage'](path)
        late = Store(root)
        self.assertTrue(Store(root).set(IDENTITY, 3, True))         # another process: renames it and begins a new one
        self.assertEqual(late._replace(), '')                       # this one had found it damaged before that
        self.assertEqual(Store(root).status(IDENTITY)['level'], 3)
        self.assertEqual(len(list(root.glob('compatibility.sqlite3.damaged-*'))), 1)

    def test_several_processes_that_find_it_damaged_make_one_new_file(self):
        code = ('import json, sys\nfrom freevideo_engine.compatibility import Store\n'
                'print("ready", flush=True); sys.stdin.readline()\nStore(sys.argv[1]).set(json.loads(sys.argv[2]), 3, True)\n')
        for number in range(3):
            root = self.installation('several-%d' % number)
            KINDS['garbage'](root / 'compatibility.sqlite3')
            workers = [subprocess.Popen([sys.executable, '-c', code, str(root), json.dumps(IDENTITY)], cwd=SOURCE, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1')) for _ in range(3)]
            for worker in workers:
                self.assertEqual(worker.stdout.readline().strip(), b'ready')
            for worker in workers:
                worker.stdin.write(b'\n')
                worker.stdin.flush()
            for worker in workers:
                _, error = worker.communicate(timeout=60)
                self.assertEqual(worker.returncode, 0, error.decode(errors='replace'))
            self.assertEqual(len(list(root.glob('compatibility.sqlite3.damaged-*'))), 1)
            self.assertEqual(Store(root).status(IDENTITY)['level'], 3)

    def test_a_file_another_process_only_looks_at_is_set_aside_a_moment_later(self):
        rename = Path.rename
        for refused in ('compatibility.sqlite3', 'compatibility.sqlite3-journal'):
            root, left = self.installation('looked-at-' + refused[-7:]), [2]
            path = root / 'compatibility.sqlite3'
            KINDS['garbage'](path)
            path.with_name(path.name + '-journal').write_bytes(b'what was there before')

            def looked_at(this, target):
                if this.name == refused and left[0]:
                    left[0] -= 1
                    raise PermissionError(13, 'in use')
                return rename(this, target)
            with self.subTest(refused=refused), patch.object(Path, 'rename', looked_at), patch.object(shared_file, 'windows', lambda: True):
                if refused == path.name:
                    self.assertEqual(Store(root).set(IDENTITY, 3, True)['level'], 3)
                    self.assertEqual(Store(root).status(IDENTITY)['level'], 3)
                else:               # SQLite itself may take the journal away first
                    self.assertTrue(compatibility.set_aside(path, lambda _: True))
                self.assertEqual(left, [0])
                self.assertEqual(len([one for one in root.glob('compatibility.sqlite3.damaged-*') if not one.name.endswith('-journal')]), 1)

    def test_a_file_that_is_being_renamed_is_written_a_moment_later(self):
        # Windows lets SQLite open it for reading only at that moment: a connection made so stands in for it.
        store, begin, tries = Store(self.root), Store._begin, []
        store.set(IDENTITY, 1, False)

        def moving(this):
            tries.append(1)
            if len(tries) < 3:
                with closing(sqlite3.connect('file:%s?mode=ro' % this.path.as_posix(), uri=True)) as db:
                    db.execute('BEGIN IMMEDIATE')
                    db.execute('CREATE TABLE other (one TEXT)')
            return begin(this)
        with patch.object(Store, '_begin', moving):
            store.set(IDENTITY, 2, True)
        self.assertEqual((len(tries), store.status(IDENTITY)['level']), (3, 2))
        self.assertEqual(list(self.root.glob('*.damaged-*')), [])
        with patch.object(Store, '_begin', lambda this: (_ for _ in ()).throw(sqlite3.OperationalError('disk I/O error'))), \
                self.assertRaises(sqlite3.OperationalError):
            store.set(IDENTITY, 3, True)        # any other error is told at once, as before

    def test_a_file_that_cannot_be_renamed_keeps_its_journal(self):
        root = self.installation()
        path = root / 'compatibility.sqlite3'
        KINDS['garbage'](path)
        journal = path.with_name(path.name + '-journal')
        journal.write_bytes(b'what was there before')
        rename = Path.rename

        def held(this, target):
            if this.name == refused:
                raise PermissionError(13, 'in use')
            return rename(this, target)
        for refused in (path.name, journal.name):
            with self.subTest(refused=refused), patch.object(Path, 'rename', held):
                self.assertIsNone(compatibility.set_aside(path, lambda _: True))
                self.assertEqual(sorted(item.name for item in root.glob('compatibility.sqlite3*') if not item.name.endswith('.lock')),
                                 [path.name, journal.name])
                self.assertEqual(journal.read_bytes(), b'what was there before')

    def test_a_level_shown_while_the_file_was_locked_does_not_replace_the_stored_one(self):
        root = self.installation()
        with closing(sqlite3.connect(root / 'compatibility.sqlite3', isolation_level=None)) as other:
            other.execute('BEGIN EXCLUSIVE')
            shown = check_installation(root, wait=.1)
            other.execute('ROLLBACK')
        self.assertEqual(shown['level'], 0)
        state = Store(root).set(IDENTITY, 0, True, shown=shown)             # only the switch was changed
        self.assertEqual((state['level'], state['automatic']), (2, True))
        self.assertEqual(Store(root).set(IDENTITY, 1, True, shown=shown)['level'], 1)
        self.assertEqual(Store(root).set(IDENTITY, 0, True, shown=state)['level'], 0)

    def test_a_file_that_stays_locked_is_waited_for_once(self):
        root = self.installation()
        with closing(sqlite3.connect(root / 'compatibility.sqlite3', isolation_level=None)) as other:
            other.execute('BEGIN EXCLUSIVE')
            asked, connect = [], sqlite3.connect
            def noted(*args, **options):
                asked.append(options['timeout'])
                return connect(*args, **options)
            with patch.object(sqlite3, 'connect', noted):
                for _ in range(5):
                    self.assertEqual(Store(root, wait=1.5).status(IDENTITY)['level'], 0)
            # What SQLite is asked for: how long that then lasts differs between computers.
            self.assertEqual(asked, [1.5, .2, .2, .2, .2])
            other.execute('ROLLBACK')


class HistoryFileTests(Files):
    def test_a_row_that_cannot_be_understood_stops_neither_the_window_nor_a_video(self):
        for column, value in (('owner_json', '{'), ('owner_json', '[]'), ('worker_json', '{'), ('observation_json', '{'),
                              ('identity_json', b'\xff\xfe'), ('details_json', '7')):
            with self.subTest(column=column, value=value):
                root = self.installation('%s-%d' % (column, len(list(self.root.iterdir()))))
                path = root / 'resource-history.sqlite3'
                history = resource_history.ResourceHistory(path)
                bad = history.begin(IDENTITY, CONFIG, CANVAS)
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute('UPDATE attempts SET %s=CAST(? AS TEXT), state=? WHERE id=?' % column,
                               (value, 'success' if column in ('observation_json', 'identity_json') else 'pending', bad))
                with patch.object(resource_history, 'process_state', return_value='dead'):
                    self.assertEqual(check_installation(root)['level'], 2)
                    history = resource_history.usable(path)
                    history.recover_pending()
                history.observations()
                history.requests(limit=8)
                history.attempts()
                history.finish(history.begin(IDENTITY, CONFIG, CANVAS), 'success')

    def test_several_processes_that_make_the_first_history_share_one(self):
        code = ('import json, sys\nfrom freevideo_engine import resource_history\nprint("ready", flush=True); sys.stdin.readline()\n'
                'history = resource_history.usable(sys.argv[1])\nhistory.finish(history.begin(*json.loads(sys.argv[2])), "success")\n')
        for number in range(6):
            path = self.root / ('first-%d' % number) / 'resource-history.sqlite3'
            path.parent.mkdir()
            workers = [subprocess.Popen([sys.executable, '-c', code, str(path), json.dumps([IDENTITY, CONFIG, CANVAS])], cwd=SOURCE,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1')) for _ in range(3)]
            for worker in workers:
                self.assertEqual(worker.stdout.readline().strip(), b'ready')
            for worker in workers:
                worker.stdin.write(b'\n')
                worker.stdin.flush()
            for worker in workers:
                _, error = worker.communicate(timeout=60)
                self.assertEqual(worker.returncode, 0, error.decode(errors='replace'))
            self.assertEqual([item.name for item in path.parent.iterdir()], [path.name])
            self.assertEqual(len(resource_history.ResourceHistory(path).attempts()), 3)

    def test_a_card_error_that_cannot_be_counted_now_is_counted_later(self):
        root = self.installation()
        Store(root).set(IDENTITY, 0, True)
        history = resource_history.ResourceHistory(root / 'resource-history.sqlite3')
        attempt = history.begin(IDENTITY, CONFIG, CANVAS)
        history.attach_worker(attempt, os.getpid(), phase='video')
        with patch.object(Store, '_connect', side_effect=sqlite3.OperationalError('database is locked')):
            history.finish(attempt, 'discarded', details=dict(kind='cuda_error', failed_phase='sample'))
        self.assertEqual(Store(root).status(IDENTITY)['level'], 0)
        with patch.object(resource_history, 'process_state', return_value='dead'):
            self.assertEqual(history.recover_pending(), [attempt])
            self.assertEqual(history.recover_pending(), [])
        self.assertEqual(Store(root).status(IDENTITY)['level'], 2)

    def test_a_video_that_is_over_stands_though_its_record_cannot_be_written(self):
        from freevideo_engine.adaptive import execute_attempts
        root = self.installation()
        history = resource_history.usable(root / 'resource-history.sqlite3')
        for fails in (False, True):
            history.wait, report = .1, {}
            with closing(sqlite3.connect(history.path, isolation_level=None)) as other:
                def launch(profile, attempt):
                    other.execute('BEGIN EXCLUSIVE')
                    resource_history.attach(history, attempt, os.getpid(), phase='video')
                    if fails:
                        raise ValueError('the real reason')
                    return {}, {}
                run = lambda: execute_attempts(history, IDENTITY, CONFIG, CANVAS, launch, validate=lambda *_: None, archive=lambda *_: None,
                                               report=report, persist=lambda: None, automatic=False)
                if fails:
                    self.assertRaisesRegex(ValueError, 'the real reason', run)
                else:
                    run()
                other.execute('ROLLBACK')
            self.assertIn('locked', report['resource_attempts'][0]['history_error'])

    def test_a_damaged_second_history_is_set_aside_too_and_its_interruptions_count(self):
        root = self.installation()
        Store(root).set(IDENTITY, 0, True)
        path = root / 'resource-history.sqlite3'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('UPDATE metadata SET version=99')
        spare = resource_history.second(path)
        spare.write_bytes(b'')
        history = resource_history.usable(path)
        self.assertEqual(history.path, spare)
        attempt = history.begin(IDENTITY, CONFIG, CANVAS)
        history.attach_worker(attempt, os.getpid(), phase='video')
        with patch.object(resource_history, 'process_state', return_value='dead'):
            self.assertEqual(check_installation(root)['unknown_interruptions'], 1)

    def test_every_kind_of_unreadable_history_leaves_the_window_and_a_recorded_video(self):
        for number, (kind, spoil) in enumerate(KINDS.items()):
            with self.subTest(kind=kind):
                root = self.installation('engine-%d' % number)
                path = root / 'resource-history.sqlite3'
                spoil(path)
                self.assertEqual(check_installation(root)['level'], 2)
                history = resource_history.usable(path)
                history.recover_pending()
                history.finish(history.begin(IDENTITY, CONFIG, CANVAS), 'success')
                self.assertEqual(len(history.attempts()), 2 if kind == 'cut short' else 1)
                self.assertEqual(len(list(root.glob('resource-history.sqlite3.damaged-*'))), kind in ('garbage', 'half'))
                self.assertEqual(history.path == path, kind in ('empty', 'garbage', 'half', 'cut short'))

    def test_a_history_of_a_newer_version_stays_and_the_video_is_recorded_beside_it(self):
        root = self.installation()
        path = root / 'resource-history.sqlite3'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('UPDATE metadata SET version=99')
        before = path.read_bytes()
        history = resource_history.usable(path)
        self.assertNotEqual(history.path, path)
        history.finish(history.begin(IDENTITY, CONFIG, CANVAS), 'success')
        self.assertEqual(path.read_bytes(), before)

    def test_only_a_damaged_file_is_set_aside_never_another_one_of_that_name(self):
        path = self.root / 'one.sqlite3'
        names = set()
        for number in range(3):
            path.write_bytes(b'%d' % number)
            names.add(compatibility.set_aside(path, lambda _: True))
        self.assertEqual(len(names), 3)
        self.assertEqual({(self.root / name).read_bytes() for name in names}, {b'0', b'1', b'2'})

    def test_two_damaged_at_the_same_moment_are_both_kept_each_with_its_journal(self):
        path = self.root / 'one.sqlite3'
        journal, names = path.with_name(path.name + '-journal'), []
        with patch.object(time, 'time_ns', return_value=7):
            for number in range(2):
                path.write_bytes(b'%d' % number)
                journal.write_bytes(b'journal %d' % number)
                names.append(compatibility.set_aside(path, lambda _: True))
                self.assertFalse(path.exists() or journal.exists())
        self.assertEqual(len(set(names)), 2, names)
        self.assertEqual([(self.root / name).read_bytes() for name in names], [b'0', b'1'])
        self.assertEqual([(self.root / (name + '-journal')).read_bytes() for name in names], [b'journal 0', b'journal 1'])

    def test_a_file_still_in_its_place_is_never_told_as_set_aside(self):
        path = self.root / 'one.sqlite3'
        path.write_bytes(b'new')
        (self.root / 'one.sqlite3.damaged-7').write_bytes(b'old')
        for said in (OSError('in use'), None):      # refused, and told as done though nothing moved
            with patch.object(time, 'time_ns', return_value=7), patch.object(Path, 'rename', side_effect=[said]):
                self.assertIsNone(compatibility.set_aside(path, lambda _: True))
            self.assertEqual((path.read_bytes(), (self.root / 'one.sqlite3.damaged-7').read_bytes()), (b'new', b'old'))


class Recorded:
    """The files below `root` that are opened, listed or asked for while it is active, whether they are there or not."""

    def __init__(self, root):
        self.root, self.active, self.seen = str(root), False, set()

    def add(self, path):
        if self.active and isinstance(path, (str, os.PathLike)):
            text = str(plain(os.path.abspath(os.fspath(path)))) if not isinstance(os.fspath(path), bytes) else ''      # without \\\\?\\
            if text.startswith(self.root + os.sep):
                self.seen.add(text)

    def __enter__(self):
        stat = os.stat
        self.stat = patch('os.stat', lambda path, *args, **kwargs: (self.add(path), stat(path, *args, **kwargs))[1])
        self.stat.start()
        self.active = True
        sys.addaudithook(lambda event, args: self.add(args[0]) if event in ('open', 'os.listdir', 'os.scandir') else None)
        return self

    def __exit__(self, *_):
        self.active = False
        self.stat.stop()


@unittest.skipIf(os.name != 'nt' and not hasattr(os, 'geteuid') or hasattr(os, 'geteuid') and os.geteuid() == 0, 'every file can be read')
class BeforeTheWindowTests(Files):
    BUILD = dict(schema=1, revision='a' * 40, built_at=1800000000, version='1', product_version='0.7.13', channel=launcher_update.CHANNEL,
                 repository=launcher_update.REPOSITORY)
    SPOILT = {'empty': b'', 'garbage': b'\x00\xff{' * 300, 'another shape': b'[1, "two", null]', 'a number': b'7',
              'other fields': b'{"installation": 7, "revision": [], "schema": {}, "root": 5, "source": 5, "setup": 3, "form": 1, "saved_at_ns": "x"}'}

    def world(self):
        """A home with a launcher, its settings and an installation that it opens."""
        home = Path(tempfile.mkdtemp(dir=self.root))
        engine, comfy, launcher = home / 'FreeVideo' / 'FreeVideo-engine', home / 'FreeVideo' / 'ComfyUI', home / 'FreeVideo-launcher'
        for folder in (engine, comfy, launcher / 'updates', home / 'documents'):
            folder.mkdir(parents=True)
        (comfy / 'main.py').write_text('')
        machine = dict(IDENTITY, ready=True, source=str(SOURCE), python=sys.executable, comfy_python=sys.executable, encoder='int8',
                       **{name: str(engine) for name in ('root', 'cache', 'base', 'checkpoint', 'comfy_root', 'vdn_root', 'model_paths', 'model_root')})
        (engine / 'launcher').mkdir()
        (engine / 'launcher' / installed_files.RECORD).write_text(json.dumps(dict(
            protocol=installed_files.PROTOCOL, engine_root=str(engine), files=str(comfy), source=str(SOURCE))), encoding='utf-8')
        (engine / 'machine.json').write_text(json.dumps(machine), encoding='utf-8')
        history = resource_history.ResourceHistory(engine / 'resource-history.sqlite3')
        history.finish(history.begin(IDENTITY, CONFIG, CANVAS), 'success')
        Store(engine).set(IDENTITY, 2, False)
        installation = dict(root=str(comfy), engine=str(engine), python=sys.executable, url='http://127.0.0.1:8188', source=str(SOURCE), ready=True)
        with self.environment(home):
            Settings(launcher, documents=home / 'documents').write(dict(comfy=str(comfy), engine=str(engine), new_comfy=False), 'en', installation)
        return home

    def environment(self, home):
        return patch.dict(os.environ, {'HOME': str(home), 'USERPROFILE': str(home), 'LOCALAPPDATA': str(home), 'TMPDIR': str(home),
                                       'FREEVIDEO_LAUNCHER_HOME': str(home / 'FreeVideo-launcher')})

    def open(self, home):
        """What the launcher does before its window: main() up to create_ui, and what the window shows first."""
        launcher = home / 'FreeVideo-launcher'
        ask = Mock(return_value=True)
        with self.environment(home), patch.object(launcher_update, 'current_build', return_value=dict(self.BUILD)), \
                patch.object(launcher_update.UpdateClient, 'run', return_value=None):
            os.environ.pop('FREEVIDEO_HOME', None)
            launcher_update.forward_approved(dict(self.BUILD), launcher, ask, ask)
            launcher_update.opened_under_update(launcher, ask)
            launcher_update.handed_over(dict(self.BUILD), launcher)
            session = Session(source=SOURCE, store=Settings(launcher, documents=home / 'documents'))
            session.tick()
            view = session.snapshot()
        return session, view

    def paths(self):
        home = self.world()
        with Recorded(home) as recorded:
            self.open(home)
        here = set()
        for text in recorded.seen:
            relative = Path(text).relative_to(home)
            # Names made for this one process, and the folders everything else is in.
            if not (relative.parts[:2] == ('FreeVideo-launcher', 'bridge') and len(relative.parts) > 2 or relative.suffix == '.tmp'):
                here.add(relative)
        leaves = sorted(path for path in here if not any(other != path and path in other.parents for other in here))
        # The files of an image model are looked at in one and the same way: one of each kind stands for them.
        alike = {}
        for path in leaves:
            alike.setdefault(tuple(path.suffixes[-2:]) if 'image_gen' in path.parts and path.name != 'owned-files.json' else path, path)
        folders = {folder for path in leaves for folder in path.parents if folder.name in ('launcher', 'kept', 'updates', 'models', 'image_gen')
                   or folder == Path('documents/FreeVideo')}
        return sorted({*alike.values(), *folders})

    def test_databases_that_stay_locked_hold_the_window_back_for_two_seconds_at_most(self):
        home = self.world()
        engine = home / 'FreeVideo' / 'FreeVideo-engine'
        history = resource_history.ResourceHistory(resource_history.second(engine / 'resource-history.sqlite3')).path
        self.open(home)         # what is loaded at the first opening only
        started = time.monotonic()
        self.open(home)
        usual, others = time.monotonic() - started, []
        for path in (engine / 'compatibility.sqlite3', engine / 'resource-history.sqlite3', history):
            others.append(sqlite3.connect(path, isolation_level=None))
            self.addCleanup(others[-1].close)
            others[-1].execute('BEGIN EXCLUSIVE')
        # Where the time goes, for the log of a computer nobody can look at afterwards.
        spent, asked, connect = [], [], sqlite3.connect

        def timed(owner, name):
            real = getattr(owner, name)

            def call(self, *args, **options):
                began = time.monotonic()
                try:
                    return real(self, *args, **options)
                finally:
                    spent.append((Path(self.path).name, round(time.monotonic() - began, 3)))
            return patch.object(owner, name, call)

        def noted(*args, **options):
            asked.append(options.get('timeout', 5))
            return connect(*args, **options)
        with timed(resource_history.ResourceHistory, '__init__'), timed(Store, 'status'), patch.object(sqlite3, 'connect', noted):
            started = time.monotonic()
            session, _ = self.open(home)
            held = time.monotonic() - started - usual
        began = time.monotonic()
        with closing(connect(engine / 'compatibility.sqlite3', timeout=.5, isolation_level=None)) as db:
            self.assertRaises(sqlite3.OperationalError, db.execute, 'BEGIN IMMEDIATE')
        print('three databases held: %.2f s longer than the usual %.2f s; %s; asked of SQLite %s; its 0.5 s last %.2f s here'
              % (held, usual, spent, [round(one, 3) for one in asked], time.monotonic() - began), flush=True)
        self.assertEqual(len(spent), 3, spent)
        self.assertLess(sum(asked), .7)         # half a second for the three together, not for each
        self.assertLess(held, 2)
        self.assertEqual(session.compatibility['unreadable']['reason'], 'SQLITE_BUSY')

    def test_whatever_file_is_spoilt_the_window_opens(self):
        paths = self.paths()
        names = {path.name for path in paths}
        if os.environ.get('SHOW'): print(*paths, sep='\n', file=sys.__stderr__)
        self.assertLessEqual({'compatibility.sqlite3', 'resource-history.sqlite3', 'machine.json', 'launcher.json'}, names, sorted(names))
        failed = []
        for path in paths:
            for kind in (*self.SPOILT, 'folder', 'no access'):
                home = self.world()
                target = home / path
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.is_dir():         # a file where the folder should be
                    if kind != 'garbage':
                        continue
                    shutil.rmtree(target)
                if kind == 'folder':
                    make_folder(target)
                elif kind == 'no access':
                    target.exists() or target.write_bytes(b'{}')
                    target.chmod(0)
                else:
                    target.write_bytes(self.SPOILT[kind])
                try:
                    session, _ = self.open(home)
                    # Without these three it is the setup page that opens: they say where the installation is.
                    if path.name not in ('machine.json', 'installation.json', 'launcher') and not (session.compatibility.get('available') and session.controller.selection):
                        failed.append('%s, %s: the installation was not found' % (path, kind))
                except Exception as error:
                    import traceback
                    last = traceback.extract_tb(error.__traceback__)[-1]
                    failed.append('%s, %s: %s at %s:%d' % (path, kind, type(error).__name__, Path(last.filename).name, last.lineno))
        self.assertEqual(failed, [], '\n'.join(failed))


if __name__ == '__main__':
    unittest.main()

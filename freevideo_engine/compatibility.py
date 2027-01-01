"""User-controlled workload compatibility after an unsettled GPU request.

An interrupted owner/worker pair is evidence of an unfinished request, not a
diagnosis of power, temperature, a bluescreen or a defective kernel. This state
never bans execution and never treats OOM or a normal cancellation as a crash.
"""
from contextlib import contextmanager, closing
import copy
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from urllib.parse import quote

from .long_paths import io_path, plain, PREFIX


LEVELS = (
    dict(level=0, en='Off · automatic performance', zh='关闭 · 自动性能'),
    dict(level=1, en='Light · the GPU handles a little less at a time', zh='轻度 · 显卡每次处理的数据减少一些', head=4),
    dict(level=2, en='Compatible · the GPU handles less at a time; slower', zh='兼容 · 显卡每次处理的数据更少，生成更慢', head=2),
    dict(level=3, en='Strong · the GPU handles the least at a time; slowest', zh='加强 · 显卡每次处理的数据最少，生成最慢', head=1),
)
RECOVERY_SUCCESSES = 3
# The level came back once and the interruptions returned: it is tried again, but only after this many completed
# generations, twice as many after each further return. An update starts over.
RETURNED_SUCCESSES = 10
RETURNED_MOST = 160
# An interruption whose cause is unknown leaves no sign that the wider work grouping was at fault,
# so one completed generation restores the previous level; a reported GPU error keeps the full streak.
UNEXPLAINED_INTERRUPTIONS = ('unfinished_request_after_owner_and_worker_exit', 'unknown_worker_exit')
SUCCESS_RECEIPTS = 64
AUTOMATIC = dict(level=0, automatic=True, notice=None)      # what holds without a stored setting


@lru_cache(maxsize=1)
def policy_revision():
    """Same identity in the frozen launcher and its deployed engine, without Torch.

    Build versions expire automatic settings on release upgrades; source hashes
    also cover a git checkout whose package version has not changed.
    """
    from . import __version__
    root = io_path(__file__).parent
    if getattr(sys, 'frozen', False) and getattr(sys, '_MEIPASS', None):
        root = io_path(Path(sys._MEIPASS) / 'engine-source' / 'freevideo_engine')
    digest = hashlib.sha256(__version__.encode('utf-8'))
    for name in ('compatibility.py', 'policy.py', 'resident_models.py', 'worker.py',
                 'runtime.py', 'attention.py', 'adaptive.py', 'resource_history.py'):
        digest.update(name.encode('utf-8'))
        # An incomplete install must not reuse another build's automatic cap.
        try:
            content = (root / name).read_bytes()
        except OSError:
            content = b'missing'
        digest.update(content.replace(b'\r\n', b'\n'))
    return digest.hexdigest()


def recovery_required(state):
    stored = state.get('recovery_required')
    if state.get('recovery_disabled'):
        return max(RETURNED_SUCCESSES, min(stored, RETURNED_MOST)) if type(stored) is int else RETURNED_SUCCESSES
    if stored in (1, RECOVERY_SUCCESSES):
        return stored
    reason = (state.get('trigger') or state.get('notice') or {}).get('reason')
    return 1 if reason in UNEXPLAINED_INTERRUPTIONS else RECOVERY_SUCCESSES


def current_settings(value):
    value = copy.deepcopy(value)
    revision = policy_revision()
    # Older releases only recorded the automatic checkbox. Preserve their
    # explicit opt-outs; new rows track manual choices independently of it.
    origin = value.get('origin', 'automatic' if value.get('automatic', True) else 'manual')
    manual_level = value.get('manual_level', value['level'] if origin == 'manual' else 0)
    if value.get('policy_revision') != revision:
        if origin == 'automatic' and value['level']:
            value['reset'] = dict(reason='policy_updated', previous_level=value['level'],
                                  previous_revision=value.get('policy_revision'), revision=revision,
                                  previous_trigger=value.get('trigger') or value.get('notice'))
            value['level'] = manual_level
            origin = 'manual' if manual_level else 'automatic'
        value['notice'] = None
        value.pop('trigger', None)
        for field in ('unknown_interruptions', 'consecutive_successes', 'recovery_disabled',
                      'last_counted_interruption', 'last_counted_batch', 'last_escalation', 'recovery',
                      'recovery_required'):
            value.pop(field, None)
    value.setdefault('unknown_interruptions', 0)
    value.setdefault('consecutive_successes', 0)
    value.setdefault('recovery_disabled', False)
    value.update(origin=origin, manual_level=manual_level, policy_revision=revision)
    return value


def own_way(row):
    """Whether a request was made in the fastest mode or with an acceleration beside the prepared weights. What that adds, and the
    memory it takes, are its own: only a device error speaks for other requests."""
    details = row.get('details')
    evidence = details.get('decision_evidence') if isinstance(details, dict) else None
    return isinstance(evidence, dict) and bool(evidence.get('fast_tier') or evidence.get('acceleration'))


def failure_evidence(details):
    # Bookkeeping must never turn a settled failure into another error.
    try:
        return _failure_evidence(details)
    except Exception:
        return None


def _failure_evidence(details):
    """What a discarded GPU failure leaves for diagnosis: fixed fields and numbers only.

    The attempt row is deleted when it is discarded, so a report taken after a
    later successful retry would otherwise show no more than the reason.
    """
    if not isinstance(details, dict):
        return None
    evidence = {}
    for key in ('failed_phase', 'completed_steps', 'slept_seconds'):
        value = details.get(key)
        if isinstance(value, str) and len(value) <= 64 or type(value) is int:
            evidence[key] = value
    chain = []
    for item in (details.get('exception') or [])[:3]:
        if not isinstance(item, dict):
            continue
        entry = {key: item[key] for key in ('exception_type', 'category') if isinstance(item.get(key), str)
                 and len(item[key]) <= 64}
        if type(item.get('error_code')) is int:
            entry['error_code'] = item['error_code']
        entry['frames'] = [{key: (str(frame[key]).replace('\\', '/').rsplit('/', 1)[-1] if key == 'file' else frame[key])
                            for key in ('file', 'function', 'line')
                            if isinstance(frame.get(key), (str, int)) and len(str(frame[key])) <= 96}
                           for frame in (item.get('frames') or [])[-4:] if isinstance(frame, dict)]
        chain.append(entry)
    if chain:
        evidence['exception'] = chain
    memory = details.get('memory')
    if isinstance(memory, dict):
        numbers = {key: value for key, value in memory.items() if type(value) is int}
        if numbers:
            evidence['memory'] = dict(list(numbers.items())[:16])
    return evidence or None


def device_key(identity):
    """Missing optional metadata disables compatibility, never invents a device."""
    if not isinstance(identity, dict):
        return None
    gpu = identity.get('gpu')
    uuid = (gpu.get('uuid') if isinstance(gpu, dict) else None) or identity.get('gpu_uuid')
    system = identity.get('system')
    if any(not isinstance(value, str) or not value.strip() for value in (uuid, system)):
        return None
    return hashlib.sha256(json.dumps([uuid, system]).encode()).hexdigest()


def unavailable():
    return dict(available=False, reason='device_identity_unavailable',
                level=0, automatic=False, notice=None, levels=LEVELS)


def damaged(error):
    """Whether SQLite says that the file itself is no database any more, not that it cannot be read just now."""
    code = getattr(error, 'sqlite_errorcode', None)
    return isinstance(error, sqlite3.Error) and type(code) is int and code & 0xff in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def set_aside(path, broken, begin=None):
    """Renames a damaged database, with its journal, so that a new one can take its place: nothing is deleted, nothing
    replaced. One process at a time, and only while broken(path) still says so: another may have put a sound file there
    since this one looked. begin(kept path) makes the new one while the others still wait. Returns the kept name, '' where
    the file is sound by now, None where it is still in its place (another program has it open). Windows refuses the new name
    also while another process only looks at the file, which is over in a moment: it is asked for a few times, .6 s in all."""
    from .locking import runtime_lock
    from .shared_file import patiently
    path = io_path(path)
    journal, kept = path.with_name(path.name + '-journal'), None
    try:
        with runtime_lock(path.with_name(path.name + '.lock'), inherit=False, wait_seconds=5):
            if not broken(path):
                return ''
            number = time.time_ns()         # the clock of Windows goes in steps of about 16 ms: a name may be taken
            while any(os.path.lexists(path.with_name('%s.damaged-%d%s' % (path.name, number, end))) for end in ('', '-journal')):
                number += 1
            kept = path.with_name('%s.damaged-%d' % (path.name, number))
            # The journal first: beside a new database SQLite would delete it.
            moved = journal.exists()
            if moved:
                patiently(lambda: journal.rename(kept.with_name(kept.name + '-journal')), tries=4)
            try:
                patiently(lambda: path.rename(kept), tries=4)
            except OSError:
                if moved:
                    kept.with_name(kept.name + '-journal').rename(journal)
                raise
            if begin is not None:
                begin(kept)
    except (OSError, ValueError, sqlite3.Error):        # BlockingIOError: another process is at it for long
        return kept.name if kept is not None and kept.exists() else None
    if not kept.exists():
        return None
    print('Damaged local database kept as %s; a new one is used.' % kept.name, file=sys.stderr)
    return kept.name


# When a wait for a locked file ran out, by path: what comes next in this process does not wait as long once more.
_BUSY = {}
BUSY_SECONDS = 60


def _read_uri(path, *, windows=None, mode='ro'):
    path = io_path(path, windows=windows)
    if str(path).startswith(PREFIX):
        # WindowsPath.as_uri treats the prefix as a UNC authority. Encode the
        # filename itself so SQLite receives it unchanged, still with mode=ro.
        return 'file:' + quote(str(path), safe='/:') + '?mode=' + mode
    return path.resolve().as_uri() + '?mode=' + mode


class Store:
    """The settings of this computer's cards. They only make work groups smaller: a file that cannot be read never stops a
    window from opening or a video from being made. A damaged file is set aside and a new one begun; one that is locked,
    read-only or out of reach is left as it is, and the automatic setting holds for that time."""

    def __init__(self, root, *, wait=10):
        self.path = Path(plain(root)) / 'compatibility.sqlite3'
        self.wait = wait            # seconds for another program that has the file locked

    def _connect(self, mode=None):
        """A connection (mode: 'ro' or 'rw', which make no file)."""
        path, now = io_path(self.path), time.monotonic()
        wait = min(self.wait, .2) if now - _BUSY.get(str(path), -BUSY_SECONDS) < BUSY_SECONDS else self.wait
        db = sqlite3.connect(str(path) if mode is None else _read_uri(self.path, mode=mode), uri=mode is not None,
                             timeout=wait, isolation_level=None)
        db.text_factory = lambda value: value.decode('utf-8', 'replace')    # a damaged row is no reason to read no other
        return db

    def _note(self, error):
        if getattr(error, 'sqlite_errorcode', 0) & 0xff == sqlite3.SQLITE_BUSY:
            _BUSY[str(io_path(self.path))] = time.monotonic()

    def _broken(self, path):
        try:
            with closing(self._connect('rw')) as db:
                return db.execute('PRAGMA quick_check').fetchone()[0] != 'ok'
        except sqlite3.Error as error:
            return damaged(error)

    def _replace(self):
        """set_aside, with the settings that can still be read of the damaged file in the new one."""
        def begin(kept):
            rows = []
            try:
                with closing(sqlite3.connect(_read_uri(kept), uri=True)) as old:
                    old.text_factory = lambda value: value.decode('utf-8', 'replace')
                    for row in old.execute('SELECT device, value FROM settings'):
                        rows.append(row)
            except sqlite3.Error:
                pass
            with closing(self._begin()) as db:
                db.executemany('INSERT OR REPLACE INTO settings VALUES (?,?)', rows)
                db.commit()
        return set_aside(self.path, self._broken, begin)

    def _begin(self):
        io_path(self.path).parent.mkdir(parents=True, exist_ok=True)
        db = self._connect()
        try:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS settings (device TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS incidents (id TEXT PRIMARY KEY, device TEXT NOT NULL, time REAL, value TEXT NOT NULL)')
        except BaseException:
            db.close()              # what was begun is rolled back
            raise
        return db

    @contextmanager
    def transaction(self):
        for left in (2, 1, 0):      # a damaged file that others look at too may be refused its new name for longer: what is set here is kept
            try:
                db = self._begin()
                break
            except sqlite3.Error as error:
                self._note(error)
                # While another program gives the file its new name, Windows lets SQLite open it for reading only: over in a moment.
                moving = getattr(error, 'sqlite_errorcode', 0) & 0xff == sqlite3.SQLITE_READONLY
                if not left or not (moving or damaged(error)):
                    raise
                time.sleep(.1) if moving else self._replace()
        try:
            with closing(db):
                try:
                    yield db
                    db.commit()
                except BaseException:
                    if db.in_transaction:
                        db.rollback()
                    raise
        except sqlite3.Error as error:
            if damaged(error):
                self._replace()
            raise

    @staticmethod
    def read_row(db, key):
        row = db.execute('SELECT value FROM settings WHERE device=?', (key,)).fetchone()
        return json.loads(row[0]) if row else dict(AUTOMATIC)

    @classmethod
    def usable_row(cls, db, key):
        """read_row; one that cannot be understood counts as none."""
        try:
            value = cls.read_row(db, key)
        except (ValueError, TypeError):
            return dict(AUTOMATIC)
        usable = (isinstance(value, dict) and type(value.get('level')) is int and 0 <= value['level'] <= 3
                  and type(value.get('automatic')) is bool)
        return value if usable else dict(AUTOMATIC)

    def _stored(self, key):
        """(the row, None), or (the automatic setting, why the file could not be read)."""
        def read(mode):
            with closing(self._connect(mode)) as db:
                return self.usable_row(db, key)
        try:
            try:
                return read('ro'), None
            except sqlite3.OperationalError as error:
                # A computer that went off in the middle of a write leaves a journal, and only a connection that may write
                # can finish that: read-only it is this error at every start.
                if getattr(error, 'sqlite_errorcode', 0) & 0xff != sqlite3.SQLITE_READONLY:
                    raise
                return read('rw'), None
        except (OSError, sqlite3.Error) as error:
            self._note(error)
            problem = dict(error=type(error).__name__, reason=getattr(error, 'sqlite_errorname', None))
            if damaged(error) and (kept := self._replace()) is not None:
                problem['kept_as'] = kept
                try:
                    return read('ro'), problem
                except (OSError, sqlite3.Error):
                    pass
            return dict(AUTOMATIC), problem

    @staticmethod
    def write_row(db, key, value):
        db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', (key, json.dumps(value)))

    def status(self, identity, *, persist=False):
        key = device_key(identity)
        if key is None:
            return unavailable()
        if not io_path(self.path).exists():
            return dict(current_settings(AUTOMATIC), levels=LEVELS, available=True,
                        recovery_successes_required=RECOVERY_SUCCESSES)
        value, problem = self._stored(key)
        selected = current_settings(value)
        if persist and selected != value and problem is None:
            try:
                with self.transaction() as db:
                    # Re-read under the lock so a concurrent user edit always wins.
                    selected = current_settings(self.usable_row(db, key))
                    self.write_row(db, key, selected)
            except (OSError, sqlite3.Error) as error:   # read, and not written: the next one does it
                self._note(error)
                problem = dict(error=type(error).__name__, reason=getattr(error, 'sqlite_errorname', None))
        return dict(selected, levels=LEVELS, available=True, recovery_successes_required=recovery_required(selected),
                    **({'unreadable': problem} if problem else {}))

    def set(self, identity, level, automatic, *, shown=None):
        """shown: the state the person chose from. Where that could not be read, its level was only the automatic one, and
        sent back unchanged it is not a choice: the stored one stays."""
        if type(level) is not int or not 0 <= level <= 3 or type(automatic) is not bool:
            raise ValueError('Compatibility level must be 0–3; automatic must be a boolean')
        key = device_key(identity)
        if key is None:
            return unavailable()
        with self.transaction() as db:
            value = current_settings(self.usable_row(db, key))
            if shown and shown.get('unreadable') and level == shown.get('level'):
                level = value['level']
            if value['origin'] == 'automatic' and value['level'] > 0 and level == value['level']:
                # The page sends the level along with the switch. A level raised by itself and sent back unchanged is not
                # a choice: only the switch changes, and the level still goes back after good generations or an update.
                value.update(automatic=automatic, notice=None, unknown_interruptions=0)
            else:
                value = dict(level=level, automatic=automatic, notice=None, origin='manual',
                             manual_level=level, policy_revision=policy_revision(),
                             unknown_interruptions=0, consecutive_successes=0, recovery_disabled=False)
            self.write_row(db, key, value)
        return dict(value, levels=LEVELS, available=True)

    def acknowledge(self, identity, notice_id):
        key = device_key(identity)
        if key is None:
            return unavailable()
        with self.transaction() as db:
            value = current_settings(self.usable_row(db, key))
            if value.get('notice') and value['notice']['id'] == notice_id:
                value['notice'] = None
            self.write_row(db, key, value)
        return dict(value, levels=LEVELS, available=True)

    def incident(self, row, reason, batch=None, evidence=None, again=False):
        """`again`: the same request already had its failure counted; kept as evidence, not counted twice. False where the
        file could not be written: the video that asks for it is made all the same."""
        # Only a launched video worker can be a load-related interrupted attempt.
        if row.get('purpose') != 'generation' or not row.get('worker'):
            return True
        key = device_key(row.get('identity'))
        if key is None:
            return True
        try:
            self._incident(key, row, reason, batch, evidence, again)
        except (OSError, sqlite3.Error) as error:
            self._note(error)
            print('Interruption not recorded: %s' % type(error).__name__, file=sys.stderr)
            return False
        return True

    def _incident(self, key, row, reason, batch, evidence, again):
        with self.transaction() as db:
            if db.execute('SELECT 1 FROM incidents WHERE id=?', (row['id'],)).fetchone():
                return
            value = current_settings(self.usable_row(db, key))
            revision = (row.get('details') or {}).get('compatibility_revision')
            incident = dict(id=row['id'], reason=reason, phase=row.get('phase'),
                config=row['config'], geometry=row['geometry'], diagnosis='unknown', time=time.time(),
                policy_revision=revision, applicable=revision == policy_revision(),
                counted=False, level_changed=False)
            own = own_way(row)
            if own:
                incident['fast_tier' if row['details']['decision_evidence'].get('fast_tier') else 'acceleration'] = True
            evidence = failure_evidence(evidence)
            if evidence:
                incident['evidence'] = evidence
            escalate = False
            # The card was lost because the computer slept: no evidence about this card and its settings.
            slept = reason in ('cuda_error', 'unknown_worker_exit') and bool((evidence or {}).get('slept_seconds'))
            if value['automatic'] and incident['applicable'] and not slept and not again:
                if reason == 'cuda_error':
                    escalate = True
                    incident['counted'] = True
                    value['unknown_interruptions'] = 0
                # One event may leave several unsettled requests: those recovered together count
                # once, and so does one that was already running at the last counted interruption.
                # A request is registered after recovery in the same call, often within one tick
                # of a coarse system clock, so an equal time counts.
                elif (reason in UNEXPLAINED_INTERRUPTIONS and not own
                        and row['started'] >= value.get('last_counted_interruption', 0)
                        and (batch is None or batch != value.get('last_counted_batch'))):
                    incident['counted'] = True
                    value['unknown_interruptions'] += 1
                    escalate = value['unknown_interruptions'] >= 2
                    if escalate:
                        value['unknown_interruptions'] = 0
                if incident['counted']:
                    value['last_counted_interruption'] = incident['time']
                    value['last_counted_batch'] = batch
                    value['consecutive_successes'] = 0
            if escalate:
                previous = value['level']
                # A level raised by a GPU error keeps its full streak when unexplained events raise it further.
                carried = previous > 0 and value['origin'] == 'automatic' and recovery_required(value) >= RECOVERY_SUCCESSES
                value['recovery_required'] = (min(2 * recovery_required(value), RETURNED_MOST) if value['recovery_disabled']
                                              else RETURNED_SUCCESSES if value.get('recovery')
                                              else 1 if reason in UNEXPLAINED_INTERRUPTIONS and not carried
                                              else RECOVERY_SUCCESSES)
                # Interruptions without a cause are often a restart or a power cut: one level at a time. A reported GPU error
                # goes to the compatible level at once.
                value['level'] = min(3, max(1 if reason in UNEXPLAINED_INTERRUPTIONS else 2, value['level'] + 1))
                incident['level_changed'] = value['level'] != previous
                value['origin'] = 'automatic'
                value['last_escalation'] = incident['time']
                if value.get('recovery'):
                    value['recovery_disabled'] = True       # it takes RETURNED_SUCCESSES or more from now on
                value.pop('reset', None)
                value['notice'] = dict(id=row['id'], level=value['level'], reason=reason,
                                      phase=row.get('phase'), diagnosis='unknown', policy_revision=revision)
                value['trigger'] = dict(value['notice'])
                if evidence:
                    value['trigger']['evidence'] = evidence
            db.execute('INSERT INTO incidents VALUES (?,?,?,?)', (row['id'], key, incident['time'], json.dumps(incident)))
            self.write_row(db, key, value)
            db.execute('DELETE FROM incidents WHERE device=? AND id NOT IN '
                       '(SELECT id FROM incidents WHERE device=? ORDER BY time DESC LIMIT 64)', (key, key))

    def success(self, row):
        """Account for one settled generation; the caller validates its outcome."""
        if row.get('purpose') != 'generation' or not row.get('worker'):
            return
        own = own_way(row)
        key = device_key(row.get('identity'))
        if key is None or not self.path.exists():
            # No state was ever stored here: no streak to clear, no level to restore.
            return
        with self.transaction() as db:
            # History and settings are separate databases. Retain a receipt so
            # retrying after a history commit failure cannot count success twice.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='successes'").fetchone():
                receipt = db.execute('SELECT value FROM successes WHERE id=?', (row['id'],)).fetchone()
                if receipt:
                    return json.loads(receipt[0])
            value = current_settings(self.read_row(db, key))
            revision = (row.get('details') or {}).get('compatibility_revision')
            # The switch only decides whether interruptions raise the level: one already raised goes back with it off too.
            if revision != policy_revision() or row['started'] < value.get('last_escalation', 0):
                return
            restoring = value['origin'] == 'automatic' and value['level'] > 0
            if not restoring and (own or not value['unknown_interruptions']):
                # The usual case: a success changes nothing, so nothing is written.
                return
            # The level slows these requests too, so they bring it back: someone who makes only such videos would keep it for
            # good. They say nothing about an interruption of the others (see incident).
            if not own:
                value['unknown_interruptions'] = 0
            recovery = None
            if restoring:
                value['consecutive_successes'] += 1
                required = recovery_required(value)
                if value['consecutive_successes'] >= required:
                    previous = value['level']
                    value['level'] = max(value['manual_level'], 2 if previous == 3 else 0)
                    if value['level'] < previous:
                        recovery = dict(id=row['id'], reason='consecutive_successes', previous_level=previous,
                                        level=value['level'], successes=required,
                                        policy_revision=revision, time=time.time())
                        value['recovery'] = recovery
                    if value['manual_level'] and value['level'] == value['manual_level']:
                        # Back on the level the user chose: it is their setting again.
                        value['origin'] = 'manual'
                    value['consecutive_successes'] = 0
                    if not value['level']:
                        value['notice'] = None
                    elif value.get('notice'):
                        value['notice']['level'] = value['level']
            result = dict(unknown_interruptions=value['unknown_interruptions'],
                          consecutive_successes=value['consecutive_successes'],
                          recovery_successes_required=recovery_required(value),
                          recovery_disabled=value['recovery_disabled'])
            if recovery:
                result['recovery'] = recovery
            self.write_row(db, key, value)
            db.execute('CREATE TABLE IF NOT EXISTS successes (id TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute('INSERT INTO successes VALUES (?,?)', (row['id'], json.dumps(result)))
            db.execute('DELETE FROM successes WHERE rowid NOT IN '
                       '(SELECT rowid FROM successes ORDER BY rowid DESC LIMIT ?)', (SUCCESS_RECEIPTS,))
            return result


def apply(profile, state):
    """Cap work grouping, never the request or backend; settings are explicit consent."""
    value = copy.deepcopy(profile)
    level = state['level']
    if type(level) is not int or not 0 <= level <= 3:
        raise ValueError('Invalid compatibility level')
    changes = {}
    if level:
        engine = value['engine']
        for name, cap in (('head_chunk', LEVELS[level]['head']), ('window_batch', 1), ('head_parallelism', 1)):
            prior = engine.get(name, 0 if name == 'head_chunk' else 1)
            selected = cap if prior == 0 else min(prior, cap)
            if selected != prior:
                engine[name] = selected
                changes['engine.'+name] = dict(before=prior, after=selected)
        if level == 3:
            for section in ('engine', 'decoder'):
                if value.get(section, {}).get('prefetch', True):
                    value.setdefault(section, {})['prefetch'] = False
                    changes[section+'.prefetch'] = dict(before=True, after=False)
        # Never let a policy copy or a saved profile silently undo the cap.
        if isinstance(value.get('policy'), dict):
            value['policy'].update(engine=copy.deepcopy(value['engine']), decoder=copy.deepcopy(value.get('decoder', {})))
    decision = dict(level=level, automatic=state['automatic'], changes=changes,
        reason='User compatibility setting; smaller work groups and optional serialized transfers. '
               'No power-spike or crash-prevention guarantee; geometry, steps and backend unchanged.',
        numerical_class='chunking-may-change-floating-point-results' if changes else 'unchanged')
    decision.update(unknown_interruptions=state.get('unknown_interruptions', 0),
                    consecutive_successes=state.get('consecutive_successes', 0),
                    recovery_successes_required=recovery_required(state),
                    recovery_disabled=state.get('recovery_disabled', False))
    for field in ('origin', 'policy_revision', 'reset', 'notice', 'trigger', 'recovery', 'unreadable'):
        if field in state:
            decision[field] = copy.deepcopy(state[field])
    if state.get('origin') == 'automatic' and level:
        decision['reason'] = ('Automatic compatibility after an unfinished request or reported GPU error '
                              'on this policy revision; the cause is unknown. Geometry, steps and backend unchanged.')
    if state.get('available') is False:
        decision.update(available=False, reason='Compatibility unavailable: device identity is missing; profile unchanged.')
    return value, decision


def installed_identity(root):
    try:
        machine = json.loads((io_path(root)/'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        # Setup may not yet have written this optional settings metadata.
        return {}
    if not isinstance(machine, dict):
        return {}
    gpu_uuid = machine.get('gpu_uuid')
    # OS is an installation property here, never a GPU probe.
    import platform
    return dict(gpu_uuid=gpu_uuid, system=platform.system())


def check_installation(root, *, wait=10, in_all=None):
    """Called at app startup, without querying or initializing a GPU. wait: as for Store, for each of the three files. in_all:
    seconds for the three together, by the clock, for a window that opens: SQLite adds up the pauses it asks for, and on
    Windows each of them lasts longer. Once they are over, a file still gets a short moment."""
    ends = time.monotonic() + (in_all or 0)

    def left():
        return wait if in_all is None else max(.05, min(wait, ends - time.monotonic()))
    root = io_path(root)
    identity = installed_identity(root)
    if device_key(identity) is None:
        return unavailable()
    history = root/'resource-history.sqlite3'
    from .resource_history import ResourceHistory, ResourceHistoryError, second
    for path in (history, second(history)):
        if path.is_file():
            try:
                ResourceHistory(path, wait=left()).recover_pending()
            except ResourceHistoryError as error:       # the next video settles it (resource_history.usable)
                print('Measurement history not read: %s' % error, file=sys.stderr)
    return Store(root, wait=left()).status(identity, persist=True)

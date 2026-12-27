"""FreeVideo.exe still opens after it was not closed in the usual way (Windows).

    python cut_short.py <case> <new work folder> <version>

version: a folder as for back_check.py. The installation is a stand-in without an engine whose compatibility level was set to 2 by hand;
the launcher opened is the real package. A process that writes to FreeVideo's own small databases with the version's own code is ended
in the middle, which leaves the journal of that write beside each of both files. First it is made sure that a reader is answered with
"attempt to write a readonly database" then: without that the files are not in the state this is about.

  new     cut      the window opens, the level is 2, the journals are gone and nothing was renamed
          held     the same, while another program has the journals open and lets nobody delete them: the window opens, nothing is renamed,
                   and once they are free the next double click finds level 2
          locked   another program has both files locked: the window opens, and afterwards the level is 2
  before  the control, the release before: what comes of it is only told. The last line is DONE.

Every opening says how long the window took; that decides nothing. Otherwise the last line is VERDICT: PASS, FAIL, NOT CLOSED or
CANNOT TELL; 0 for PASS or DONE."""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

import back_check
import first_click
from back_check import CannotTell, NotClosed

LEVEL = 2
NAMES = 'compatibility.sqlite3', 'resource-history.sqlite3'
PREPARE = back_check.FROZEN + '''
from freevideo_engine.compatibility import Store, device_key, installed_identity
from freevideo_engine.resource_history import ResourceHistory
import platform
engine, level = Path(sys.argv[4]), int(sys.argv[5])
if level >= 0:
    path = engine / 'machine.json'
    path.write_text(json.dumps(dict(json.loads(path.read_text(encoding='utf-8')), system=platform.system())), encoding='utf-8')
    ResourceHistory(engine / 'resource-history.sqlite3')
    Store(engine).set(installed_identity(engine), level, False)
print(device_key(installed_identity(engine)))'''
# Each file is written with the version's own transaction, more than memory holds, and this never comes to the end of it.
WRITES = back_check.FROZEN + '''
import time
from freevideo_engine.compatibility import Store
from freevideo_engine.resource_history import ResourceHistory
engine = Path(sys.argv[4])
with Store(engine).transaction() as one, ResourceHistory(engine / 'resource-history.sqlite3')._transaction() as two:
    for db in (one, two):
        db.execute('PRAGMA cache_size=1')
        db.execute('CREATE TABLE cut_short (value TEXT)')
        db.executemany('INSERT INTO cut_short VALUES (?)', [('x' * 4000,)] * 400)
    print('writing', flush=True)
    time.sleep(600)'''


def reader(path):
    return sqlite3.connect('file:%s?mode=ro' % str(path).replace('\\', '/').replace('%', '%25').replace('?', '%3f').replace('#', '%23'), uri=True, timeout=5)


class Files:
    def __init__(self, computer, version):
        self.computer, self.version, self.engine = computer, version, computer.place / 'FreeVideo-engine'
        self.paths = [self.engine / name for name in NAMES]
        self.key = self.code(LEVEL).splitlines()[-1].strip()

    def code(self, level):
        done = self.computer.code(self.version, PREPARE, self.engine, level)
        if done.returncode:
            raise CannotTell('the level was not set: ' + done.stderr[-1500:])
        return done.stdout

    def journals(self):
        return [path.with_name(path.name + '-journal') for path in self.paths]

    def level(self):
        """As any program reads it, without repairing anything."""
        try:
            with closing(reader(self.paths[0])) as db:
                row = db.execute('SELECT value FROM settings WHERE device=?', (self.key,)).fetchone()
            return json.loads(row[0])['level'] if row else 'no level is stored'
        except (sqlite3.Error, ValueError, KeyError) as error:
            return '%s: %s' % (type(error).__name__, error)

    def renamed(self):
        return [path.name for path in self.engine.glob('*.damaged-*')]

    def cut(self):
        """Ended by force in the middle of a write."""
        process = subprocess.Popen([sys.executable, '-X', 'utf8', '-B', '-c', WRITES, str(self.version.bundle),
                                    str(self.computer.launcher_of(self.version)), str(self.computer.home), str(self.engine)],
                                   env=self.computer.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        said = process.stdout.readline().strip()
        process.kill()
        error = process.communicate(timeout=60)[1].decode('utf-8', 'replace')
        if said != b'writing':
            raise CannotTell('the write did not begin: ' + error[-1500:])
        for path, journal in zip(self.paths, self.journals()):
            if not journal.is_file() or journal.stat().st_size <= 512:
                raise CannotTell('no journal was left beside ' + path.name)
            try:
                with closing(reader(path)) as db:
                    db.execute('SELECT count(*) FROM sqlite_master').fetchone()
            except sqlite3.OperationalError as refused:
                if 'readonly database' in str(refused):
                    print('   %s: %d bytes of journal are left; a reader is told: %s' % (path.name, journal.stat().st_size, refused), flush=True)
                    continue
                raise CannotTell('%s is refused for another reason: %s' % (path.name, refused))
            raise CannotTell(path.name + ' can be read: this is not the state it is about')


def double_click(computer, version, how):
    """(the window came, seconds). A message box instead of a window ends the wait."""
    began = time.monotonic()
    computer.icon(str(version.runs))()
    box = None
    while time.monotonic() - began < first_click.OPENS:
        if first_click.windows_now():
            took = time.monotonic() - began
            time.sleep(5)       # it settles
            stays = bool(first_click.windows_now())
            print('%s: the window came after %.1f s%s' % (how, took, '' if stays else ' AND WAS GONE 5 s LATER'), flush=True)
            return stays, took
        boxes = [title for title in first_click.boxes() if title.strip()]
        box = (box or time.monotonic()) if boxes else None
        if box and time.monotonic() - box > 10:
            print('%s: no window, a message: %s' % (how, boxes), flush=True)
            return False, None
        time.sleep(.2)
    print('%s: NO WINDOW in %d s; messages: %s' % (how, first_click.OPENS, first_click.boxes()), flush=True)
    return False, None


def new(computer, version, files):
    kept = lambda: (files.level(), [item.name for item in files.journals() if item.exists()], files.renamed())
    good = (LEVEL, [], [])

    files.cut()
    came, _ = double_click(computer, version, 'cut')
    computer.check('after a write that was cut short the window opens', came)
    computer.check('  the level is still %d, the journals are gone, nothing was renamed' % LEVEL, kept() == good, kept())
    first_click.nothing_runs(computer)

    files.cut()
    # Python opens a file so that others may read and write it and may not delete it, as a scanner or a program that copies files does.
    holds = [journal.open('rb') for journal in files.journals()]
    try:
        for journal in files.journals() if os.name == 'nt' else ():
            try:
                journal.unlink()
            except PermissionError:
                continue
            raise CannotTell('the journal could be deleted while it was held')
        came, _ = double_click(computer, version, 'held')
        computer.check('while another program holds the journals the window opens', came)
        computer.check('  nothing was renamed', not files.renamed(), files.renamed())
        first_click.nothing_runs(computer)
    finally:
        for file in holds:
            file.close()
    came, _ = double_click(computer, version, 'free again')
    computer.check('once they are free the window opens', came)
    computer.check('  the level is still %d, the journals are gone, nothing was renamed' % LEVEL, kept() == good, kept())
    first_click.nothing_runs(computer)

    locks = [sqlite3.connect(str(path), isolation_level=None) for path in files.paths]
    try:
        for db in locks:
            db.execute('BEGIN EXCLUSIVE')
        came, _ = double_click(computer, version, 'locked')
        computer.check('while another program has both files locked the window opens', came)
        first_click.nothing_runs(computer)
    finally:
        for db in locks:
            db.close()
    computer.check('  the level is still %d, nothing was renamed' % LEVEL, kept() == good, kept())


def main():
    case, work, folder = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
    if os.name != 'nt' and not os.environ.get('CUT_SHORT_TRIAL'):
        raise SystemExit('Windows only')
    if case not in ('new', 'before') or work.exists():
        raise SystemExit(__doc__)
    work.mkdir(parents=True)
    computer = icons = None
    try:
        version = back_check.Version(folder, work)
        computer = back_check.Computer(work)
        (work / 'Downloads').mkdir()
        version.runs = Path(shutil.copy2(version.launcher, work / 'Downloads' / back_check.LAUNCHER))
        made = computer.code(version, back_check.INSTALL, version.update, computer.place, back_check.free_port())
        if made.returncode:
            raise CannotTell('the stand-in installation was not made: ' + made.stderr[-1500:])
        icons = json.loads(made.stdout.splitlines()[-1])
        files = Files(computer, version)
        # The first start of a version does more than the later ones: it is over before anything is measured or broken.
        came, _ = double_click(computer, version, 'as it is')
        if not came or files.level() != LEVEL:
            raise CannotTell('%s does not open before anything is wrong; level: %s' % (version.name, files.level()))
        first_click.nothing_runs(computer)
        if case == 'before':
            files.cut()
            came, _ = double_click(computer, version, 'cut')
            if came:
                raise CannotTell('%s opens as well: this does not show what it is about' % version.name)
            verdict = 'DONE: %s does not open after a write that was cut short' % version.name
        else:
            new(computer, version, files)
            verdict = 'VERDICT: ' + ('FAIL' if computer.failed else 'PASS')
    except NotClosed as error:
        verdict = 'VERDICT: %s' % error
    except CannotTell as error:
        verdict = 'VERDICT: CANNOT TELL, %s' % error
    except Exception:       # noqa: BLE001
        import traceback
        traceback.print_exc()
        verdict = 'VERDICT: CANNOT TELL'
    finally:
        if computer is not None:
            try:
                computer.close()
            except Exception as error:      # noqa: BLE001
                print('NOTE not closed in the end:', error, flush=True)
            for path in sorted(computer.home.rglob('*.log')):
                print('---', path.name, path.read_text(encoding='utf-8', errors='replace')[-3000:], flush=True)
        for icon in icons or ():
            Path(icon).unlink(missing_ok=True)
    print(verdict, flush=True)
    return 0 if verdict == 'VERDICT: PASS' or verdict.startswith('DONE') else 1


if __name__ == '__main__':
    sys.exit(main())

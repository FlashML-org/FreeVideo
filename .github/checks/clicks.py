"""A person at a Windows computer: opens files with a double click, answers the launcher's questions, and sees which version runs.

Used by version_question.py and icon_question.py. The computer itself (a launcher folder of its own, a stand-in installation without an
engine, the real packages) is back_check.py's. The words on the keys are read from the code of the very version that asks, for the language
given; dialog.ps1 finds and presses them.

Which version runs is told by three things together, for ten seconds without a break: every launcher process that runs was started after the
click, from the expected file, whose bytes are that version's; and updates/versions.json was written since and names that version as
the one that ran last. A window alone proves nothing.

Only processes that carry this check's own launcher folder in their environment are counted; each is recorded with its id and start time
when it is found, and nothing else is ended. Nothing is deleted."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

from back_check import FROZEN, INSTALL, OPENS, CannotTell, Computer, NotClosed, free_port, name_of, sha

HERE = Path(__file__).resolve().parent
STEADY = 10         # seconds a version must run on its own before it counts as the one that opened
QUIET = 45          # seconds without any launcher after which nothing more is to come
ASKS = 180          # seconds from the click to the question: a one-file launcher unpacks itself first

# The person's language, saved as the launcher saves it.
LANGUAGE = FROZEN + '''
from freevideo_engine.launcher_settings import Store
store = Store(home); saved = store.read()
store.write({k: v for k, v in saved.items() if k not in ('language', 'installation', 'setup', 'saved_at_ns')}, sys.argv[4], saved['installation'])
print(json.dumps(store.read().get('language')))'''
# What this version's own code writes into the question. The language is chosen here by the rule of _ask_version, which is what is replaced.
WORDS = FROZEN + '''
which, old, new, language = sys.argv[4:8]
from freevideo_engine import modern_launcher as m
zh = language.lower().startswith('zh')
m.launcher_open = lambda name: False
m._ask_version = lambda old, new, write: (write(lambda en, cn: (cn if zh else en).format(old=old, new=new)), False)
print(json.dumps(getattr(m, which)(old, new)[0]))'''


class Red(Exception):
    """Something that must be there is not: the walk cannot go on. Already said by a check."""


def throwaway():
    if os.name != 'nt' or os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise SystemExit('This moves the mouse, writes the desktop icon and installs into the Python that runs it: only on a Windows runner that is thrown away.')


def new_folder(path):
    path = Path(path).resolve()
    if path.exists() and any(path.iterdir()):
        raise SystemExit('the work folder must be new')
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def arrived(path):
    """When a file came to this computer, as launcher_update._arrived tells it."""
    found = os.stat(path)
    return getattr(found, 'st_birthtime', found.st_ctime)


def same(first, second):
    try:
        return os.path.samefile(first, second)
    except OSError:
        return os.path.normcase(first) == os.path.normcase(second)


class Person(Computer):
    def __init__(self, work, language):
        super().__init__(work)
        self.work, self.language, self.recorded = work, language, {}
        self.downloads, self.screens = work / 'Downloads', work / 'screens'
        for folder in (self.downloads, self.screens):
            folder.mkdir()
        self.since, self.noted, self.step = 0, 0, 0

    # --- what runs -------------------------------------------------------------------------------------------------------------

    def launchers(self):
        import psutil
        rows = []
        for process in super().launchers():
            try:
                self.recorded.setdefault((process.pid, process.create_time()), process.exe())
                rows.append(process)
            except (psutil.Error, OSError):
                pass
        return rows

    def running(self):
        """The launcher files that run now, each with the earliest start of its processes."""
        import psutil
        found = {}
        for process in self.launchers():
            try:
                path = process.exe()
                if Path(path).name.lower().startswith('freevideo'):
                    found[path] = min(found.get(path, float('inf')), process.create_time())
            except (psutil.Error, OSError):
                pass
        return found

    def close(self):
        """End what was recorded: by id and start time (psutil refuses an id that belongs to another process by now)."""
        import psutil
        for _ in range(5):      # one opens another: until none is left
            self.launchers()
            rows = []
            for pid, started in list(self.recorded):
                try:
                    process = psutil.Process(pid)
                    if process.create_time() == started:
                        rows.append(process)
                        process.kill()
                    else:
                        del self.recorded[pid, started]
                except psutil.NoSuchProcess:
                    del self.recorded[pid, started]
                except psutil.Error:
                    pass
            psutil.wait_procs(rows, timeout=20)
            time.sleep(1)
            if not self.launchers():
                self.all_closed()
                return
        raise NotClosed('NOT CLOSED, a launcher could not be ended')

    # --- what a person does ----------------------------------------------------------------------------------------------------

    def download(self, version, name):
        """The published file of a version, fetched now under this name. A name used before would get the old file's date from Windows."""
        path = self.downloads / name
        if path.exists():
            raise CannotTell('%s is there already' % name)
        shutil.copyfile(version.launcher, path)
        return path

    def later(self, path, newer):
        """The question depends on which file came first, so that must be true before it is asked for."""
        if not arrived(path) > arrived(newer):
            raise CannotTell('%s did not come here after %s: %s, %s' % (path.name, newer, arrived(path), arrived(newer)))

    def mark(self):
        if self.running():
            raise CannotTell('a launcher is still open: %s' % self.running())
        self.since, self.noted = time.time() - 1, self.noted_at()

    def click(self, path):
        self.mark()
        self.icon(str(path))()      # os.startfile: what a double click in Explorer calls, for a file and for an icon

    def shell(self, *arguments, limit):
        """dialog.ps1 in Windows PowerShell 5.1. Without the module list of the PowerShell 7 that runs the job, which 5.1 cannot load,
        and without this check's launcher folder, by which launchers are told."""
        out = self.logs / ('dialog %02d.json' % self.step)
        env = {key: value for key, value in os.environ.items() if key.upper() not in ('PSMODULEPATH', 'FREEVIDEO_LAUNCHER_HOME')}
        program = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        try:
            done = subprocess.run([str(program), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(HERE / 'dialog.ps1'),
                                   *map(str, arguments), '-Result', str(out)], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=limit)
        except subprocess.TimeoutExpired:
            return dict(done=False, why='dialog.ps1 did not end in %d s' % limit)
        try:
            row = json.loads(out.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            row = dict(why='dialog.ps1 left no answer: ' + (done.stderr or done.stdout).decode('utf-8', 'replace')[-600:])
        return dict(row, done=done.returncode == 0 and row.get('done') is True)

    def screen(self, how):
        self.step += 1
        return self.screens / ('%02d %s.png' % (self.step, how))

    def picture(self, how):
        path = self.screen(how)
        row = self.shell('-Press', 'picture', '-Picture', path, limit=90)
        print('   picture', path.name if row['done'] else 'not made: %s' % row.get('why'), flush=True)

    def words(self, version, which, old, new):
        done = self.code(version, WORDS, which, old, new, self.language)
        if done.returncode or not done.stdout.strip():
            raise CannotTell('the words of %s were not read from %s: %s' % (which, version.name, done.stderr[-1200:]))
        row = json.loads(done.stdout.splitlines()[-1])
        if not isinstance(row, dict) or not all(row.get(name) for name in ('title', 'text', 'check', 'accept', 'reject')):
            raise CannotTell('%s of %s has no such words: %s' % (which, version.name, row))
        path = self.logs / ('words %s %s.json' % (version.name, which))
        path.write_text(json.dumps(row, ensure_ascii=False), encoding='utf-8')
        print('   %s asks: %s [ ] %s | %s | %s' % (version.name, row['title'], row['check'], row['reject'], row['accept']), flush=True)
        return path

    def question(self, how, words, asks, press, tick=False):
        """The file `asks` shows the question of these words, and `press` (accept, reject, close) is pressed in it."""
        path = self.screen(how)
        row = self.shell('-Press', press, '-Exe', asks, '-Words', words, '-Picture', path, '-Seconds', ASKS, *(['-Tick'] if tick else []), limit=ASKS + 120)
        if not self.check('%s: the question is there, and %s%s is pressed' % (how, 'the box and ' if tick else '', press), row['done'], row):
            raise Red(how)
        if tick and row.get('ticked') is not True:
            self.check('%s: the box is ticked' % how, False, row)
            raise Red(how)
        if not (row['title_seen'] and row['text_seen']):
            print('   NOTE the keys and the box were read, the words above them were not (title %s, text %s): look at the picture' % (row['title_seen'], row['text_seen']), flush=True)

    # --- what happened ---------------------------------------------------------------------------------------------------------

    def runs(self, how, version, file, limit=OPENS):
        """Exactly this version runs, from this file, opened by the last click: see the top of this file."""
        end, alive, steady, now, why = time.monotonic() + limit, time.monotonic(), None, {}, 'not in %d s' % limit
        while time.monotonic() < end:
            now = self.running()
            if now:
                alive = time.monotonic()
            elif time.monotonic() - alive > QUIET:
                why = 'no launcher runs any more'
                break
            good = (bool(now) and all(same(path, file) and started >= self.since for path, started in now.items())
                    and self.noted_at() > self.noted and self.ledger().get('last') == version.revision)
            steady = (steady or time.monotonic()) if good else None
            if steady and time.monotonic() - steady >= STEADY:
                break
            time.sleep(.5)
        else:
            steady = None
        right = bool(steady) and time.monotonic() - steady >= STEADY and sha(file) == version.sha
        self.picture(how)
        facts = dict(why=why, runs=now, wanted=str(file), noted_since=self.noted_at() > self.noted, last=self.ledger().get('last'), wanted_revision=version.revision)
        if not self.check('%s: %s runs, from %s' % (how, version.name, str(file).replace(str(self.work), '...')), right, facts):
            raise Red(how)

    def nothing(self, how, seconds=20):
        """The question was closed: no launcher is left, and none comes."""
        end, quiet = time.monotonic() + 90, None
        while time.monotonic() < end:
            quiet = (quiet or time.monotonic()) if not self.running() else None
            if quiet and time.monotonic() - quiet >= seconds:
                break
            time.sleep(.5)
        if not self.check('%s: nothing opens' % how, bool(quiet) and time.monotonic() - quiet >= seconds, self.running()):
            raise Red(how)

    def note(self, name):
        try:
            return json.loads((self.home / 'updates' / name).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None

    def install(self, version, file):
        """The stand-in installation of this version, made from this file, in the person's language; opened once."""
        version.runs = file
        made = self.code(version, INSTALL, version.update, self.place, free_port())
        if made.returncode:
            raise CannotTell('the stand-in installation was not made: ' + made.stderr[-1500:])
        self.icons = json.loads(made.stdout.splitlines()[-1])
        done = self.code(version, LANGUAGE, self.language)
        chosen = json.loads(done.stdout.splitlines()[-1]) if done.returncode == 0 and done.stdout.strip() else None
        if not isinstance(chosen, str) or chosen.lower().startswith('zh') != self.language.lower().startswith('zh'):
            raise CannotTell('the language was not taken: %s %s' % (chosen, done.stderr[-800:]))
        self.click(file)
        self.runs('the first start', version, file)
        self.close()


class Watch(threading.Thread):
    """Keeps the first content a short-lived file had: the version that opens reads the note and takes it away."""

    def __init__(self, path):
        super().__init__(daemon=True)
        self.path, self.found, self.over = path, None, threading.Event()

    def __enter__(self):
        if self.path.exists():
            raise CannotTell('%s is there before anything was pressed' % self.path.name)
        self.start()
        return self

    def run(self):
        while self.found is None and not self.over.wait(.05):
            try:
                self.found = json.loads(self.path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                pass

    def __exit__(self, *error):
        self.over.set()
        self.join(5)


def walk(person, versions, steps):
    """Runs `steps`, closes everything, and ends with the verdict: anything but PASS is red."""
    verdict = 'CANNOT TELL'
    try:
        steps()
        verdict = 'FAIL' if person.failed else 'PASS' if person.told else 'CANNOT TELL'
    except Red as error:
        print('STOPPED after', error, flush=True)
        verdict = 'FAIL'
    except CannotTell as error:
        print('STOPPED', error, flush=True)
        verdict = 'FAIL' if person.failed else 'CANNOT TELL'
    finally:
        print('the last version noted:', name_of(versions, person.ledger().get('last')), flush=True)
        try:
            person.close()
        except CannotTell as error:
            print(error, flush=True)
            verdict = 'CANNOT TELL'
    for text in person.failed:
        print('failed:', text)
    print('VERDICT:', verdict, flush=True)
    return 0 if verdict == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(__doc__)

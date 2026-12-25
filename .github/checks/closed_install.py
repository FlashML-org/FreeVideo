"""The first installation is cut off midway, without any question, and goes on when FreeVideo is opened again (Windows).

    python closed_install.py <window|engine> <engine source> <new work folder> [<FreeVideo.exe>]

  window   The launcher itself. "Install" is pressed on its first page. Once the first download is in place and the environment of the page
           is not, the launcher's processes are ended (as the task manager or a power cut would). It is opened again and the installation
           is gone on with from its page: the environment gets finished, in the same folder, without the first download being fetched
           again, and the engine's installation begins. There is no graphics card here, so that one must stop, and name the driver.
  engine   What the launcher has started behind the page. Its process is ended while packages are installed: the installation goes on
           without it. Then the installation itself is ended with everything it runs, as when the computer is switched off: it is told as
           failed, not as running. Started again as the launcher does it, it comes to its end. Only what needs a graphics card is
           replaced (whole_install.py, beside this file).

Needs: a Windows runner that is thrown away; psutil and the packages of the page's own Python; for `window` a desktop and card.ps1 beside
this file. No administrator. Downloads: `window` some 100 MB, `engine` a whole environment with PyTorch, some GB. Limits: 15 minutes for
each installation of `window`, 30 for that of `engine`.
Can not show: closing the window with its X, where the launcher asks first; a real loss of power (what Windows had not written yet); the
models.

Pictures are in <work folder>/screens. The last line is VERDICT: PASS, FAIL or CANNOT TELL; the exit code is 0 for PASS alone."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
DRIVER = 'nvidia-smi is missing'        # the engine's own words on a computer without a card (freevideo_engine/system.py)
KEYS = ('Install', 'Check & resume', 'Retry installation', 'Retry failed step', 'Retry', 'Continue')      # by which a person can go on
bad, told = [], 0


class CannotTell(Exception):
    pass


class Red(Exception):
    """Something that must be there is not, and the check can not go on. Already said."""


def check(name, good, *facts):
    global told
    told += 1
    print('OK ' if good else 'BAD', name, *([] if good else [str(fact)[-2500:] for fact in facts]), flush=True)
    if not good:
        bad.append(name)
    return good


def must(name, good, *facts):
    if not check(name, good, *facts):
        raise Red(name)


def until(ready, seconds, every=.1):
    end = time.monotonic() + seconds
    while not (found := ready()):
        if time.monotonic() > end:
            return None
        time.sleep(every)
    return found


def stamp(path):
    try:
        row = path.stat()
        return row.st_size, row.st_mtime_ns
    except OSError:
        return None


# ---- window ---------------------------------------------------------------------------------------------------------------------

class Launcher:
    """FreeVideo.exe in folders of its own, as it runs for a person."""

    def __init__(self, exe, base, screens):
        from freevideo_engine import installed_files
        from freevideo_engine.launcher_settings import Store
        from freevideo_engine.long_paths import plain
        self.base, self.screens, self.step = base, screens, 0
        self.home, self.documents, self.destination = base / 'launcher', base / 'Documents', base / 'My FreeVideo'
        for folder in (self.home, self.documents, base / 'Temp', base / 'app'):
            folder.mkdir(parents=True)
        self.file = base / 'app' / 'FreeVideo.exe'
        shutil.copyfile(exe, self.file)
        self.engine = Path(plain(installed_files.chosen(str(self.destination))[1]))
        # The folder a person would choose with the mouse, kept as the launcher keeps it. English, for the words on the keys.
        Store(self.home, documents=self.documents).write(dict(destination=str(self.destination)), 'en')
        self.uv, self.receipt = self.engine / 'tools/uv.exe', self.engine / 'envs/page/freevideo-page.json'
        gone = re.compile(r'^(freevideo_|cuda_|python|uv_|pip_|qt_|virtual_env|conda)', re.I)      # nothing of the job reaches it
        self.env = {key: value for key, value in os.environ.items() if not gone.match(key)}
        self.env.update(FREEVIDEO_LAUNCHER_HOME=str(self.home), FREEVIDEO_DOCUMENTS_HOME=str(self.documents), TEMP=str(base / 'Temp'), TMP=str(base / 'Temp'))

    def processes(self):
        import psutil
        rows = []
        for process in psutil.process_iter():
            try:
                if os.path.samefile(process.exe(), self.file):
                    rows.append(process)
            except (psutil.Error, OSError, ValueError):
                pass
        return rows

    def open(self):
        if self.processes():
            raise CannotTell('a launcher is still open')
        subprocess.Popen([str(self.file)], cwd=str(self.base), env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def end(self):
        """Its own processes alone, at once and without a word to them. What it had started is left to itself."""
        import psutil
        for _ in range(20):
            rows = self.processes()
            if not rows:
                return
            for process in rows:
                try:
                    process.kill()
                except psutil.Error:
                    pass
            psutil.wait_procs(rows, timeout=10)
        raise CannotTell('the launcher could not be ended')

    def press(self, key, seconds=120):
        """The key is clicked once it is in sight: card.ps1's answer."""
        self.step += 1
        name = '%s %02d' % (self.base.name, self.step)
        words, out = self.base / ('words %02d.json' % self.step), self.base / ('answer %02d.json' % self.step)
        words.write_text(json.dumps(dict(until=key, names=list(KEYS), press=key)), encoding='utf-8')
        env = {key: value for key, value in os.environ.items() if key.upper() != 'PSMODULEPATH'}
        program = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        done = subprocess.run([str(program), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(HERE / 'card.ps1'), '-Exe', str(self.file),
                               '-Words', str(words), '-Picture', str(self.screens / (name + '.png')), '-Result', str(out), '-Seconds', str(seconds)],
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=seconds + 180)
        try:
            row = json.loads(out.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            raise CannotTell('card.ps1 left no answer: ' + (done.stderr or done.stdout).decode('utf-8', 'replace')[-800:]) from None
        row['done'] = row.get('done') is True and done.returncode == 0
        return row

    def goes_on(self):
        """Whether an installation is at work or has come further, whoever began it."""
        return self.receipt.is_file() or any(path.name.lower() in ('uv.exe', 'python.exe', 'curl.exe') for path in self.programs())

    def programs(self):
        """The programs that run from its folders, the launcher aside."""
        import psutil
        found = []
        for process in psutil.process_iter():
            try:
                path = Path(process.exe())
                if path.is_relative_to(self.base) and not os.path.samefile(path, self.file):
                    found.append(path)
            except (psutil.Error, OSError, ValueError):
                pass
        return found


def cut_off(exe, work, screens):
    """An installation begun with the key, and the launcher ended while its environment is made."""
    for number in (1, 2):
        one = Launcher(exe, work / ('try %d' % number), screens)
        one.open()
        row = one.press('Install')
        if not row['done']:
            raise CannotTell('"Install" could not be pressed on the first page: %s' % row)
        # The first download is there; the second time already at the first sign of the folder.
        began = until(lambda: one.uv.is_file() if number == 1 else one.engine.is_dir(), 420, .02)
        must('the installation begins', began, sorted(path.name for path in one.engine.glob('*')))
        one.end()
        kept = stamp(one.uv)
        if not one.receipt.is_file():
            return one, kept
        print('   NOTE the environment was finished before the launcher was ended: once more, earlier', flush=True)
    raise CannotTell('the launcher could not be ended before the environment was finished')


def window(exe, work):
    from freevideo_engine import engine_install
    screens = work / 'screens'
    one, kept = cut_off(exe, work, screens)
    try:
        time.sleep(3)
        print('   ended with the first download %s; still running of it: %s' % ('in place' if kept else 'not there yet', sorted({path.name for path in one.programs()}) or 'nothing'), flush=True)
        check('ended midway: the environment is not told as finished', not one.receipt.is_file())
        until(lambda: not one.programs(), 120, 1)       # what it had started comes to its own end; a person is not faster than that
        early = one.receipt.is_file()
        one.open()
        row = one.press('Install')
        if not row['done']:
            other = next((key for key in KEYS if key in row.get('seen', ()) or key in row.get('names', ())), None)
            print('   NOTE opened again there is no "Install"; the page has: %s' % row.get('names'), flush=True)
            if other:
                row = one.press(other)
        must('opened again: there is a key to go on with, or it goes on by itself', row['done'] or until(one.goes_on, 30, 1), row)

        def over():
            state = engine_install.read(one.engine)
            return state if one.receipt.is_file() and state['state'] in ('failed', 'ready') else None
        state = until(over, 900, 1)
        must('it goes on: the environment is finished and the engine\'s installation ran', state, engine_install.read(one.engine), sorted(path.name for path in one.engine.glob('*')))
        said = engine_install.failure_text(one.engine)
        check('without a graphics card it stops there, and names the driver', state['state'] == 'failed' and DRIVER in said, state, said)
        if kept and not early:
            check('the first download was not fetched again', stamp(one.uv) == kept, kept, stamp(one.uv))
        folders = [path for path in one.base.rglob('FreeVideo-engine') if path.is_dir()]
        check('it went on in the same folder', folders == [one.engine], folders)
        python = one.engine / 'envs/page/Scripts/python.exe'
        done = subprocess.run([str(python), '-I', '-c', 'import aiohttp, av; print("whole")'], capture_output=True, text=True, errors='replace', timeout=120) if python.is_file() else None
        check('the environment of the page works', done is not None and done.stdout.strip() == 'whole', done and done.stderr)
    finally:
        one.end()


# ---- engine ---------------------------------------------------------------------------------------------------------------------

def begin(source, engine):
    """In a process of its own, which stands for the launcher."""
    from freevideo_engine import engine_install
    engine_install.LAUNCH = ('import sys; sys.path[:0] = [sys.argv[1], %r]; import whole_install; whole_install.without_card(); '
                             'from freevideo_engine.engine_install import run; raise SystemExit(run(sys.argv[2], sys.argv[3:]))' % str(HERE))
    engine_install.start(engine, sys.executable, source=source)
    print('started', flush=True)
    time.sleep(3600)


def engine(bundle, work):
    import psutil
    from freevideo_engine import engine_install
    from freevideo_engine.desktop_runtime import materialize_source
    place = work / 'My FreeVideo' / 'FreeVideo-engine'
    place.mkdir(parents=True)
    source = materialize_source(bundle, place / 'launcher' / 'source')

    def launcher():
        one = subprocess.Popen([sys.executable, '-B', __file__, '--begin', str(source), str(place)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
        if one.stdout.readline().strip() != 'started':
            raise CannotTell('the installation was not started')
        return one

    def log():
        path = engine_install.log_path(place)
        return path.read_text(encoding='utf-8', errors='replace').rpartition(engine_install.RUN_STARTED)[2] if path.is_file() else ''

    def at(step, seconds=900):
        reached = until(lambda: 'STEP ' + step in log() or engine_install.read(place)['state'] != 'installing', seconds)
        must('it comes to ' + step, reached and engine_install.read(place)['state'] == 'installing', engine_install.read(place), log())

    def number():
        return json.loads(engine_install.status_path(place).read_text(encoding='utf-8'))['pid']
    first = launcher()
    at('unified-torch')
    run = psutil.Process(number())
    first.kill()
    first.wait()
    at('unified-packages')
    check('the launcher ended: the same installation goes on without it', run.is_running() and number() == run.pid and engine_install.read(place)['state'] == 'installing', engine_install.read(place))
    time.sleep(2)
    tree = [run, *run.children(recursive=True)]
    print('   ended at once: %s' % ', '.join(process.name() for process in tree), flush=True)
    for process in tree:
        try:
            process.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(tree, timeout=30)
    state = engine_install.read(place)
    must('the installation ended with everything it ran: it is told as failed', state['state'] == 'failed', state)
    began = time.monotonic()
    second = launcher()
    try:
        until(lambda: engine_install.read(place)['state'] != 'installing', 1800, 1)
        state = engine_install.read(place)
        print('   the further run took %d s' % (time.monotonic() - began), flush=True)
        must('started again it comes to its end', state['state'] == 'ready', state, engine_install.failure_text(place), log())
    finally:
        second.kill()
        second.wait()
    machine = json.loads((place / 'machine.json').read_text(encoding='utf-8'))
    done = subprocess.run([machine['python'], '-I', '-X', 'utf8', '-c', 'import torch, transformers, av, freevideo_engine; print("whole")'],
                          capture_output=True, encoding='utf-8', errors='replace', timeout=300)
    check('what was half done is whole: its packages load', done.stdout.strip() == 'whole', done.stderr)


def main():
    if len(sys.argv) < 4 or sys.argv[1] not in ('window', 'engine') or sys.argv[1] == 'window' and len(sys.argv) != 5:
        raise SystemExit(__doc__)
    if os.name != 'nt' or os.environ.get('GITHUB_ACTIONS') != 'true':
        raise SystemExit('This moves the mouse, installs and ends processes: only on a Windows runner that is thrown away.')
    case, source, work = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
    if work.exists() and any(work.iterdir()):
        raise SystemExit('the work folder must be new')
    (work / 'screens').mkdir(parents=True)
    for name in ('CUDA_VISIBLE_DEVICES', 'FREEVIDEO_PAGE_ENVIRONMENT', 'FREEVIDEO_HOME'):
        os.environ.pop(name, None)
    sys.path.insert(0, str(source))
    verdict = 'CANNOT TELL'
    try:
        window(Path(sys.argv[4]).resolve(), work) if case == 'window' else engine(source, work)
        verdict = 'FAIL' if bad else 'PASS' if told else 'CANNOT TELL'
    except Red:
        verdict = 'FAIL'
    except Exception as error:      # noqa: BLE001 - the last line is always the verdict
        print('BAD the check itself could not go on: %s: %s' % (type(error).__name__, error), flush=True)
        verdict = 'FAIL' if bad else 'CANNOT TELL'
    for name in bad:
        print('bad:', name)
    print('VERDICT:', verdict, flush=True)
    return 0 if verdict == 'PASS' else 1


if __name__ == '__main__':
    if sys.argv[1:2] == ['--begin']:
        sys.path.insert(0, sys.argv[2])
        raise SystemExit(begin(Path(sys.argv[2]), Path(sys.argv[3])))
    sys.exit(main())

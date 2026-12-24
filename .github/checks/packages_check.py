"""The engine's packages follow a new version, with the real installer and the real packages (Windows and Linux). No graphics card.

    python packages_check.py <source of the version before> <source of the new version> <new work folder> <uv> [case ...]

A stand-in engine gets an environment of its own with the packages the version before pinned. Then the new version's own code replaces them:

  plain    all follow, and load.
  deep     the same in a folder with a long path and Chinese names.
  held     another program uses Pillow meanwhile: nothing may be missing afterwards, and the next start brings the new ones.
  killed   the update is ended while it replaces files: the next start has all of them, old or new.
  failed   the installer cannot run: the old ones stay; seven hours later the next start brings the new ones.

The last line is VERDICT: PASS, FAIL or CANNOT TELL."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

WINDOWS = os.name == 'nt'
PACKAGES = ('av', 'pillow', 'urllib3', 'certifi', 'cryptography', 'aiohttp', 'yarl', 'multidict')
MODULES = {'av': 'av', 'pillow': 'PIL.Image, PIL._imaging', 'urllib3': 'urllib3', 'certifi': 'certifi',
           'cryptography': 'cryptography.hazmat.bindings._rust', 'aiohttp': 'aiohttp', 'yarl': 'yarl', 'multidict': 'multidict'}
CASES = ('plain', 'deep', 'held', 'killed', 'failed')
# One step of the new version's code: what an update or a start does. `how`: start, or start with an installer that is not there.
STEP = '''import json, sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from freevideo_engine import engine_binding, package_updates as u
engine, uv, how = Path(sys.argv[2]), sys.argv[3], sys.argv[4]
engine_binding._uv = lambda *a, **k: Path(uv + '-not-there' if how == 'without' else uv)
machine = json.loads((engine / 'machine.json').read_text(encoding='utf-8'))
print('begins', flush=True)
said = u.update_at_start(engine)
python = machine['python']
print(json.dumps(dict(said=said, have=u.installed(python), wanted=u.pins('unified'), pending=u.pending_at_start(engine), note=(engine / u.STATE).is_file())))'''


class CannotTell(Exception):
    pass


def run(command, **options):
    return subprocess.run([str(item) for item in command], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=400, **options)


class Engine:
    def __init__(self, folder, old, new, uv):
        self.folder, self.new, self.uv = folder, new, uv
        self.python = folder / 'envs/unified' / ('Scripts/python.exe' if WINDOWS else 'bin/python')
        (folder / 'launcher').mkdir(parents=True)
        lines = (old / 'constraints/unified.txt').read_text(encoding='utf-8').splitlines()
        pins = dict(line.strip().lower().split('==', 1) for line in lines if '==' in line and not line.startswith('#'))
        self.imports = 'import ' + ', '.join(MODULES[name] for name in PACKAGES if name in pins)      # what this environment ever had
        for command in ([uv, 'venv', '--python', sys.executable, folder / 'envs/unified'],
                        [uv, 'pip', 'install', '--python', self.python, *('%s==%s' % (name, pins[name]) for name in PACKAGES if name in pins)]):
            made = run(command)
            if made.returncode:
                raise CannotTell('the environment was not made: ' + made.stderr[-900:])
        (folder / 'machine.json').write_text(json.dumps(dict(python=str(self.python), comfy_python=str(self.python), system='Windows' if WINDOWS else 'Linux', ready=True, root=str(folder))), encoding='utf-8')
        self.command = [sys.executable, '-X', 'utf8', '-B', '-c', STEP, new, folder, uv]

    def step(self, how='start'):
        done = run([*self.command, how])
        if done.returncode or not done.stdout.strip().endswith('}'):
            raise CannotTell('the step broke: ' + done.stderr[-1200:])
        return json.loads(done.stdout.splitlines()[-1])

    def loads(self):
        done = run([self.python, '-I', '-B', '-c', self.imports])
        return done.returncode == 0, done.stderr[-300:]

    def log(self):
        path = self.folder / 'launcher/package-update.log'
        return path.read_text(encoding='utf-8', errors='replace')[-700:] if path.is_file() else 'no log'


def walk(case, engine, check):
    fresh = lambda row: all(row['have'].get(name) == version for name, version in row['wanted'].items())
    if case in ('plain', 'deep'):
        row = engine.step()
        check('all packages follow', fresh(row) and not row['pending'] and not row['note'], row, engine.log())
    elif case == 'held':
        holder = subprocess.Popen([str(engine.python), '-c', 'import PIL._imaging, sys; print("held", flush=True); sys.stdin.read()'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            if holder.stdout.readline().strip() != 'held':
                raise CannotTell('Pillow was not held')
            row = engine.step()
            print('   while it is held:', row['said'], '| new:', fresh(row), '|', engine.log().strip().replace('\n', ' / ')[-400:], flush=True)
            check('nothing is missing while it is held', *engine.loads())
        finally:
            holder.stdin.close()
            holder.wait(30)
        note = engine.folder / 'launcher/package-update.json'
        later(note)
        row = engine.step()
        check('the next start brings the new ones', fresh(row) and not row['note'], row, engine.log())
    elif case == 'killed':
        site = next(engine.folder.glob('envs/unified/[Ll]ib/**/site-packages'))
        old = {path.name for path in site.glob('*.dist-info')}
        child = subprocess.Popen([str(item) for item in [*engine.command, 'start']], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=not WINDOWS)
        end, cut = time.monotonic() + 120, False
        while child.poll() is None and time.monotonic() < end:
            if old - {path.name for path in site.glob('*.dist-info')}:
                import psutil
                for process in [*psutil.Process(child.pid).children(recursive=True), psutil.Process(child.pid)]:
                    try:
                        process.kill()
                    except psutil.Error:
                        pass
                cut = True
                break
        child.wait(30)
        print('   ended in the middle:', cut, '| loads then:', engine.loads()[0], flush=True)
        if not cut:
            raise CannotTell('the update was over before it could be ended')
        row = engine.step('without')
        check('the next start has all of them, without the network', *engine.loads(), row)
    elif case == 'failed':
        row = engine.step('without')
        check('the old ones stay', row['have'] and not fresh(row) and row['note'], row)
        check('they load', *engine.loads())
        later(engine.folder / 'launcher/package-update.json')
        row = engine.step()
        check('seven hours later they follow', fresh(row) and not row['note'], row, engine.log())
    check('they load in the end', *engine.loads())


def later(note):
    if note.is_file():
        value = json.loads(note.read_text(encoding='utf-8'))
        if value.get('failed'):
            note.write_text(json.dumps(dict(value, failed=value['failed'] - 7 * 3600)), encoding='utf-8')


def main():
    old, new, work = (Path(value).resolve() for value in sys.argv[1:4])
    uv, cases = shutil.which(sys.argv[4]) or sys.argv[4], sys.argv[5:] or CASES
    if work.exists():
        raise SystemExit('the work folder must be new')
    failed, unsure = [], False
    for case in cases:
        folder = work / case
        if case == 'deep':
            folder = folder / '一个很长的文件夹名字' / ('d' * 90) / ('e' * 90) / ('f' * 60)
        print('== ' + case, flush=True)

        def check(text, good, *facts):
            print('PASS' if good else 'FAIL', text, *([] if good else [str(fact)[-900:] for fact in facts]), flush=True)
            if not good:
                failed.append(case + ': ' + text)
        try:
            walk(case, Engine(folder / 'engine', old, new, uv), check)
        except (CannotTell, OSError, subprocess.SubprocessError, StopIteration) as error:
            print('STOPPED', type(error).__name__, error, flush=True)
            unsure = True
    print('VERDICT:', 'FAIL ' + '; '.join(failed) if failed else 'CANNOT TELL' if unsure else 'PASS')
    return 1 if failed else 2 if unsure else 0


if __name__ == '__main__':
    sys.exit(main())

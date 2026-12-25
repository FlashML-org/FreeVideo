"""The engine's packages follow a new version, with the real installer and the real packages (Windows and Linux). No graphics card.

    python packages_check.py <source of the version before> <source of the new version> <new work folder> <uv> [case ...]

A stand-in engine gets an environment of its own with the packages the version before pinned. Then the new version's own code replaces them:

  plain    all follow, and load.
  deep     the same in a folder with a long path and Chinese names.
  held     another program uses Pillow meanwhile: nothing may be missing afterwards, and the next start brings the new ones.
  killed   the update is ended while it replaces files, old ones gone and new ones not there yet: the next start has all of them. Tried
           again in a new environment when the end came too late.
  failed   the installer cannot run: the old ones stay; seven hours later the next start brings the new ones.

Where both versions hold the packages to the same versions nothing is replaced and nothing is seen: that is CANNOT TELL, never a pass.
Take an older version to start from then.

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
TRIES = 8
# One step of the new version's code: what an update or a start does. `how`: start, or start with an installer that is not there.
STEP = '''import json, sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from freevideo_engine import engine_binding, package_updates as u
engine, uv, how = Path(sys.argv[2]), sys.argv[3], sys.argv[4]
engine_binding._uv = lambda *a, **k: Path(uv + '-not-there' if how == 'without' else uv)
machine = json.loads((engine / 'machine.json').read_text(encoding='utf-8'))
seen, files, python_run = [], u.package_files, u.subprocess_output.run_python      # why the new packages were not taken: said in full
def listed(site):
    seen.append('files that are not whole: %s' % files(site))
    return files(site)
def tried(command, **options):
    try:
        done = python_run(command, **options)
    except Exception as error:
        seen.append('Python did not start: %s %s' % (type(error).__name__, error))
        raise
    seen.append('Python ended with %s: %s' % (done.returncode, done.stderr[-300:]))
    return done
u.package_files, u.subprocess_output.run_python = listed, tried
print('begins', flush=True)
said = u.update_at_start(engine)
python = machine['python']
print(json.dumps(dict(said=said, have=u.installed(python), wanted=u.pins('unified'), pending=u.pending_at_start(engine), note=(engine / u.STATE).is_file(), seen=seen)))'''


# The packages imported once, the way every program of an installation is started: from its short folder where Windows needs one.
LOADS = '''import json, os, sys
sys.path.insert(0, sys.argv[1])
from freevideo_engine import launch_view, subprocess_output
view = launch_view.for_engine(sys.argv[2])
try:
    done = subprocess_output.run_python([sys.argv[3], '-I', '-B', '-c', sys.argv[4]], env=launch_view.environment_view(os.environ, view), capture_output=True, timeout=120)
    print(json.dumps([done.returncode == 0, done.stderr[-300:], view.used]))
except OSError as error:
    print(json.dumps([False, str(error), view.used]))'''


class CannotTell(Exception):
    pass


def run(command, **options):
    return subprocess.run([str(item) for item in command], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=400, **options)


def pins(source):
    lines = (source / 'constraints/unified.txt').read_text(encoding='utf-8').splitlines()
    rows = dict(line.strip().lower().split('==', 1) for line in lines if '==' in line and not line.startswith('#'))
    return {name: rows[name] for name in PACKAGES if name in rows}


class Engine:
    def __init__(self, folder, old, new, uv):
        self.folder, self.new, self.uv = folder, new, uv
        self.python = folder / 'envs/unified' / ('Scripts/python.exe' if WINDOWS else 'bin/python')
        (folder / 'launcher').mkdir(parents=True)
        had, wanted = pins(old), pins(new)
        self.replaced = {name: (had[name], wanted[name]) for name in had if wanted.get(name, had[name]) != had[name]}
        self.imports = 'import ' + ', '.join(MODULES[name] for name in had)      # what this environment ever had
        for command in ([uv, 'venv', '--python', sys.executable, folder / 'envs/unified'],
                        [uv, 'pip', 'install', '--python', self.python, *('%s==%s' % item for item in had.items())]):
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
        done = run([sys.executable, '-X', 'utf8', '-B', '-c', LOADS, self.new, self.folder, self.python, self.imports])
        if done.returncode:
            raise CannotTell('the packages could not be tried: ' + done.stderr[-900:])
        good, said, short = json.loads(done.stdout.splitlines()[-1])
        if WINDOWS and len(str(self.python)) > 259 and not short:
            return False, 'this folder is too deep for Windows and has no short one: %s' % said
        return good, said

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
        cut, whole = cut_midway(engine)
        if not cut:
            return False
        check('it was ended with packages missing', not whole, 'they load')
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


def cut_midway(engine):
    """(whether the update was ended while an old package was gone and its new one was not there yet, whether all of them load then)."""
    import psutil
    site = next(engine.folder.glob('envs/unified/[Ll]ib/**/site-packages'))
    records = {name: ['%s-%s.dist-info' % (name, version) for version in both] for name, both in engine.replaced.items()}
    child = psutil.Popen([str(item) for item in [*engine.command, 'start']], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=not WINDOWS)
    started, end, gone = [], time.monotonic() + 120, []
    # Looking for the installer takes Windows long, so it is known before the first file goes; from then on only the folder is read.
    while child.poll() is None and time.monotonic() < end and not gone:
        if not any(process.name().lower().startswith('uv') for process in started if process.is_running()):
            try:
                started = child.children(recursive=True)
            except psutil.Error:
                break
        there = {name.lower() for name in os.listdir(site)}
        gone = [name for name, (old, new) in records.items() if old not in there and new not in there]
    for process in [child, *started]:
        try:
            process.kill()
        except psutil.Error:
            pass
    for process in started:
        try:
            process.wait(30)
        except psutil.Error:
            pass
    child.wait(30)
    there = {name.lower() for name in os.listdir(site)}
    left = [name for name, (old, new) in records.items() if old not in there and new not in there]
    note = (engine.folder / 'launcher/package-update.json').is_file()
    whole = engine.loads()[0]
    print('   ended while these were gone:', gone or 'none', '| gone afterwards:', left or 'none', '| its note is there:', note, '| loads then:', whole, flush=True)
    return bool(gone and note and not whole), whole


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
    replaced = {name: '%s -> %s' % (version, pins(new).get(name)) for name, version in pins(old).items() if pins(new).get(name, version) != version}
    print('replaced by this update:', replaced or 'nothing', flush=True)
    if 'pillow' not in replaced:
        print('STOPPED both versions hold Pillow, which the cases need, to the same version: start from an older one')
        print('VERDICT: CANNOT TELL')
        return 2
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
            for number in range(1, TRIES + 1):      # only `killed` ever asks for another one
                where = folder if number == 1 else folder / ('again %d' % number)
                if walk(case, Engine(where / 'FreeVideo-engine', old, new, uv), check) is not False:     # the name every installation gives it
                    break
            else:
                raise CannotTell('the update was never ended midway, in %d tries' % TRIES)
        except (CannotTell, OSError, subprocess.SubprocessError, StopIteration) as error:
            print('STOPPED', type(error).__name__, error, flush=True)
            unsure = True
    print('VERDICT:', 'FAIL ' + '; '.join(failed) if failed else 'CANNOT TELL' if unsure else 'PASS')
    return 1 if failed else 2 if unsure else 0


if __name__ == '__main__':
    sys.exit(main())

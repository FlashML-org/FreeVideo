"""An update writes down which version is installed, and another program holds that file: it is waited for, and what cannot be
waited for is told, with nothing lost.

    python update_held.py <source> <a new folder> [--uv FILE] [--packages FOLDER]

The product's own engine_binding.rebind with the real uv and a real Python environment; two small sources take the place of two
versions. The other program is a process of its own.
  nothing      nobody is in the way: it goes through, and how long that takes
  a while      the new record is held for 5 s, right after uv has written it: the update succeeds
  going away   the old record is open while uv takes it away (on Windows the name can stay until it is let go): the update succeeds
  left behind  a part of the old record stays: the update succeeds, and one record is left
  for good     the new record is held for longer than anyone waits. The new version loads: it stays. When it does not load: the
               update fails and says why, and when the file is let go the version before is put back and runs.
  building     what the build has written and deletes again at once is held (only when that source's build backend leaves it):
               the update succeeds at the first install"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from unittest.mock import patch

WINDOWS = os.name == 'nt'
HOLD = 5
bad = []


def say(good, text, found=''):
    print(('PASS ' if good else 'FAIL ') + text + ('' if good or not found else ': %s' % found), flush=True)
    if not good:
        bad.append(text)


def hold(path, seconds, ready, share):
    """The other program: opens the file, says so, and lets go after that many seconds or when `ready` is taken away."""
    path, ready = Path(path), Path(ready)
    if WINDOWS:
        import ctypes
        from ctypes import wintypes
        lib = ctypes.WinDLL('kernel32', use_last_error=True)
        lib.CreateFileW.restype = wintypes.HANDLE
        lib.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        lib.CloseHandle.argtypes = [wintypes.HANDLE]
        end = time.monotonic() + 10
        while True:
            handle = lib.CreateFileW('\\\\?\\' + os.path.abspath(path), 0x80000000, 7 if share else 0, None, 3, 0, None)
            if handle not in (None, wintypes.HANDLE(-1).value):
                break
            if time.monotonic() > end:
                raise ctypes.WinError(ctypes.get_last_error())
            time.sleep(.01)
        let_go = lambda: lib.CloseHandle(handle)
    else:       # nobody can hold a file here: it cannot be read and its folder cannot be changed for that long
        file, folder = path.stat().st_mode, path.parent.stat().st_mode
        if not share:
            path.chmod(0), path.parent.chmod(0o555)

        def let_go():
            if not share:
                path.parent.chmod(folder), path.chmod(file)
    ready.write_text('held', encoding='utf-8')
    end = time.monotonic() + seconds
    while time.monotonic() < end and ready.exists():
        time.sleep(.05)
    let_go()


if sys.argv[1] == '--hold':
    hold(sys.argv[2], float(sys.argv[3]), sys.argv[4], sys.argv[5] == 'shared')
    sys.exit()

SOURCE, PLACE = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
OPTIONS = dict(zip(sys.argv[3::2], sys.argv[4::2]))
sys.path.insert(0, str(SOURCE))
from freevideo_engine import engine_binding, uv_restore   # noqa: E402

OLD, NEW = '2026.12.26.43836', '2026.12.26.193427'
ROOT = PLACE / 'Имя 更新'
ENGINE = ROOT / 'FreeVideo-engine'
ENVIRONMENT = ENGINE / 'envs/unified'
PYTHON = ENVIRONMENT / ('Scripts/python.exe' if WINDOWS else 'bin/python')
holders = []


def prepare():
    for version in OLD, NEW:
        package = ROOT / 'sources' / version / 'freevideo_engine'
        package.mkdir(parents=True)
        (package / '__init__.py').write_text("__version__ = '%s'\n" % version, encoding='utf-8')
        (package / 'cli.py').write_text('def main():\n    pass\n', encoding='utf-8')
        (package.parent / 'pyproject.toml').write_text(
            '[build-system]\nrequires = ["setuptools>=77"]\nbuild-backend = "setuptools.build_meta"\n[project]\nname = "freevideo-engine"\n'
            'version = "%s"\n[project.scripts]\nfreevideo = "freevideo_engine.cli:main"\n[tool.setuptools.packages.find]\ninclude = ["freevideo_engine*"]\n' % version, encoding='utf-8')
    ENGINE.mkdir(parents=True)
    subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(ENVIRONMENT)], check=True)
    site = next(ENVIRONMENT.glob('Lib/site-packages' if WINDOWS else 'lib/python3*/site-packages'))
    if '--uv' in OPTIONS:
        uv = Path(OPTIONS['--uv'])
        for one in (one for name in ('setuptools*', '_distutils_hack', 'pkg_resources') for one in Path(OPTIONS['--packages']).glob(name)):
            (site / one.name).symlink_to(one)
    else:
        uv = Path(engine_binding.plain(uv_restore.restore(ENGINE, 'Windows' if WINDOWS else 'Linux')))
        subprocess.run([str(uv), 'pip', 'install', '--python', str(PYTHON), 'setuptools==78.1.0'], check=True)
    return uv, site



BACKEND = '''"""The source's own build backend, and another program that has two of the files open while the build deletes them."""
import os, sys
from pathlib import Path
import freevideo_build_backend as own
from freevideo_build_backend import *   # noqa
from setuptools.command import bdist_wheel as command
convert, copy = command.bdist_wheel.egg2dist, command.shutil.copytree
opened, stayed = [], []
if sys.platform != 'win32':     # nobody can hold a file here: deleting is refused
    def refusing(real, name):
        def delete(path, *arguments, **options):
            if str(path).endswith(name):
                raise OSError(39, 'Directory not empty', str(path))
            return real(path, *arguments, **options)
        return delete
    import types
    command._shutil = types.SimpleNamespace(**dict(vars(command._shutil), rmtree=refusing(command._shutil.rmtree, '.egg-info')))
    command.os = types.SimpleNamespace(**dict(vars(os), unlink=refusing(os.unlink, 'dependency_links.txt')))
    own.leave_metadata(command)


def egg2dist(self, before, after):
    # Opened as Python opens a file on Windows: others may read it, nobody can delete it.
    opened.append(open(Path(before) / 'PKG-INFO', 'rb'))
    def copytree(*arguments, **options):
        result = copy(*arguments, **options)
        opened.append(open(Path(after) / 'dependency_links.txt', 'rb'))
        return result
    command.shutil = type('shutil', (), dict(vars(command.shutil), copytree=staticmethod(copytree)))
    try:
        return convert(self, before, after)
    finally:
        stayed[:] = [Path(one.name).exists() for one in opened]
        Path(%r).write_text(repr(stayed))


command.bdist_wheel.egg2dist = egg2dist
'''


def building(uv):
    """An update whose build finds two of its own files held; whether it went through, and whether they really stayed."""
    source, told = ROOT / 'sources' / NEW, PLACE / 'building.txt'
    project = source / 'pyproject.toml'
    text = project.read_text(encoding='utf-8')
    (source / 'backend').mkdir()
    shutil.copyfile(SOURCE / 'freevideo_engine/build_backend/freevideo_build_backend.py', source / 'backend/freevideo_build_backend.py')
    (source / 'backend/held_backend.py').write_text(BACKEND % str(told), encoding='utf-8')
    project.write_text(text.replace('"setuptools.build_meta"', '"held_backend"\nbackend-path = ["backend"]'), encoding='utf-8')
    installs = []
    error, _ = update(uv, NEW, installs=installs)
    project.write_text(text, encoding='utf-8')
    return error, installs, told.read_text(encoding='utf-8') if told.is_file() else 'the build did not come so far'


def held(path, seconds, shared=False):
    ready = PLACE / ('held-%d' % len(holders))
    process = subprocess.Popen([sys.executable, '-B', __file__, '--hold', str(path), str(seconds), str(ready), 'shared' if shared else 'alone'])
    holders.append((process, ready))
    end = time.monotonic() + 30
    while not ready.exists() and process.poll() is None and time.monotonic() < end:
        time.sleep(.02)
    assert ready.exists() and process.poll() is None, 'the other program did not get the file'


def let_go():
    for process, ready in holders:
        if ready.exists():
            ready.unlink()
        process.wait(30)
    holders.clear()


def update(uv, version, before=None, after=None, installs=None):
    """The product's update to that version. `before` and `after` are called around the first install of it."""
    machine = json.loads((ENGINE / 'machine.json').read_text(encoding='utf-8')) if (ENGINE / 'machine.json').is_file() else dict(
        python=str(PYTHON), system='Windows' if WINDOWS else 'Linux', source='', engine_version='')
    installs = [] if installs is None else installs

    def run(command, **options):
        ours = 'pip' in list(map(str, command)) and not installs
        if ours and before is not None:
            before()
        result = subprocess.run(command, **options)
        if 'pip' in list(map(str, command)):
            installs.append(result.returncode)
        if ours and after is not None and not result.returncode:
            after()
        return result
    began, error = time.monotonic(), None
    try:
        engine_binding.rebind(ENGINE, machine, ROOT / 'sources' / version, uv=uv, run=run, packages=False)
    except Exception as failure:     # noqa: BLE001
        error = failure
    took = time.monotonic() - began
    print('     %s after %.1f s, %d installs' % ('done' if error is None else 'failed', took, len(installs)), flush=True)
    return error, took


def loads(version):
    result = subprocess.run([str(PYTHON), '-I', '-B', '-c', 'import freevideo_engine;print(freevideo_engine.__version__)'], capture_output=True, text=True)
    return result.stdout.strip() == version


def named(version):
    return Path(json.loads((ENGINE / 'machine.json').read_text(encoding='utf-8'))['source']) == ROOT / 'sources' / version


def runs(version):
    """What a new Python of the environment loads, and what the records and the installation say."""
    bound = engine_binding.bound_source(PYTHON)
    return loads(version) and named(version) and bound is not None and engine_binding._same_source(bound, ROOT / 'sources' / version)


def main():
    uv, site = prepare()
    record = lambda version: site / ('freevideo_engine-%s.dist-info' % version) / 'direct_url.json'

    def back():
        error, _ = update(uv, OLD)
        assert error is None and runs(OLD), error
    print('== the version before, installed by the same function', flush=True)
    back()
    print('== nothing', flush=True)
    waited = []
    with patch.object(engine_binding.time, 'sleep', lambda seconds, real=time.sleep: (waited.append(seconds), real(seconds))):
        error, took = update(uv, NEW)
    say(error is None and runs(NEW), 'nobody in the way: the update goes through', error)
    say(not set(waited) & set(engine_binding.SETTLE_WAITS), 'and nothing is waited for', waited)
    back()
    print('== a while', flush=True)
    error, took = update(uv, NEW, after=lambda: held(record(NEW), HOLD))
    say(error is None and runs(NEW) and took > HOLD, 'the new record held for %d s: the update succeeds' % HOLD, error)
    let_go()
    back()
    print('== going away', flush=True)
    error, _ = update(uv, NEW, before=lambda: held(record(OLD), HOLD, shared=True))
    say(error is None and runs(NEW), 'the old record open while it is taken away: the update succeeds', error)
    let_go()
    back()
    print('== left behind', flush=True)
    kept = record(OLD).read_bytes()

    def leave():
        record(OLD).parent.mkdir(exist_ok=True)
        record(OLD).write_bytes(kept)
    error, _ = update(uv, NEW, after=leave)
    say(error is None and runs(NEW), 'a part of the old record stays: the update succeeds', error)
    say(len(list(site.glob('freevideo_engine-*.dist-info'))) == 1, 'one record is left')
    back()
    print('== for good', flush=True)
    with patch.object(engine_binding, 'SETTLE_WAITS', (.2, .4)):
        error, _ = update(uv, NEW, after=lambda: held(record(NEW), 600))
        say(error is None and loads(NEW) and named(NEW), 'the new record held for good, and the new version loads: the update stands', error)
        files = sorted(one.name for one in record(NEW).parent.iterdir())
        error, _ = update(uv, NEW)
        say(error is None and loads(NEW) and named(NEW), 'the next start, while it is still held: the version runs on', error)
        say(sorted(one.name for one in record(NEW).parent.iterdir()) == files, 'nothing of it was taken away')
        let_go()
        error, _ = update(uv, NEW)
        say(error is None and runs(NEW), 'let go: all of it is in order', error)
        back()
        print('== for good, and it does not load', flush=True)
        module = ROOT / 'sources' / NEW / 'freevideo_engine/__init__.py'
        text = module.read_text(encoding='utf-8')
        module.write_text(text + 'raise SystemExit(3)\n', encoding='utf-8')
        error, _ = update(uv, NEW, after=lambda: held(record(NEW), 600))
        lines = str(error).splitlines()
        print('\n'.join('     | ' + line.replace(str(PLACE), '<PLACE>') for line in lines), flush=True)
        reason = next((line for line in lines if line.startswith('Reason: ')), '')
        say(error is not None and 'exit code 3' in reason, 'the update fails, and a line of its own says why', reason)
        say(str(PLACE) not in reason and 'Имя' not in reason, 'that line names no folder')
        say(named(OLD), 'the installation still names the version before')
        let_go()
        failed = engine_binding.recover_binding(ENGINE)
        say(not failed and runs(OLD), 'let go: the next start puts the version before back, and it runs', failed)
        module.write_text(text, encoding='utf-8')
        error, _ = update(uv, NEW)
        say(error is None and runs(NEW), 'and the update can be made then', error)
    if 'def leave_metadata' in (SOURCE / 'freevideo_engine/build_backend/freevideo_build_backend.py').read_text(encoding='utf-8'):
        print('== building', flush=True)
        back()
        error, installs, stayed = building(uv)
        say(stayed == '[True, True]', 'the build could not delete two of its own files', stayed)
        say(error is None and runs(NEW) and installs == [0], 'and the update succeeds at the first install', error or installs)
    print('VERDICT:', 'FAIL' if bad else 'PASS')
    return bool(bad)


if __name__ == '__main__':
    try:
        sys.exit(main())
    finally:
        let_go()

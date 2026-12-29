"""The model support step (05-vdn) while another program keeps a folder of the build from being deleted ([WinError 145], 32 or 5).

    python diffusers_held.py <source> <a new folder> [--uv FILE]

The product's own command (freevideo_engine setup --install-packages), its own package of the model code, the real uv, a new Python
environment. The other program is a process of its own: as soon as the build has filled diffusers.egg-info, it goes on writing small files into that folder, so deleting it finds it "not empty".
  control   Diffusers built on this computer, as every version up to 0.7.14 does: it must fail at that folder. The other program
            can come too late on a busy computer, so up to four tries, each with an empty cache. If none fails, nothing was held
            here, the rest says nothing, and the verdict is CANNOT TELL.
  product   the step of this source, in a new environment, with the other program at work: it must succeed, and nothing of
            Diffusers may have been built on this computer.
  update    an environment where Diffusers was installed the old way (editable): the step leaves one record and no path file.
  again     the same version number with other contents in it: the step puts the right contents there."""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import threading
import time

WINDOWS = os.name == 'nt'
WRITERS = 4
TRIES = 4
# The folder is not empty; or on Windows a file in it is just open in the other program: in use, or access denied.
HELD = re.compile(r'WinError (?:145|32|5)\b|Errno 39\b')
bad = []


def say(good, text, found=''):
    print(('PASS ' if good else 'FAIL ') + text + ('' if good or not found else ': %s' % (found,)), flush=True)
    if not good:
        bad.append(text)


def folders(roots, depth=5):
    """Every diffusers.egg-info below these folders; the build's own are few levels down."""
    level = list(roots)
    for _ in range(depth):
        below = []
        for folder in level:
            try:
                with os.scandir(folder) as found:
                    for one in found:
                        if one.is_dir(follow_symlinks=False):
                            if one.name == 'diffusers.egg-info':
                                yield one.path
                            elif not one.name.endswith('.dist-info') and one.name not in ('site-packages', 'Lib', 'lib', 'wheels-v5', 'archive-v0', 'simple-v18'):
                                below.append(one.path)
            except OSError:
                pass
        level = below


def other_program(told, roots):
    """Writes into each such folder from when its record is being made until the folder is gone or 3 s have passed."""
    seen = {}

    def write(folder, me):
        number, last = 0, time.monotonic() + 3
        while time.monotonic() < last and seen[folder]['on']:
            try:
                with open(os.path.join(folder, 'held-%d-%d.tmp' % (me, number)), 'x'):
                    seen[folder]['files'] += 1
            except FileNotFoundError:
                if not os.path.isdir(folder):
                    break
            except OSError:
                pass
            number += 1

    while not os.path.exists(told + '.stop'):
        for folder in folders(roots):
            if folder in seen:
                continue
            parent = os.path.dirname(folder)
            try:
                # The list of files is the last thing written before the record is made and the folder deleted.
                begun = os.path.exists(os.path.join(folder, 'SOURCES.txt')) or any(
                    name.startswith('diffusers-') and name.endswith('.dist-info') for name in os.listdir(parent))
            except OSError:
                continue
            if begun:
                seen[folder] = dict(files=0, on=True)
                for me in range(WRITERS):
                    threading.Thread(target=write, args=(folder, me), daemon=True).start()
        time.sleep(.001)
    Path(told).write_text(json.dumps([one['files'] for one in seen.values()]), encoding='utf-8')


if sys.argv[1] == '--other':
    other_program(sys.argv[2], sys.argv[3:])
    sys.exit()

SOURCE, PLACE = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
OPTIONS = dict(zip(sys.argv[3::2], sys.argv[4::2]))
sys.path.insert(0, str(SOURCE))
from freevideo_engine import engine_binding, model_code, uv_restore   # noqa: E402

ENGINE = PLACE / 'FreeVideo-engine'
CACHE = PLACE / 'uv-cache'


class Other:
    """The other program, for as long as the block runs; `files` says what it wrote into each folder it found."""
    number = 0

    def __init__(self, cache=None):
        self.cache = cache or CACHE

    def __enter__(self):
        Other.number += 1
        self.told = PLACE / ('other-%d.json' % Other.number)
        roots = [self.cache, ENGINE / 'tmp', PLACE / 'tmp']
        self.process = subprocess.Popen([sys.executable, '-B', os.path.abspath(__file__), '--other', str(self.told), *map(str, roots)])
        time.sleep(1)
        return self

    def __exit__(self, *_):
        Path(str(self.told) + '.stop').write_text('', encoding='utf-8')
        self.process.wait(60)
        self.files = json.loads(self.told.read_text(encoding='utf-8'))


def environment(name):
    folder = ENGINE / 'envs' / name
    subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(folder)], check=True)
    return folder / ('Scripts/python.exe' if WINDOWS else 'bin/python'), next(folder.glob('Lib/site-packages' if WINDOWS else 'lib/python3*/site-packages'))


def run(command, uv, cache=None):
    (PLACE / 'tmp').mkdir(exist_ok=True)
    env = {key: value for key, value in os.environ.items() if key not in ('PYTHONPATH', 'VIRTUAL_ENV')}
    env.update(FREEVIDEO_HOME=str(ENGINE), FREEVIDEO_UV=str(uv), UV_CACHE_DIR=str(cache or CACHE), PYTHONPATH=str(SOURCE),
               PYTHONDONTWRITEBYTECODE='1', **{key: str(PLACE / 'tmp') for key in ('TMPDIR', 'TEMP', 'TMP')})
    began = time.monotonic()
    result = subprocess.run(list(map(str, command)), env=env, cwd=PLACE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    text = result.stdout.decode('utf-8', 'replace')
    print('     exit code %d after %.1f s' % (result.returncode, time.monotonic() - began), flush=True)
    return result.returncode, text


def tail(text, lines=14):
    print('\n'.join('     | ' + line[:220].replace(str(PLACE), '<PLACE>') for line in text.splitlines()[-lines:]), flush=True)


def installed(site, code):
    """What is wrong with the Diffusers in this environment, or ''. It must be a copy of its own, the same as the pinned source."""
    records = [one.name for one in site.glob('diffusers-*.dist-info')]
    paths = [one.name for one in site.glob('*editable*diffusers*')]
    if len(records) != 1 or paths:
        return 'records %s, path files %s' % (records, paths)
    pinned = code / 'diffusers/src/diffusers'
    other = [str(one.relative_to(pinned)) for one in pinned.rglob('*.py')
             if not (site / 'diffusers' / one.relative_to(pinned)).is_file()
             or hashlib.sha256(one.read_bytes()).digest() != hashlib.sha256((site / 'diffusers' / one.relative_to(pinned)).read_bytes()).digest()]
    return 'not as pinned: %d files, %s' % (len(other), other[:3]) if other else ''


def main():
    ENGINE.mkdir(parents=True)
    print('This computer: %s %s, Python %s (%s)' % (platform.system(), platform.machine(), platform.python_version(), sys.version.split('[')[-1].rstrip(']')), flush=True)
    uv = Path(OPTIONS['--uv']) if '--uv' in OPTIONS else Path(engine_binding.plain(uv_restore.restore(ENGINE, 'Windows' if WINDOWS else 'Linux')))
    code = Path(engine_binding.plain(model_code.prepare(ENGINE)))
    old_way = lambda python: [uv, 'pip', 'install', '--python', python, '-e', code / 'diffusers', '--no-deps']
    step = lambda python: [python, '-m', 'freevideo_engine', 'setup', '--install-packages']

    print('== control: built here, and the folder cannot be deleted', flush=True)
    held = False
    for number in range(1, TRIES + 1):
        python, _ = environment('control-%d' % number)
        cache = PLACE / ('uv-cache-control-%d' % number)
        with Other(cache) as other:
            status, text = run(old_way(python), uv, cache)
        held = status != 0 and 'diffusers.egg-info' in text and HELD.search(text) is not None and any(other.files)
        print('     try %d: files written into the folder %s' % (number, other.files), flush=True)
        if held or status:   # another failure is not one of being late
            break
    tail(text)
    if not held:
        print('VERDICT: CANNOT TELL, the folder was never held: ' + ('the build failed for another reason' if status else 'the build ended first each time'))
        return True
    say(True, 'the way of 0.7.14 fails at that folder: it is really held on this computer')

    print('== product: a new environment', flush=True)
    python, site = environment('unified')
    with Other() as other:
        status, text = run(step(python), uv)
    if status:
        tail(text, 24)
    say(status == 0, 'the step of this version succeeds')
    say(not other.files, 'nothing of Diffusers was built on this computer', '%d builds' % len(other.files))
    if status == 0:
        found = installed(site, code)
        say(not found, 'Diffusers is there once, the same as the pinned source', found)

    print('== update: Diffusers was installed the old way', flush=True)
    python, site = environment('before')
    status, text = run(old_way(python), uv)
    before = [one.name for one in site.glob('*editable*diffusers*')]
    say(status == 0 and bool(before), 'the old way, with nobody in the way', text[-300:])
    status, text = run(step(python), uv)
    if status:
        tail(text)
    found = installed(site, code) if status == 0 else 'exit code %d' % status
    say(not found, 'the step leaves one record and no path file of the old one', found)

    print('== again: the same version number, other contents', flush=True)
    changed = site / 'diffusers/__init__.py'
    if changed.is_file():
        # A new file in its place: uv may have linked the old one to its cache.
        text = changed.read_bytes()
        changed.unlink()
        changed.write_bytes(text + b'\n# from another version\n')
        status, text = run(step(python), uv)
        found = installed(site, code) if status == 0 else 'exit code %d' % status
        say(not found, 'the step puts the right contents there', found)
    else:
        say(False, 'the step puts the right contents there', 'Diffusers is no copy of its own')
    print('VERDICT:', 'FAIL' if bad else 'PASS')
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())

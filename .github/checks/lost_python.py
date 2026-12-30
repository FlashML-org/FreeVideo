"""The Python behind the page's own environment is gone: FreeVideo is opened all the same, with nothing to press (Windows).

    python lost_python.py folder|file <source of the release before> <this source> <new empty folder>

An environment's python.exe on Windows only hands on to the Python it was made from. Once that one is gone it answers "No Python at ..." and
ends with 103. The release's own code makes such an installation here, with the real uv and every package downloaded, and opens its page.
Then the Python behind it is taken away and FreeVideo is started again, by the launcher's own Controller, as its Start key does.

  folder  the whole folder of that Python is deleted
  file    only its python.exe is, the rest of the folder stays (as security software takes one file)

  control         the release before cannot open: it ends with "No Python at". When it can, this shows nothing: CANNOT TELL
  what must hold  this version opens at the first start; the works are as they were; the next start makes nothing anew; and where the file
                  is taken away again each time as soon as it is back, the start ends, with the file named, and is not tried without end

Not shown here: the window and its card (cases of the source); an installation with the engine, whose own Python is lost as well.
On Linux, to try this check out, a small script stands for python.exe and answers as it does.

It deletes a Python, so only one that lies in the installation it made itself, and otherwise it stops. On Windows it runs on GitHub's own
machines alone, which are thrown away afterwards; elsewhere only in a new empty folder that is nobody else's (mktemp -d).

Needs: a network, the packages of the launcher and of the page. The last line is VERDICT: PASS, FAIL or CANNOT TELL; 0 for PASS alone."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import time

WINDOWS = os.name == 'nt'
if WINDOWS and (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'):
    raise SystemExit('VERDICT: CANNOT TELL, on Windows this runs only on a machine of GitHub that is thrown away afterwards')
LOST = 'No Python at '
STAND = '''#!/bin/bash
[ -x '%s' ] && exec -a "$0" '%s' "$@"
echo "No Python at '\\"%s'" >&2
exit 103
'''
bad = []


def say(good, text):
    print('PASS' if good else 'FAIL', text, flush=True)
    if not good:
        bad.append(text)
    return good


def start(source, base, taken):
    """In a process of its own: one press of Start with that source. Prints what came of it."""
    sys.path.insert(0, str(source))
    from unittest.mock import patch
    from freevideo_engine import comfy_launcher_runtime as launcher, page_environment, processes
    root, engine = base / 'FreeVideo', base / 'FreeVideo-engine'
    with socket.socket() as free:
        free.bind(('127.0.0.1', 0))
        port = free.getsockname()[1]
    controller = launcher.Controller(source)
    controller.selection = dict(root=str(root), source=str(source), engine=str(engine), url='http://127.0.0.1:%d' % port,
                                python=str(python_of(engine)), ready=True, separate=False)
    real, ensure, commands, made = processes.popen, page_environment.ensure, [], []

    def popen(command, **options):
        words = list(map(str, command))
        if 'freevideo_engine.page_service' not in words:
            commands.append([Path(words[0]).name, *words[1:3]])
            return real(command, **options)
        commands.append(['page'])
        with patch.object(sys, 'frozen', True, create=True) if WINDOWS else patch.dict(os.environ):     # as the packaged launcher starts it
            return real(command, **options)

    def again(*args, **options):
        made.append(time.monotonic())
        found = ensure(*args, **options)
        if taken:
            own(engine).unlink(missing_ok=True)
            stand(engine)
        return found
    began, error, opened = time.monotonic(), '', False
    with patch.object(processes, 'popen', popen), patch.object(page_environment, 'ensure', again), \
            patch.object(launcher.Controller, 'ensure_shortcut', lambda self, **asked: None):
        try:
            controller._connect()
        except Exception as failure:    # noqa: BLE001 - what the launcher shows
            error = '%s: %s' % (type(failure).__name__, failure)
    took, state = time.monotonic() - began, dict(controller.state)
    if state.get('status') == 'open':
        asked = http.client.HTTPConnection('127.0.0.1', port, timeout=60)
        asked.request('GET', '/app/create')
        reply = asked.getresponse()
        opened = reply.status == 200 and b'<script' in reply.read()
        error = '' if opened else 'the page answered %d' % reply.status
    controller.stop_owned_server(grace=3)
    print('SAID ' + json.dumps(dict(open=opened, status=state.get('status'), error=(error or str(state.get('error') or ''))[-3000:],
                                    seconds=round(took, 1), made=len(made), commands=commands)), flush=True)
    os._exit(0)


def python_of(engine):
    return engine / 'envs/page' / ('Scripts/python.exe' if WINDOWS else 'bin/python')


def behind(engine):
    """The Python the environment was made from, as its own note names it."""
    rows = dict(line.split(' = ', 1) for line in (engine / 'envs/page/pyvenv.cfg').read_text(encoding='utf-8').splitlines() if ' = ' in line)
    return Path(rows['home']) / ('python.exe' if WINDOWS else 'python3')


def own(engine):
    """That Python, and only when it is one of this installation's own: anything else on the computer is left alone."""
    real = behind(engine).resolve()
    folder, inside = real.parent if WINDOWS else real.parent.parent, (engine / 'python').resolve()
    if inside not in folder.parents or not inside.is_relative_to(engine.resolve()):
        raise SystemExit('VERDICT: CANNOT TELL, the environment was not made from the Python of this installation: %s' % real)
    return real


def stand(engine):
    """Not on Windows: the environment's Python is a link there. A script takes its place that hands on, or answers as python.exe does."""
    if WINDOWS:
        return
    one, base = python_of(engine), behind(engine)
    one.unlink(missing_ok=True)
    one.write_text(STAND % (base, base, base), encoding='utf-8')
    one.chmod(0o755)


def pressed(source, base, taken=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('FREEVIDEO_', 'PYTHONPATH', 'UV_', 'VIRTUAL_ENV'))}
    env.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', FREEVIDEO_LAUNCHER_HOME=str(base / 'launcher'), FREEVIDEO_DOCUMENTS_HOME=str(base / 'Documents'))
    done = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), 'start', str(source), str(base), 'taken' if taken else 'left'], env=env,
                          cwd=str(base), stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', errors='replace', timeout=1200)
    said = next((json.loads(line[5:]) for line in done.stdout.splitlines() if line.startswith('SAID ')), None)
    if said is None:
        said = dict(open=False, status='the check itself ended with %s' % done.returncode, error=(done.stderr + done.stdout)[-3000:], seconds=0, made=0, commands=[], broken=True)
    print('     %s after %s s; asked for the environment %d time(s); started: %s' % (said['status'], said['seconds'], said['made'], said['commands']), flush=True)
    for line in said['error'].splitlines():
        print('     | ' + line, flush=True)
    stand(base / 'FreeVideo-engine') if said['open'] else None
    return said


def whole(folder):
    return {str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(folder.rglob('*')) if path.is_file()}


def take(case, engine):
    gone = behind(engine)
    real, until = own(engine), time.monotonic() + 30
    folder = real.parent if WINDOWS else real.parent.parent
    while True:
        try:
            shutil.rmtree(folder) if case == 'folder' else real.unlink()
            break
        except FileNotFoundError:
            break
        except OSError:         # a process of the page that was just stopped can still have it open
            if time.monotonic() > until:
                raise
            time.sleep(1)
    if real.exists():
        raise SystemExit('VERDICT: CANNOT TELL, it could not be taken away: %s' % real)
    print('== taken away: %s' % (folder if case == 'folder' else real), flush=True)
    return gone


def only_here(work):
    """Where nothing of anybody's can be: a computer that is thrown away, or a folder that was made for this run."""
    if WINDOWS:
        return
    found = work.lstat() if work.exists() else None
    if found is None or not stat.S_ISDIR(found.st_mode) or found.st_uid != os.getuid() or stat.S_IMODE(found.st_mode) != 0o700 or any(work.iterdir()):
        raise SystemExit('VERDICT: CANNOT TELL, the folder must be new, empty and made by mktemp -d')


def main():
    case, before, now, work = sys.argv[1], *(Path(path).resolve() for path in sys.argv[2:5])
    only_here(work)
    base = work / '测试 1'
    engine, output = base / 'FreeVideo-engine', base / 'FreeVideo/output'
    for folder in (engine, output, base / 'launcher', base / 'Documents'):
        folder.mkdir(parents=True)
    (output / '作品 1.mp4').write_bytes(b'a work' * 1000)
    works = whole(output)
    print('== the release before makes the installation and opens', flush=True)
    said = pressed(before, base)
    if not said['open']:
        print('VERDICT: CANNOT TELL, the release before did not open to begin with')
        return 2
    gone = take(case, engine)
    asked = subprocess.run([str(python_of(engine)), '-c', 'pass'], capture_output=True, encoding='utf-8', errors='replace')
    print('     its environment now: exit code %s, %s' % (asked.returncode, asked.stderr.strip()), flush=True)
    print('== the release before is started', flush=True)
    said = pressed(before, base)
    if said['open'] or said.get('broken') or LOST not in said['error'] or asked.returncode != 103:
        print('VERDICT: CANNOT TELL, the release before does not fail as it did for people')
        return 2
    print('     (that is the fault)\n== this version is started', flush=True)
    said = pressed(now, base)
    if say(said['open'], 'this version opens at the first start, with nothing pressed'):
        found = behind(engine)
        say(found.is_file(), 'there is a Python behind its environment again')
        first = found.stat().st_mtime_ns, found.stat().st_size
        print('== and once more', flush=True)
        said = pressed(now, base)
        say(said['open'] and behind(engine) == found and (found.stat().st_mtime_ns, found.stat().st_size) == first
            and not [row for row in said['commands'] if row[0].startswith('uv')], 'the next start makes nothing anew')
        print('== it is taken away again each time it is back', flush=True)
        take(case, engine)
        said = pressed(now, base, taken=True)
        say(not said['open'] and not said.get('broken') and said['status'] != 'open', 'the start ends')
        say(said['made'] <= 2 and len([row for row in said['commands'] if row == ['page']]) <= 2, 'it is not tried without end')
        say(LOST in said['error'] or gone.name in said['error'], 'what it says names the file')
        print('== and is left alone after that', flush=True)
        say(pressed(now, base)['open'], 'then it opens')
    left = whole(output)
    say({name: left.get(name) for name in works} == works, 'the works are as they were')
    print('VERDICT:', 'FAIL' if bad else 'PASS', flush=True)
    return bool(bad)


if __name__ == '__main__':
    if sys.argv[1] == 'start':
        start(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4] == 'taken')
    sys.exit(main())

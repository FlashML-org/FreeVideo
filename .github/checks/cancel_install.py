"""The first installation is cancelled while it downloads and while it unpacks, gone on with at once, and finished.

    python cancel_install.py <engine source> <new empty folder>

The install is the real one, started behind the page as a new installation does; only what needs a graphics card is replaced
(whole_install.py, beside this file). A page asks every 50 ms all the while: it must never start the install again by itself.
The last line is the verdict.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
# (the step whose beginning is waited for, seconds after it): the packages arrive, then they are unpacked into the environment.
# On Windows setup fetches the wheels of PyTorch itself, before that step begins: the first moment is a wheel that has begun to arrive.
MOMENTS = (('a wheel' if os.name == 'nt' else 'unified-torch', 0 if os.name == 'nt' else 3), ('unified-packages', 2), ('unified-packages', 0))
ARRIVING = 32 << 20
wrong = []


def check(text, good, more=''):
    print('PASS' if good else 'FAIL', text, more if not good else '', flush=True)
    if not good:
        wrong.append(text)
    return good


def until(ready, seconds):
    end = time.monotonic() + seconds
    while not ready():
        if time.monotonic() > end:
            return False
        time.sleep(.05)
    return True


def arriving(engine):
    """Whether a wheel is on its way: network.download_here writes to <name>.partial until it is whole and checked."""
    for path in (engine / 'downloads' / 'torch-wheels').glob('*.partial'):
        try:
            if path.stat().st_size >= ARRIVING:
                return True
        except OSError:
            pass            # it was whole a moment later
    return False


def partials(engine):
    """{wheel that has not arrived whole: bytes of it here}"""
    sizes = {}
    for path in (engine / 'downloads' / 'torch-wheels').glob('*.partial'):
        try:
            sizes[path.name] = path.stat().st_size
        except OSError:
            pass
    return sizes


def started_by(pid):
    """Every program below that one, however it was started: curl is told nothing of the folder it loads for."""
    import psutil
    try:
        return [one for one in psutil.Process(pid).children(recursive=True)]
    except psutil.Error:
        return []


def names(programs):
    """Those that still run (their number belongs to the same start), as text."""
    import psutil
    left = []
    for one in programs:
        try:
            if one.is_running() and one.status() != psutil.STATUS_ZOMBIE:
                left.append('%d %s' % (one.pid, one.name()))
        except psutil.Error:
            pass
    return left


def running(engine):
    """Programs that run from the installation or were told of it (this process left out). On Windows uv is started from a short
    name of that folder, below one of these two (runtime_alias): on this computer nothing else has one."""
    if os.name == 'nt':
        import psutil
        places = [str(engine).lower()] + [os.path.join(os.environ[key], 'FV').lower() + '\\' for key in ('ProgramData', 'LOCALAPPDATA') if os.environ.get(key)]
        rows = []
        for one in psutil.process_iter(['pid', 'name', 'exe', 'cmdline']):         # what may not be asked is None
            told = ' '.join([one.info['exe'] or '', *(one.info['cmdline'] or ())]).lower()
            if any(place in told for place in places):
                rows.append('%d %s' % (one.info['pid'], one.info['name']))
    else:
        rows = []
        for folder in Path('/proc').glob('[0-9]*'):
            try:
                line = (folder / 'cmdline').read_bytes().replace(b'\0', b' ').decode('utf-8', 'replace')
            except OSError:
                continue
            if str(engine) in line:
                rows.append(folder.name + ' ' + line[:80])
    return [row for row in rows if row.strip() and int(row.split()[0]) != os.getpid()]


def main():
    bundle, base = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    engine = base / 'FreeVideo' / 'FreeVideo-engine'
    engine.mkdir(parents=True)
    sys.path.insert(0, str(bundle))
    from freevideo_engine.desktop_runtime import materialize_source
    source = materialize_source(bundle, engine / 'launcher' / 'source')
    os.environ.pop('CUDA_VISIBLE_DEVICES', None)
    from freevideo_engine import engine_install as ei, engine_install_routes as routes, processes
    ei.LAUNCH = ('import sys; sys.path[:0] = [sys.argv[1], %r]; import whole_install; whole_install.without_card(); '
                 'from freevideo_engine.engine_install import run; raise SystemExit(run(sys.argv[2], sys.argv[3:]))' % str(HERE))

    # Another program that was given the install's number later is left alone.
    other = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
    ei._end(other.pid, (processes.started_at(other.pid, shared=True) or 0) + 1 if os.name == 'nt' else 1)
    time.sleep(.5)
    check('another program with that number is not ended', other.poll() is None)
    check('the program that is meant is ended', ei._end(other.pid, processes.started_at(other.pid, shared=True)) and until(lambda: other.poll() is not None, 5))

    begin, by_itself, over = ei.start, [], threading.Event()
    ei.start = lambda *a, **k: by_itself.append(time.monotonic()) or ei.read(engine)
    states = []

    def page():
        while not over.wait(.05):
            try:
                states.append(routes.answer(dict(engine=str(engine)))['state'])
            except Exception as error:
                states.append(repr(error))
    kept, again = {}, []        # what the last cancel left of the wheels; a wheel that was begun anew after it
    log = lambda: ei.log_path(engine).read_text(encoding='utf-8', errors='replace').rpartition(ei.RUN_STARTED)[2] if ei.log_path(engine).is_file() else ''
    asks = threading.Thread(target=page, daemon=True)
    for number, (step, more) in enumerate(MOMENTS):
        began = time.monotonic()
        begin(engine, sys.executable, source=source)
        if number == 0:
            asks.start()
        # `more` seconds of 0: cancelled the moment the step before it ends, with files being put in place.
        there = (lambda: arriving(engine)) if step == 'a wheel' else lambda: 'STEP ' + step in log()
        # A state read while its file is replaced is 'absent' for a moment: only another one ends the wait early.
        def look():
            again.extend('%s: %d of %d' % (name, size, kept[name]) for name, size in partials(engine).items() if size < kept.get(name, 0))
            return there() or ei.read(engine)['state'] not in ('installing', 'absent')
        until(look, 900)
        check('%d: what had arrived was gone on with' % number, not again, str(again[:3]))
        if not check('%d: it came to %s' % (number, step), there() and until(lambda: ei.read(engine)['state'] == 'installing', 2), log()[-3000:]):
            break
        time.sleep(more)
        if number < 2:                              # the third time nothing comes between the step and the press
            before = running(engine)
            check('%d: it was running (%d programs) after %d s' % (number, len(before), time.monotonic() - began), before)
        below = started_by(json.loads(ei.status_path(engine).read_text(encoding='utf-8'))['pid']) if number < 2 else []
        curls = [row for row in names(below) if 'curl' in row]
        if step == 'a wheel':
            check('%d: curl was loading it' % number, curls, str(names(below)))
        pressed = time.monotonic()
        ended = ei.stop(engine)
        took = time.monotonic() - pressed
        check('%d: cancelled in %.1f s' % (number, took), ended and took < 20)
        if step == 'a wheel':
            check('%d: a wheel was still arriving' % number, partials(engine))
        check('%d: the %d programs below it ended with it, %d of them curl' % (number, len(below), len(curls)), until(lambda: not names(below), 5), str(names(below)))
        kept = partials(engine)
        check('%d: the folder is free' % number, ei._released(engine, 0))
        left = running(engine)
        check('%d: nothing of it runs' % number, not left, str(left))
        seen = len(states)
        time.sleep(8 if number < 2 else 0)          # the third time it goes on at once
        check('%d: nothing goes on writing (%s)' % (number, ', '.join('%s %d MB' % (name[:40], size >> 20) for name, size in kept.items()) or 'nothing unfinished'),
              partials(engine) == kept, '%s, then %s' % (kept, partials(engine)))
        check('%d: it stays stopped' % number, set(states[seen:]) <= {'absent'} and ei.stopped(engine), str(set(states[seen:])))
    else:
        begin(engine, sys.executable, source=source)
        check('in the end it is installed', until(lambda: ei.read(engine)['state'] not in ('installing', 'absent'), 1200) and ei.read(engine)['state'] == 'ready',
              str(ei.read(engine)) + ei.failure_text(engine)[:3000])
    over.set()
    check('the page never started it by itself', not by_itself and not [s for s in states if s not in ('absent', 'installing', 'ready')], '%d times; %s' % (len(by_itself), set(states)))
    print('VERDICT:', 'FAIL: ' + '; '.join(wrong) if wrong else 'PASS', flush=True)
    return 1 if wrong else 0


if __name__ == '__main__':
    raise SystemExit(main())

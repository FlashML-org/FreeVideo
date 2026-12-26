"""The first installation is ended from outside while FreeVideo stays open, and goes on by itself (Windows).

    python goes_on_install.py <engine source> <new work folder> <FreeVideo.exe>

"Install" is pressed on the launcher's first page. While PyTorch is on its way the installation's process is ended without a word to it,
as a security program or a crash would. Nobody presses anything: the launcher must stay open, a second run must begin by itself and go
on from the bytes that are there. That one is ended too, up to three times: it must not be started for ever.
Then the launcher is ended together with the installation, as when the computer is switched off, and opened again: its first page has
the key "Continue install". Pressed, the installation goes on to its last steps, which need a graphics card and stop there with a reason.

The card is a stand-in: a small nvidia-smi.exe, found by the PATH the launcher is started with, that answers for a card of 16 GB. The
launcher, its installation, the downloads and the folder are real. closed_install.py and card.ps1 are beside this file.

Needs: a Windows runner that is thrown away, a desktop, psutil, some 15 GB. Can not show: a real loss of power; the steps that use a card.
Pictures are in <work folder>/screens. The last line is VERDICT: PASS, FAIL or CANNOT TELL; the exit code is 0 for PASS alone."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import closed_install as base
from closed_install import CannotTell, Red, check, must, until

CONTINUE = 'Continue install'
MOST = 3                    # more runs by themselves than this is without an end
ARRIVING = 32 << 20
CARD = {'index': '0', 'uuid': 'GPU-00000000-0000-0000-0000-000000000001', 'name': 'NVIDIA GeForce RTX 4080', 'compute_cap': '8.9',
        'memory.total': '16376', 'memory.free': '15800', 'driver_version': '591.44', 'pci.bus_id': '00000000:01:00.0'}
PROGRAM = '''using System; using System.Collections.Generic;
class Card { static int Main(string[] args) {
  var told = new Dictionary<string, string> { %s };
  foreach (var arg in args) if (arg.StartsWith("--query-gpu=")) {
    var row = new List<string>();
    foreach (var key in arg.Substring(12).Split(',')) { string value; row.Add(told.TryGetValue(key.Trim(), out value) ? value : "[N/A]"); }
    Console.WriteLine(string.Join(", ", row.ToArray())); return 0; }
  Console.WriteLine("GPU 0: " + told["name"] + " (UUID: " + told["uuid"] + ")"); return 0; } }
'''


def stand_in_card(folder):
    """nvidia-smi.exe, made with the compiler every Windows has."""
    folder.mkdir()
    code, program = folder / 'card.cs', folder / 'nvidia-smi.exe'
    code.write_text(PROGRAM % ', '.join('{ "%s", "%s" }' % row for row in CARD.items()), encoding='utf-8')
    compiler = Path(os.environ['SystemRoot']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    if not compiler.is_file():
        raise CannotTell('there is no csc.exe to make the stand-in card with')
    done = subprocess.run([str(compiler), '/nologo', '/out:' + str(program), str(code)], capture_output=True, text=True, errors='replace', timeout=120)
    said = subprocess.run([str(program), '--query-gpu=name,compute_cap', '--format=csv,noheader'], capture_output=True, text=True, timeout=30).stdout if program.is_file() else ''
    if said.strip() != 'NVIDIA GeForce RTX 4080, 8.9':
        raise CannotTell('the stand-in card does not answer: %s %s' % (said, done.stdout))
    return folder


def record(engine):
    """What the installation wrote of itself, {} while its file is replaced or not there."""
    try:
        row = json.loads((engine / 'launcher/engine-install.json').read_text(encoding='utf-8'))
        return row if isinstance(row, dict) else {}
    except (OSError, ValueError):
        return {}


def mark(row):
    return row['pid'], row['started']


def at_work(engine, before=()):
    """The run that is at work, by its own word (only the installation itself writes `started`), when it is none of `before`."""
    row = record(engine)
    return row if row.get('state') == 'installing' and row.get('started') and mark(row) not in before else None


def wheels(engine):
    """{wheel of PyTorch: bytes that are here}, whole ones under their own name."""
    rows = {}
    for path in (engine / 'downloads/torch-wheels').glob('*.whl*'):
        try:
            rows[path.name.removesuffix('.partial')] = max(path.stat().st_size, rows.get(path.name.removesuffix('.partial'), 0))
        except OSError:
            pass
    return rows


def steps(engine, row):
    """The steps this run has begun, in their order: each one has a log, 03-unified-torch.log."""
    return [path.stem.partition('-')[2] for path in sorted(engine.glob('setup-runs/*-%d/[0-9][0-9]-*.log' % row['pid']))]


def under_way(engine):
    """PyTorch has begun to arrive, or its step has begun."""
    row = at_work(engine)
    return bool(row) and (max(wheels(engine).values(), default=0) >= ARRIVING or 'unified-torch' in steps(engine, row))


def end_install(row):
    """The installation's own process alone, at once. What it runs has to end with it."""
    import psutil
    try:
        process = psutil.Process(row['pid'])
        below = process.children(recursive=True)
        names = [process.name(), *(one.name() for one in below)]
        process.kill()
    except psutil.Error as error:
        raise CannotTell('the installation could not be ended: %r' % error) from None
    left = psutil.wait_procs([process, *below], timeout=20)[1]
    print('   ended at once: %s' % ', '.join(names), flush=True)
    return [str(one) for one in left]


def walk(one):
    engine = one.engine
    one.open()
    row = one.press('Install')
    if not row['done']:
        raise CannotTell('"Install" could not be pressed on the first page: %s' % row)
    runs, first = [], until(lambda: at_work(engine), 420)
    must('the installation begins', first, record(engine))
    launcher = sorted(process.pid for process in one.processes())
    must('PyTorch is on its way', until(lambda: under_way(engine) or not at_work(engine), 900) and under_way(engine), record(engine), tail(engine))

    # ended from outside, with nobody at the computer
    from freevideo_engine import engine_install
    by_itself = 0
    while by_itself <= MOST:
        now = at_work(engine)
        if not now:
            raise CannotTell('the installation came to its end before it could be ended: %s\n%s' % (record(engine), tail(engine)))
        runs.append(mark(now))
        kept, came = wheels(engine), steps(engine, now)
        left = end_install(now)
        ended = time.monotonic()
        check('%d: what it ran ended with it' % len(runs), not left, left)
        after = until(lambda: at_work(engine, runs), 45, .05)
        if not after:
            break
        by_itself += 1
        print('   %d: a new run began by itself after %.1f s, with %s here' % (len(runs), time.monotonic() - ended, {name[:24]: '%d MB' % (size >> 20) for name, size in kept.items()} or 'nothing'), flush=True)
        # Its first seconds: a wheel begun anew would be smaller than what was here.
        least = {}

        def further():
            for name, size in wheels(engine).items():
                least[name] = min(size, least.get(name, size))
            here = wheels(engine)
            return not at_work(engine) or any(size > kept.get(name, 0) for name, size in here.items()) or (
                'unified-torch' in came and 'unified-torch' in steps(engine, after))
        got = until(further, 300, .05)
        print('   %d: it was at %s; the new run is at %s, with %s' % (len(runs), came[-1:], steps(engine, after)[-1:], {name[:24]: '%d MB' % (size >> 20) for name, size in wheels(engine).items()}), flush=True)
        check('%d: it goes on from there, further than before' % (len(runs) + 1), got and at_work(engine) and all(least.get(name, size) >= size for name, size in kept.items()), kept, least, record(engine), tail(engine))
    must('ended while FreeVideo is open: it goes on by itself, nobody pressed a key', by_itself, record(engine), tail(engine))
    check('it is not started again for ever (%d times)' % by_itself, by_itself <= MOST)
    check('the launcher was open all the while', set(launcher) <= {process.pid for process in one.processes()}, launcher)
    state = engine_install.read(engine)
    check('then it is told as cut off, not as running and not as a fault', (state['state'], state['reason']) == ('failed', 'stopped') and not engine_install.says_why(engine), state, tail(engine))
    print('   what is known of the ends: %s' % engine_install.ending(engine), flush=True)

    # the launcher and the installation ended together, and opened again
    one.end()
    one.open()
    row = one.press(CONTINUE)
    must('opened again: the first page has "%s"' % CONTINUE, row['done'], row)
    kept, after = wheels(engine), until(lambda: at_work(engine, runs), 420)
    must('pressed: it goes on', after, record(engine))
    if os.environ.get('FV_WALK_ENDS_HERE'):
        return
    until(lambda: record(engine).get('state') not in ('installing', None), 2400, 1)
    state, said = engine_install.read(engine), engine_install.failure_text(engine)
    check('what was here was not fetched again', all(wheels(engine).get(name, size) >= size for name, size in kept.items()), kept, wheels(engine))
    check('it comes to the steps that need a card, and says which one stopped it', state['state'] == 'ready' or state['state'] == 'failed' and engine_install.says_why(engine), state, said)
    print('   it ended with: %s %s' % (state, said[:600]), flush=True)
    pythons = [path for path in engine.glob('envs/*/Scripts/python.exe') if path.parent.parent.name != 'page']
    done = [subprocess.run([str(path), '-I', '-X', 'utf8', '-c', 'import torch, transformers, av; print("whole")'], capture_output=True, encoding='utf-8', errors='replace', timeout=300) for path in pythons]
    check('what was cut off so often is whole: its packages load', any(one.stdout.strip() == 'whole' for one in done), pythons, [one.stderr[-800:] for one in done])


def tail(engine):
    try:
        return (engine / 'launcher/engine-install.log').read_text(encoding='utf-8', errors='replace')[-2500:]
    except OSError:
        return 'no log'


def main(make=None):
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    if make is None and (os.name != 'nt' or os.environ.get('GITHUB_ACTIONS') != 'true'):
        raise SystemExit('This moves the mouse, installs and ends processes: only on a Windows runner that is thrown away.')
    source, work, exe = (Path(value).resolve() for value in sys.argv[1:])
    if work.exists() and any(work.iterdir()):
        raise SystemExit('the work folder must be new')
    (work / 'screens').mkdir(parents=True)
    for name in ('CUDA_VISIBLE_DEVICES', 'FREEVIDEO_PAGE_ENVIRONMENT', 'FREEVIDEO_HOME'):
        os.environ.pop(name, None)
    sys.path.insert(0, str(source))
    verdict, one = 'CANNOT TELL', None
    try:
        card = (make.card if make else stand_in_card)(work / 'card')
        one = (make or base.Launcher)(exe, work / 'try', work / 'screens')
        one.env['PATH'] = str(card) + os.pathsep + one.env.get('PATH', '')
        walk(one)
        verdict = 'FAIL' if base.bad else 'PASS' if base.told else 'CANNOT TELL'
    except Red:
        verdict = 'FAIL'
    except Exception as error:      # noqa: BLE001 - the last line is always the verdict
        print('BAD the check itself could not go on: %s: %s' % (type(error).__name__, error), flush=True)
        verdict = 'FAIL' if base.bad else 'CANNOT TELL'
    finally:
        if one is not None:
            try:
                one.end()
                if row := at_work(one.engine):
                    end_install(row)
            except Exception as error:      # noqa: BLE001
                print('   NOTE at the end: %r' % error, flush=True)
    for name in base.bad:
        print('bad:', name)
    print('VERDICT:', verdict, flush=True)
    return 0 if verdict == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())

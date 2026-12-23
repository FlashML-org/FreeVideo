"""Windows: a small file one process rewrites while another reads it.

    python windows_shared_file_check.py SOURCE WORK [SECONDS]

SOURCE  a FreeVideo source folder (holds freevideo_engine/shared_file.py)
WORK    a new, empty folder for the files of this check
SECONDS how long each of the two sides runs (default 60)

The writer replaces the file every few milliseconds while a second process reads it as often: a download's progress and the launcher,
many times faster. Two sides, counted apart:

  plain    os.replace and Path.read_text alone (how it was written before)
  product  shared_file.replace and shared_file.read_text of the source under test

PASS         the plain side was refused at least once, and the product side was never refused, never read a broken file and
             ended with the last value written
FAIL         the product side was refused, read a broken file or lost the last value
CANNOT TELL  the plain side was never refused (or this is not Windows): the check could not have found the fault

Standard library only. The last line is the verdict; the exit code is 0 only for PASS.
"""
import importlib
import json
import multiprocessing
import os
from pathlib import Path
import sys
import time

PAD = 'x' * 4000        # about the size of a real queue file
PAUSE = .002            # a reader has the file open for a small part of the time, as in use; never pausing, it would nearly always


def tools(source, side):
    if side == 'plain':
        return os.replace, lambda path: Path(path).read_text(encoding='utf-8')
    sys.path.insert(0, str(source))
    module = importlib.import_module('freevideo_engine.shared_file')
    return module.replace, module.read_text


def name(error):
    code = getattr(error, 'winerror', None)
    return 'WinError %s' % code if code else type(error).__name__


def read_for_ever(source, side, target, stop, answers):
    _, read_text = tools(source, side)
    reads, refused, broken, last = 0, {}, 0, -1
    while not stop.is_set():
        try:
            value = json.loads(read_text(target))
            broken += value['pad'] != PAD or value['n'] < last      # half a file, or an older one after a newer one
            last = value['n']
            reads += 1
        except OSError as error:
            refused[name(error)] = refused.get(name(error), 0) + 1
        except (ValueError, KeyError):
            broken += 1
        time.sleep(PAUSE)
    answers.put(dict(reads=reads, refused=refused, broken=broken))


def run(source, work, side, seconds):
    replace, _ = tools(source, side)
    target, part = work / (side + '.json'), work / (side + '.json.part')
    target.write_text(json.dumps(dict(n=0, pad=PAD)), encoding='utf-8')
    stop, answers = multiprocessing.Event(), multiprocessing.Queue()
    reader = multiprocessing.Process(target=read_for_ever, args=(str(source), side, str(target), stop, answers), daemon=True)
    reader.start()
    began = time.monotonic()
    writes, refused, slowest, n, written = 0, {}, 0.0, 0, 0
    while time.monotonic() - began < seconds:
        n += 1
        part.write_text(json.dumps(dict(n=n, pad=PAD)), encoding='utf-8')
        before = time.monotonic()
        try:
            replace(part, target)
            writes, written = writes + 1, n
        except OSError as error:
            refused[name(error)] = refused.get(name(error), 0) + 1
        slowest = max(slowest, time.monotonic() - before)
        time.sleep(PAUSE)
    stop.set()
    read = answers.get(timeout=30)
    reader.join(30)
    kept = json.loads(target.read_text(encoding='utf-8'))['n']
    print('%-8s writes %d, refused %s, slowest %.2f s; reads %d, refused %s, broken %d; last value %s'
          % (side, writes, refused or 0, slowest, read['reads'], read['refused'] or 0, read['broken'],
             'kept' if kept == written else 'LOST (%d, not %d)' % (kept, written)), flush=True)
    return dict(writes=writes, reads=read['reads'], write_refused=sum(refused.values()), read_refused=sum(read['refused'].values()),
                broken=read['broken'], kept=kept == written)


def verdict(windows, plain, product):
    if product['write_refused'] or product['read_refused'] or product['broken'] or not product['kept']:
        return 'FAIL'
    if not windows or not plain['write_refused'] or not product['writes'] or not product['reads']:
        return 'CANNOT TELL'
    return 'PASS'


def main(arguments):
    if len(arguments) not in (2, 3):
        print(__doc__)
        return 'CANNOT TELL'
    source, work = Path(arguments[0]).resolve(), Path(arguments[1]).resolve()
    seconds = float(arguments[2]) if len(arguments) == 3 else 60.0
    if not (source / 'freevideo_engine' / 'shared_file.py').is_file():
        print('No freevideo_engine/shared_file.py in SOURCE')
        return 'FAIL'
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        print('WORK is not empty')
        return 'CANNOT TELL'
    return verdict(os.name == 'nt', *(run(source, work, side, seconds) for side in ('plain', 'product')))


if __name__ == '__main__':
    try:
        said = main(sys.argv[1:])
    except Exception as error:
        print('The check itself stopped: %s' % name(error))
        said = 'CANNOT TELL'
    print('VERDICT: ' + said)
    sys.exit(0 if said == 'PASS' else 1)

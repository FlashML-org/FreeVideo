"""The packaged FreeVideo.exe is open, and a program that clears temporary files goes over the folder it unpacked itself into (Windows).

    python unpacked_kept.py <case> <new work folder> <version>

version: a folder as for back_check.py. Its launcher is opened as a person opens it. Then the folder _MEI… is cleared in the two ways such
programs use, `del /f /s /q` and Remove-Item -Recurse -Force: what is in use stays, everything else goes.

  new     nothing may be gone: every file an ordinary start unpacks is there, the window shows other pages, and FreeVideo answers. When the
          launcher then ends, its folder is taken away as always.
  before  the control, a version from before this: base_library.zip must be gone, or the clearing here says nothing about it. The last
          line is DONE.

Otherwise the last line is VERDICT: PASS, FAIL, NOT CLOSED or CANNOT TELL; 0 for PASS or DONE."""
import os
from pathlib import Path
import subprocess
import sys
import time

from back_check import CannotTell, NotClosed, Version
from clicks import Red, new_folder, throwaway
from self_back_check import Watcher, files_in, remember_files, until

LIBRARY = 'base_library.zip'
HOLDS = 'freevideo_engine/unpacked_files.py'


def clear(folder):
    """As a cleaner does, and how each told of what it could not take."""
    ways = (['cmd.exe', '/d', '/c', 'del', '/f', '/s', '/q', str(folder / '*')],
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
             "Get-ChildItem -LiteralPath $env:CLEARED -Recurse -Force -File | Remove-Item -Force -ErrorAction SilentlyContinue"])
    env = {key: value for key, value in os.environ.items() if key.upper() != 'PSMODULEPATH'}
    for words in ways:
        done = subprocess.run(words, env=dict(env, CLEARED=str(folder)), stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
        print('   %s ended with %s' % (words[0], done.returncode), flush=True)


def only_folder(person):
    """The one folder of unpacked files the open launcher uses."""
    until(30, lambda: len(person.unpacked(person.table())) == 1)
    rows = person.table()
    person.show('open', rows)
    used = person.unpacked(rows)
    if len(used) != 1:
        raise CannotTell('one open launcher should use one folder: %s' % used)
    return person.work / 'Temp' / used.pop(), rows


def ended(rows):
    """End the program inside; the one around it, which unpacked the files, takes them away then."""
    import psutil
    pids = {pid for pid, _ in rows}
    inner = [(pid, began) for (pid, began), row in rows.items() if row['parent'] in pids]
    if len(inner) != 1:
        raise CannotTell('the program inside was not told from the one around it: %s' % rows)
    process = psutil.Process(inner[0][0])
    if process.create_time() != inner[0][1]:
        raise CannotTell('the program inside ended by itself')
    process.kill()


def walk(case, person, version):
    person.install(version, person.download(version, 'FreeVideo.exe'))
    remember_files(person, version, version.runs)
    person.click(version.runs)
    began = time.monotonic()
    if not until(180, lambda: person.noted_at() > person.noted):
        raise CannotTell('the launcher did not open')
    print('   open %.1f s after the click' % (time.monotonic() - began), flush=True)
    time.sleep(15)          # as on a computer where it stands open
    folder, rows = only_folder(person)
    was = files_in(folder)
    if LIBRARY not in was or person.first - was:
        raise CannotTell('files are missing before anything was cleared: %s' % sorted(person.first - was)[:5])
    clear(folder)
    gone = sorted(was - files_in(folder))
    print('   %d of %d files are gone%s' % (len(gone), len(was), ', such as %s' % gone[:6] if gone else ''), flush=True)
    if case == 'before':
        if LIBRARY not in gone:
            raise CannotTell('the clearing did not take %s from the earlier version either' % LIBRARY)
        person.window('after the clearing', rows)       # only told
        person.picture('after the clearing')
        return
    person.check('a cleaner takes none of the files the open launcher unpacked', not gone, gone[:6])
    person.whole('after the clearing', person.table())
    person.window('after the clearing', person.table(), 'Models,Terminal,Launch')
    ended(person.table())
    left = until(60, lambda: not folder.exists())
    person.check('the launcher ended: its folder is taken away', left, sorted(files_in(folder))[:6] if folder.exists() else '')


def main():
    if len(sys.argv) != 4 or sys.argv[1] not in ('new', 'before'):
        raise SystemExit(__doc__)
    throwaway()
    case, work = sys.argv[1], new_folder(sys.argv[2])
    person, verdict = Watcher(work, 'en'), 'CANNOT TELL'
    try:
        version = Version(Path(sys.argv[3]).resolve(), work)
        holds = (version.bundle / 'engine-source' / HOLDS).is_file()
        if holds != (case == 'new'):
            raise CannotTell('%s %s its unpacked files' % (version.name, 'holds' if holds else 'does not hold'))
        walk(case, person, version)
        verdict = 'FAIL' if person.failed and case == 'new' else 'PASS'
    except Red as error:
        print('STOPPED after', error, flush=True)
        verdict = 'FAIL' if case == 'new' else verdict
    except CannotTell as error:
        print('STOPPED', error, flush=True)
        verdict = 'NOT CLOSED' if isinstance(error, NotClosed) else verdict
    except Exception:
        import traceback
        traceback.print_exc()
    finally:
        try:
            person.close()
        except CannotTell as error:
            print(error, flush=True)
            verdict = 'NOT CLOSED'
    for text in person.failed:
        print('failed:', text)
    if case == 'before' and verdict == 'PASS':
        print('DONE, only told: the version before loses %s to a cleaner while it is open' % LIBRARY, flush=True)
        return 0
    print('VERDICT:', verdict, flush=True)
    return 0 if verdict == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())

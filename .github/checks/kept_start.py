"""What unpacking costs each time FreeVideo.exe is opened: the usual start, and one that uses the files an earlier start unpacked. (Windows)

    python kept_start.py <new work folder> <folder of a release: FreeVideo.exe and update-windows.json>

The release is the published one and is not changed. It is opened once as a double click opens it; what it unpacked is copied beside it. Then
both ways take turns: the usual double click, and the same program told where those files are (the three variables its own first process
hands to the second one). Each time: seconds to the first window that can be seen. After the last one the copied files are compared with the
first list, and one file is taken away to see how such a start ends."""
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time

import back_check
import first_click

TURNS, LONGEST = 5, 120


def until_window(click, ended=None):
    began = time.monotonic()
    click()
    while time.monotonic() - began < LONGEST:
        if first_click.windows_now():
            return round(time.monotonic() - began, 2)
        if ended and ended() is not None:
            return None
        time.sleep(.02)
    return None


def unpacked(computer):
    """The folder the program that runs now unpacked itself to."""
    found = sorted(Path(computer.env['TMP']).glob('_MEI*'), key=lambda path: path.stat().st_ctime)
    if not found:
        raise SystemExit('no unpacked folder was found')
    return found[-1]


def files(folder):
    return {path.relative_to(folder).as_posix(): path.stat().st_size for path in folder.rglob('*') if path.is_file()}


def main():
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise SystemExit('this puts icons on the desktop and ends programs: it runs only on a computer of GitHub that is thrown away afterwards')
    work, folder = (Path(value).resolve() for value in sys.argv[1:3])
    work.mkdir(parents=True)
    print(first_click.aside(first_click.protection), '; processors:', os.cpu_count(), flush=True)
    version, place = back_check.Version(folder, work), work / 'computer'
    place.mkdir()
    (place / 'Downloads').mkdir()
    computer = back_check.Computer(place)
    icons, rows = [], dict(usual=[], kept=[])
    try:
        runs = Path(shutil.copy2(version.launcher, place / 'Downloads' / back_check.LAUNCHER))
        made = computer.code(version, back_check.INSTALL, version.update, computer.place, back_check.free_port())
        if made.returncode:
            raise back_check.CannotTell('the stand-in installation was not made: ' + made.stderr[-1500:])
        icons = json.loads(made.stdout.splitlines()[-1])
        click, started = computer.icon(str(runs)), []
        print('first of all, usual:', until_window(click), 's', flush=True)
        time.sleep(5)
        there = unpacked(computer)
        began = time.monotonic()
        keep = runs.parent / 'kept' / '_MEI00000000kept'
        shutil.copytree(there, keep)
        have = files(keep)
        print('kept: %d files, %.0f MB, copied in %.1f s; as unpacked: %s' % (len(have), sum(have.values()) / 1e6, time.monotonic() - began, have == files(there)), flush=True)
        first_click.nothing_runs(computer)

        def again():
            env = {**computer.env, '_PYI_ARCHIVE_FILE': str(runs), '_PYI_PARENT_PROCESS_LEVEL': '0', '_PYI_APPLICATION_HOME_DIR': str(keep)}
            started[:] = [subprocess.Popen([str(runs)], env=env, cwd=runs.parent)]
        for turn in range(TURNS):
            for name, how in (('usual', click), ('kept', again)) if turn % 2 == 0 else (('kept', again), ('usual', click)):
                time.sleep(3)
                rows[name].append(until_window(how))
                print(turn, name, rows[name][-1], 's', flush=True)
                time.sleep(3)
                first_click.nothing_runs(computer)
        print('the kept files afterwards are the same:', files(keep) == have, flush=True)
        for name in ('base_library.zip', 'python312.dll'):
            away = next(iter(keep.rglob(name)), None)
            if away is None:
                continue
            away.rename(away.with_name(name + '.away'))
            took = until_window(again, lambda: started[0].poll())
            print('without', name, ': window after', took, 's, ended with', started[0].poll(), flush=True)
            first_click.nothing_runs(computer)
            away.with_name(name + '.away').rename(away)
    finally:
        computer.close()
        for icon in icons:
            Path(icon).unlink(missing_ok=True)
    for name, found in rows.items():
        seen = [value for value in found if value is not None]
        print('MIDDLE', name, statistics.median(seen) if seen else None, 's of', found, flush=True)
    if None in rows['kept'] or len(rows['kept']) != TURNS:
        raise SystemExit('VERDICT: the kept files were not enough to open')
    print('VERDICT: READ', flush=True)


if __name__ == '__main__':
    main()

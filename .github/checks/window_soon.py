"""How long FreeVideo's launcher takes from its first line to its first picture, before a change and after it. (Windows)

    python window_soon.py <source before> <source after> <new work folder>

Both are started from their source with an installation that has nothing in it, in turn, each in a folder of its own under the work
folder. A start is the program's own main(); it ends at the first picture. `clock` is what a person waits, `own` what the processor of this
program worked. Then one start of each says what Qt does with the window files it compiled: whether it stores them and finds them again."""
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys

TURNS = 6
START = r'''
import os, sys, time
t0, c0 = time.perf_counter(), time.process_time()
source, home = sys.argv[1:3]
os.environ.update(FREEVIDEO_LAUNCHER_HOME=home, FREEVIDEO_DOCUMENTS_HOME=home)
sys.path.insert(0, source)
sys.argv = ['FreeVideo']
from freevideo_engine import modern_launcher
made = modern_launcher.create_ui
def create_ui(*args, **values):
    app, engine, window, bridge = made(*args, **values)
    from PySide6.QtCore import QTimer
    seen = []
    def drawn():
        if not seen:
            seen.append(1)
            print('SEEN %.3f %.3f' % (time.perf_counter() - t0, time.process_time() - c0), flush=True)
            QTimer.singleShot(0, app.quit)
    window.frameSwapped.connect(drawn)
    return app, engine, window, bridge
modern_launcher.create_ui = create_ui
modern_launcher.main()
'''


def start(source, home, **more):
    home.mkdir(parents=True, exist_ok=True)
    done = subprocess.run([sys.executable, '-c', START, str(source), str(home)], capture_output=True, text=True, encoding='utf-8', errors='replace',
                          timeout=180, cwd=home, env={**os.environ, **more})
    seen = [line.split()[1:] for line in done.stdout.splitlines() if line.startswith('SEEN ')]
    if len(seen) != 1:
        print(done.stdout[-2000:], done.stderr[-4000:], sep='\n', flush=True)
        raise SystemExit('no first picture: exit code %s' % done.returncode)
    return tuple(map(float, seen[0])), done.stderr


def main(before, after, work):
    work = Path(work)
    work.mkdir(parents=True)
    sources = dict(before=Path(before).resolve(), after=Path(after).resolve())
    rows = {name: [] for name in sources}
    for name, source in sources.items():
        start(source, work / ('first-' + name))         # Python's own files are compiled, Windows has read both
    for turn in range(TURNS):       # each in a folder that is new, but with what Qt and Python kept: a start as most are
        for name in (('before', 'after') if turn % 2 == 0 else ('after', 'before')):
            rows[name].append(start(sources[name], work / ('%s-%d' % (name, turn)))[0])
    for name, found in rows.items():
        print('%-7s clock middle %.2f s (%s)  own middle %.2f s' % (name, statistics.median(r[0] for r in found),
              ' '.join('%.2f' % r[0] for r in found), statistics.median(r[1] for r in found)), flush=True)
    bare = {name: [] for name in sources}
    for turn in range(3):           # and with nothing kept of the window, as in a package that is unpacked somewhere else each time
        for name in sources:
            bare[name].append(start(sources[name], work / ('bare-%s-%d' % (name, turn)), QML_DISABLE_DISK_CACHE='1')[0][0])
    for name, found in bare.items():
        print('%-7s nothing kept: clock middle %.2f s (%s)' % (name, statistics.median(found), ' '.join('%.2f' % r for r in found)), flush=True)
    for name, source in sources.items():
        home = work / ('cache-' + name)
        for turn in ('first', 'second'):
            _, said = start(source, home, QT_LOGGING_RULES='qt.qml.diskcache.debug=true', QT_FORCE_STDERR_LOGGING='1')
            lines = [line for line in said.splitlines() if 'Main.qml' in line or 'rror' in line]
            print(name, turn, 'start, what Qt says of the main file:', *(lines[:6] or ['nothing']), sep='\n  ', flush=True)
    (work / 'rows.json').write_text(json.dumps(rows), encoding='utf-8')
    if statistics.median(r[0] for r in rows['after']) > 1.1 * statistics.median(r[0] for r in rows['before']):
        raise SystemExit('the window is there later than before')


if __name__ == '__main__':
    main(*sys.argv[1:])

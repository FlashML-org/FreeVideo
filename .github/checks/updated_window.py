r"""The launcher's window as it is after a small update: on Windows its code is then read from a folder spelled with \\?\ in front.

    python updated_window.py <the source of this version> <the source of 0.8.1> <new empty folder>

Every page is opened in the launcher's own window. What a page reads by a name relative to itself has to be there: the wordmark, the
Speed page with its keys, every other page and picture. 0.8.1 is opened in the same way, and there the Speed page and the wordmark have
to be missing, as they were on such a computer: otherwise this check would not see it. Only Windows has that spelling; on another
system this version alone is judged.

What stands in: the installation has a record and the code of that version, and no engine; the graphics card is one that is said to be
there. The source is a copy of this repository, in a folder with a space and Chinese characters in its name.

Needs: a desktop, PySide6, psutil; accel_window.py and what that needs beside this file. The last line is VERDICT: PASS, FAIL or
CANNOT TELL; 0 for PASS alone."""
import json
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace

import accel_window
from accel_window import CUDNN, FASTEST, WINDOW, opened
from back_check import CannotTell

WINDOWS = os.name == 'nt'
BEGIN, END = "# As the launcher's own start does", "print('runs as'"
MADE = "until(lambda: window.findChild(object, 'accelPane') is not None"

WALK = r'''
import re
from PySide6.QtCore import QUrl
from PySide6.QtQml import qmlContext
folder = Path(launcher_accel.__file__).parent / 'launcher'
base = qmlContext(window).baseUrl()
named = sorted({name for page in folder.glob('*.qml') for name in re.findall(r'"(\.\./assets/[^"]+|[A-Z]\w+\.qml)"', page.read_text(encoding='utf-8'))})
said.update(folder=str(folder), named=named, missing=[name for name in named if not os.path.exists(base.resolved(QUrl(name)).toLocalFile())], undrawn={}, pages=[])
def undrawn():
    """The pictures in sight that have an address and no size: they could not be read."""
    found = []
    for one in every():
        if not one.metaObject().className().startswith('QQuickImage'): continue
        address = one.property('source')
        if address and address.toString() and not one.implicitWidth(): found.append(address.toString().rpartition('/')[2])
    return sorted(set(found))
for page in ('launcher', 'setup', 'navModels', 'navAccel', 'navTerminal', 'settingsButton'):
    if page in ('launcher', 'setup'): window.setProperty('pane', 'page'); s.page = page
    else: click(page)
    if page == 'navAccel':
        end = time.monotonic() + 20
        while time.monotonic() < end and not any(one.objectName().startswith('accelLayer_') for one in every()): pump(1)
        pump(10)
        names = lambda: {one.objectName().partition('_')[0] for one in every() if one.objectName().startswith('accel')}
        found = names()
        if 'accelMore' in found and 'accelUndo' not in found:       # a narrow page has its undo in the menu of that key
            click('accelMore'); picture('updated-menu'); found |= names(); QTest.keyClick(window, Qt.Key_Escape); pump(4)
        said['speed'] = sorted(found)
    picture('updated-' + page)
    said['pages'].append(page)
    if undrawn(): said['undrawn'][page] = undrawn()
mark = item('brandWordmark')
said.update(wordmark=bool(mark) and mark.implicitWidth() > 0, wrong=wrong)
print(json.dumps(said))
sys.stdout.flush()
print('all is said', file=sys.stderr, flush=True)
leave = window.close
'''


def window():
    """The window of accel_window.py, with this walk, and its code read from the folder it is given and from nowhere else."""
    before, mark, rest = WINDOW.partition(BEGIN)
    _, end, rest = rest.partition(END)
    first, made, _ = rest.partition(MADE)
    if not (mark and end and made):
        raise CannotTell('accel_window.py is written otherwise now')
    return before + "source.ACTIVE = None\nruns = Path(bundle) / 'engine-source'\n" + end + first + WALK


def spelled(path):
    """As the launcher spells the folder of a small update: freevideo_source_bootstrap.io_path."""
    return Path(('\\\\?\\' if WINDOWS else '') + str(Path(path).resolve()))


def look(name, source, work):
    bundle = work / ('更新 ' + name)
    shutil.copytree(source, bundle / 'engine-source', ignore=lambda folder, names: [one for one in names if one in ('app_dist', '__pycache__')
                                                                                         or Path(folder) == source and one in ('.git', 'tests', 'docs', 'new', 'before')])
    version = SimpleNamespace(folder=bundle, bundle=spelled(bundle), launcher=Path(sys.executable))
    house = accel_window.House(work / ('电脑 ' + name), version, 'http://127.0.0.1:9')
    done = house.code(version, opened(window()), house.engine, house.pictures, name, 'en', CUDNN, FASTEST)
    rows = done.stdout.strip().splitlines()
    if done.returncode or not rows:
        raise CannotTell('the window of %s came to no end, exit code %s: %s' % (name, done.returncode, done.stderr[-3000:]))
    said = json.loads(rows[-1])
    print(name, json.dumps(said, ensure_ascii=False), flush=True)
    if not said['shown'] or WINDOWS and not said['folder'].startswith('\\\\?\\'):
        raise CannotTell('the window is not on the screen, or its code is not read from such a folder')
    return said


def main(now, before, work):
    work.mkdir(parents=True)
    say = accel_window.say
    accel_window.OPEN[0] = True
    said = look('now', now, work)
    say(not said['missing'], 'every page and picture that a page names is found (%d)' % len(said['named']), said['missing'])
    say(said['wordmark'], 'the wordmark is drawn')
    say(not said['undrawn'], 'no picture in sight is without its file', said['undrawn'])
    there = set(said['speed'])
    say({'accelMore', 'accelLayer'} <= there and there & {'accelUndo', 'accelUndoRow'}, 'the Speed page is there, with its keys and its pyramid', said['speed'])
    say(len(said['pages']) == 6 and not said['wrong'], 'all six pages were opened, and none has a fault of its own', said['pages'], said['wrong'])
    if WINDOWS:
        said = look('0.8.1', before, work)
        say('AccelPage.qml' in said['missing'] and 'accelMore' not in said['speed'] and not said['wordmark'],
            'in the same way 0.8.1 has neither its Speed page nor its wordmark: this check sees it', said['missing'], said['speed'], said['wordmark'])
    else:
        print('NOTE 0.8.1 was not opened: only Windows has that spelling')


if __name__ == '__main__':
    try:
        main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
    except CannotTell as error:
        print('VERDICT: CANNOT TELL,', error)
        sys.exit(2)
    print('VERDICT:', 'FAIL, ' + '; '.join(accel_window.bad) if accel_window.bad else 'PASS')
    sys.exit(bool(accel_window.bad))

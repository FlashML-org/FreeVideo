"""After an update the icons ask nothing; an older file the person downloads afterwards does (Windows).

    python icon_question.py <en|zh> <new work folder> <earlier> <newer>

earlier, newer: folders as for back_check.py. The icons are the ones earlier's own code puts on the desktop and into the Start menu.

  1  earlier updated itself; the desktop icon, which still starts earlier's copy, is opened once: newer runs, without a question.
  2  newer has renewed both icons by then; each opens newer, without a question.
  3  the file that was opened all along opens newer, without a question: it is older than the update.
  4  earlier's file, downloaded after the update, asks. The window is closed, and nothing opens.
  5  opened again and answered with "Continue", the same file opens newer.
  6  the desktop icon still opens newer, without a question.

"Without a question" is not looked for on the screen: a question that nobody answers keeps every version from opening, and here
nobody answers. The last line is VERDICT: PASS, FAIL or CANNOT TELL; the exit code is 0 for PASS alone."""
import json
from pathlib import Path
import sys
import time

from back_check import ICON, CannotTell, Version, sha, take
from clicks import Person, new_folder, throwaway, walk


def names(person, version):
    """The program each icon starts, read by Windows."""
    done = person.code(version, ICON, *person.icons)
    if done.returncode or not done.stdout.strip():
        raise CannotTell('the icons were not read: ' + done.stderr[-800:])
    found = json.loads(done.stdout.splitlines()[-1])
    return {path: found.get(path) for path in person.icons}


def start(program, version):
    return bool(program) and Path(program).is_file() and sha(program) == version.sha


def steps(person, first, newest):
    person.install(first, person.download(first, 'FreeVideo.exe'))
    if len(person.icons) != 2:
        raise CannotTell('an icon on the desktop and one in the Start menu were expected: %s' % person.icons)
    desktop, menu = person.icons
    take(person, first, newest)
    before = names(person, first)
    if not all(start(program, first) for program in before.values()):
        raise CannotTell('the icons do not start %s before the update is opened: %s' % (first.name, before))

    person.click(desktop)
    person.runs('the desktop icon, first time after the update', newest, newest.runs)
    end = time.monotonic() + 150
    while True:
        now = names(person, first)
        renewed = all(start(program, newest) for program in now.values())
        if renewed or time.monotonic() >= end:
            break
        time.sleep(3)
    person.check('both icons name %s now' % newest.name, renewed, now)
    person.close()
    if renewed:
        for how, icon in (('the desktop icon', desktop), ('the Start menu', menu)):
            person.click(icon)
            person.runs(how + ', renewed', newest, Path(now[icon]).resolve())
            person.close()
    person.click(first.runs)
    person.runs('the file opened all along', newest, newest.runs)
    person.close()

    words = person.words(first, 'ask_older_version', first.name, newest.name)
    file = person.download(first, 'FreeVideo (1).exe')
    person.later(file, newest.runs)
    person.click(file)
    person.question('the older file downloaded now', words, file, 'close')
    person.nothing('the older file, closed')
    person.close()
    person.click(file)
    person.question('the older file again', words, file, 'accept')
    person.runs('the older file, continue', newest, newest.runs)
    person.close()

    now = names(person, first)[desktop]
    person.click(desktop)
    person.runs('the desktop icon in the end', newest, Path(now).resolve() if start(now, newest) else newest.runs)
    person.close()


def main():
    if len(sys.argv) != 5 or sys.argv[1] not in ('en', 'zh'):
        raise SystemExit(__doc__)
    throwaway()
    language, work = sys.argv[1], new_folder(sys.argv[2])
    try:
        versions = [Version(Path(folder).resolve(), work) for folder in sys.argv[3:]]
    except CannotTell as error:
        print(error, '\nVERDICT: CANNOT TELL', flush=True)
        return 1
    print('%s: %s' % (language, ' -> '.join('%s (%s)' % (version.name, version.sha) for version in versions)), flush=True)
    person = Person(work, language)
    return walk(person, versions, lambda: steps(person, *versions))


if __name__ == '__main__':
    sys.exit(main())

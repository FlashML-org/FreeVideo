"""An older or a newer file of FreeVideo is opened by hand, and the question that comes is answered with the mouse (Windows).

    python version_question.py <key|own|asked> <en|zh> <new work folder> <earlier> <newer>

earlier, newer: folders as for back_check.py (`describe` makes the one of a package that is not published).

  key    earlier updated itself to newer, and newer's own code went back. newer's file, downloaded again, asks: "keep" opens
         earlier; again with the box ticked; after that it opens earlier without a question.
  own    what newer itself asks one day, when it is the older file: a made-up next version (the same file under a later number)
         came with an update. Closed: nothing opens. "Go back": the wish is written and the next version is opened to do it.
         "Continue" with the box ticked: the next version, and from then on no question. earlier is not used.
  asked  as key, but the way back is asked for as well: earlier's file, downloaded again, asks, and "go back" is pressed. That
         window is earlier's own code: 0.7.8 opens nothing after that key (repaired in 0.7.9 by 7f5e75c36c), so from 0.7.8 this
         case is red, and says nothing against newer.

The last line is VERDICT: PASS, FAIL or CANNOT TELL; the exit code is 0 for PASS alone. Pictures are in <work folder>/screens."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

from back_check import BACK, OPENS, CannotTell, Version, take
from clicks import Person, Watch, new_folder, throwaway, walk


def kept(person, first, newest):
    """After going back: newer's own file asks, and the version in use is kept."""
    words = person.words(newest, 'ask_newer_version', first.name, newest.name)
    file = person.download(newest, 'FreeVideo (2).exe')
    for how, tick in (('the newer file', False), ('the newer file again', True)):
        person.click(file)
        person.question(how, words, file, 'reject', tick)
        person.runs(how + ', kept', first, first.runs)
        saved = person.note('newer-ask.json')
        right = (saved or {}).get('choice') == 'old' and saved.get('revision') == newest.revision if tick else saved is None
        person.check('%s: the answer is %s for the next time' % (how, 'remembered' if tick else 'not remembered'), right, saved)
        person.close()
    person.click(file)
    person.runs('the newer file once more, without a question', first, first.runs)
    person.close()


def updated(person, first, newest):
    """The computer of a person who let earlier update itself."""
    person.install(first, person.download(first, 'FreeVideo.exe'))
    take(person, first, newest)
    person.click(first.runs)
    person.runs('after the update, the file opened all along', newest, newest.runs)
    person.close()


def key(person, first, newest):
    updated(person, first, newest)
    person.mark()
    done = person.code(newest, BACK, newest.update, 'no')
    if done.returncode:
        raise CannotTell('%s did not go back: %s' % (newest.name, done.stderr[-1500:]))
    person.runs('gone back', first, first.runs)
    person.close()
    kept(person, first, newest)


def asked(person, first, newest):
    updated(person, first, newest)
    words = person.words(first, 'ask_older_version', first.name, newest.name)
    file = person.download(first, 'FreeVideo (1).exe')
    person.later(file, newest.runs)
    person.click(file)
    person.question('the older file', words, file, 'reject')
    # newer opens first, moves the engine back, and opens the version it was asked for: from the file that one ran from before.
    person.runs('the older file, go back', first, first.runs, limit=2 * OPENS)
    person.close()
    kept(person, first, newest)


def own(person, newest):
    person.install(newest, person.download(newest, 'FreeVideo.exe'))
    value = json.loads(newest.update.read_text(encoding='utf-8'))
    major, minor, patch = map(int, newest.name.split('.'))
    value.update(product_version='%d.%d.%d' % (major, minor, patch + 1), revision='0' * 39 + '1', built_at=value['built_at'] + 1)
    folder = person.work / 'next'
    folder.mkdir()
    (folder / newest.update.name).write_text(json.dumps(value), encoding='utf-8')
    coming = SimpleNamespace(name=value['product_version'], revision=value['revision'], update=folder / newest.update.name, launcher=newest.launcher)
    take(person, newest, coming)
    # The same bytes say the same version number about themselves; the file they run from tells which of the two was opened.
    words = person.words(newest, 'ask_older_version', newest.name, coming.name)
    file = person.download(newest, 'FreeVideo (1).exe')
    person.later(file, coming.runs)
    wish = person.home / 'updates/go-back.json'

    def answer(how, press, tick=False):
        with Watch(wish) as seen:
            person.click(file)
            person.question(how, words, file, press, tick)
            if press == 'close':
                person.nothing(how)
            else:
                person.runs(how + ', ' + press, newest, coming.runs)
        wants = (seen.found or {}).get('revision')
        person.check('%s: going back is %s' % (how, 'wished for' if press == 'reject' else 'not wished for'),
                     wants == newest.revision if press == 'reject' else seen.found is None, seen.found)
        person.close()

    answer('the older file, closed', 'close')
    answer('the older file, go back', 'reject')
    person.check('no answer is remembered yet', person.note('older-ask.json') is None, person.note('older-ask.json'))
    answer('the older file, continue', 'accept', tick=True)
    saved = person.note('older-ask.json') or {}
    person.check('the answer is remembered', saved.get('choice') == 'new' and saved.get('revision') == newest.revision, saved)
    person.click(file)
    person.runs('the older file once more, without a question', newest, coming.runs)
    person.close()


def main():
    if len(sys.argv) != 6 or sys.argv[1] not in ('key', 'own', 'asked') or sys.argv[2] not in ('en', 'zh'):
        raise SystemExit(__doc__)
    throwaway()
    case, language, work = sys.argv[1], sys.argv[2], new_folder(sys.argv[3])
    try:
        versions = [Version(Path(folder).resolve(), work) for folder in (sys.argv[5:] if case == 'own' else sys.argv[4:])]
    except CannotTell as error:
        print(error, '\nVERDICT: CANNOT TELL', flush=True)
        return 1
    print('%s, %s: %s' % (case, language, ' -> '.join('%s (%s)' % (version.name, version.sha) for version in versions)), flush=True)
    person = Person(work, language)
    return walk(person, versions, lambda: dict(key=key, own=own, asked=asked)[case](person, *versions))


if __name__ == '__main__':
    sys.exit(main())

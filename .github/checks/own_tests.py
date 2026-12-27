"""The source's own test files that only mean something on a real Windows, and are skipped everywhere else; and, where the source has
card_room.py, its test file, which is to hold on Windows too.

    python own_tests.py <source> <folder with the test files>

They are put beside the source as its folder `tests`, which is where they look for it. A test that is skipped here counts as not passed,
except for the reasons named below: those are about the computer or about a release that is not at hand, not about what is checked."""
from pathlib import Path
import shutil
import sys
import unittest

MAY_SKIP = ('The system accepts long paths, so the released importer works here.', 'Released source unavailable: ',
            'GetShortPathNameW ', 'FV parent has no distinct 8.3 spelling')


def main():
    source, files = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    tests = source / 'tests'
    tests.mkdir(exist_ok=True)
    for path in files.glob('*.py'):
        shutil.copyfile(path, tests / path.name)
    sys.path.insert(0, str(source))
    modules = sorted('tests.' + path.stem for path in files.glob('test_*_windows.py'))
    bad = []
    if len(modules) != 6:
        bad.append('6 test files were expected, here are %d' % len(modules))
    if (source / 'freevideo_engine/card_room.py').is_file():
        modules.append('tests.test_card_room')      # one that is not there cannot be loaded, which is red
    for name in modules:
        result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromName(name))
        ran = result.testsRun - len(result.skipped)
        wrong = [str(test) for test, _ in (*result.failures, *result.errors)] + [str(test) for test in result.unexpectedSuccesses]
        unread = ['%s: %s' % row for row in result.skipped if not str(row[1]).startswith(MAY_SKIP)]
        print('FILE %s ran %d, skipped %d, red %d' % (name, ran, len(result.skipped), len(wrong)), flush=True)
        bad += [name + ' red: ' + row for row in wrong] + [name + ' skipped: ' + row for row in unread]
        if ran <= 0:
            bad.append(name + ': nothing ran')
    for row in bad:
        print('BAD', row)
    print('VERDICT:', 'FAIL' if bad else 'PASS')
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())

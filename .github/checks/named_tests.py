"""Named tests of the source's own files, on the system they are for. One that is skipped, or not there, is not green.

    python named_tests.py <source> <folder with the test files> <module.Class.test> ..."""
import faulthandler
from pathlib import Path
import shutil
import sys
import unittest


def main():
    source, files, names = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3:]
    tests = source / 'tests'
    tests.mkdir(exist_ok=True)
    for path in files.glob('*.py'):
        shutil.copyfile(path, tests / path.name)
    sys.path.insert(0, str(source))
    faulthandler.dump_traceback_later(480, exit=True)       # one that waits for ever says where
    bad = [] if names else ['no test was named']
    for name in names:
        result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromName('tests.' + name))
        if not result.wasSuccessful():
            bad.append(name + ' is red')
        elif result.testsRun - len(result.skipped) < 1:
            bad.append(name + ' did not run')
    for row in bad:
        print('BAD', row)
    print('VERDICT:', 'FAIL' if bad else 'PASS')
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())

"""Single cases of the source's own tests that run on no other computer: each has to end with ok here.

    python run_cases.py <source> <list> [<folder with the test files>]

The test files of the folder are put beside the source as its folder `tests`, which is where they look for it. The list has one case a line, module.Class.test; what follows a | says what is missing on these computers, and such a case may be skipped, not fail.
Each test file runs in a process of its own, so that one that brings the process down costs only its own cases. A case that is skipped without
that, one that is not there and one that did not come to its end are red: nothing is left out without a word."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

SECONDS = 300


class Said(unittest.TextTestResult):
    def __init__(self, *args, **more):
        super().__init__(*args, **more)
        self.said = {}

    def keep(self, test, word, why=''):
        self.said[test.id()] = (word, str(why))
        Path(os.environ['CASES_SAID']).write_text(json.dumps(self.said), encoding='utf-8')     # as it goes: a process may end at once

    def addSuccess(self, test):
        super().addSuccess(test)
        self.keep(test, 'ok')

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.keep(test, 'skipped', reason)

    def addError(self, test, err):
        super().addError(test, err)
        self.keep(test, 'red', err[1])

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.keep(test, 'red', err[1])

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self.keep(test, 'red', err[1])


def inside(source, names):
    sys.path.insert(0, source)
    os.chdir(source)
    if sys.platform == 'darwin' and os.environ.get('FREEVIDEO_VDN_ROOT'):           # where the program itself puts its model code (macos_vdn.activate)
        from freevideo_engine.macos_vdn import prepare
        sys.path.insert(0, str(prepare(Path(os.environ['FREEVIDEO_VDN_ROOT']), Path(os.environ['CASES_SAID']).parent)))
    unittest.TextTestRunner(stream=sys.stdout, verbosity=2, resultclass=Said).run(unittest.defaultTestLoader.loadTestsFromNames(['tests.' + name for name in names]))


def main():
    source, rows = str(Path(sys.argv[1]).resolve()), {}
    for line in Path(sys.argv[2]).read_text(encoding='utf-8').splitlines():
        name, _, missing = (part.strip() for part in line.partition('|'))
        if name and not name.startswith('#'):
            rows[name] = missing
    for path in Path(sys.argv[3]).resolve().glob('*.py') if sys.argv[3:] else ():
        there = Path(source) / 'tests' / path.name
        there.parent.mkdir(exist_ok=True)
        if not there.is_file():
            shutil.copyfile(path, there)
        elif there.read_bytes() != path.read_bytes():
            raise SystemExit('the source has another %s' % path.name)
    files, bad, counts = {}, [], dict(ok=0, missing=0, red=0)
    for name in rows:
        files.setdefault(name.split('.')[0], []).append(name)
    with tempfile.TemporaryDirectory() as folder:
        for number, (file, names) in enumerate(files.items()):
            said, began = Path(folder) / str(number), time.monotonic()
            print('FILE', file, flush=True)
            try:
                code = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--inside', source, *names], env=dict(os.environ, CASES_SAID=str(said)), timeout=SECONDS).returncode
            except subprocess.TimeoutExpired:
                code = 'not ended after %d s' % SECONDS
            found = json.loads(said.read_text(encoding='utf-8')) if said.is_file() else {}
            for name in names:
                whole = 'setUpClass (tests.%s)' % name.rpartition('.')[0]           # said of all the cases of a class at once
                word, why = found.get('tests.' + name) or found.get(whole) or found.get('unittest.loader._FailedTest.' + file) or ('red', 'it did not come to its end: %s' % code)
                if word == 'ok':
                    counts['ok'] += 1
                    print('CASE ok', name)
                elif word == 'skipped' and rows[name]:
                    counts['missing'] += 1
                    print('CASE NOT TESTED %s: %s (%s)' % (name, rows[name], why))
                else:
                    counts['red'] += 1
                    bad.append(name)
                    print('CASE %s %s: %s' % (word.upper(), name, why.splitlines()[0][:300] if why else ''))
            print('took %.1f s' % (time.monotonic() - began), flush=True)
    print('of %d: %d ok, %d not tested, %d red' % (len(rows), counts['ok'], counts['missing'], counts['red']))
    print('VERDICT:', 'FAIL' if bad or not rows else 'PASS')
    return bool(bad or not rows)


if __name__ == '__main__':
    sys.exit(inside(sys.argv[2], sys.argv[3:]) if sys.argv[1] == '--inside' else main())

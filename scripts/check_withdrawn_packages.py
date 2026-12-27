"""Report every Python package version this source asks for that its publisher has withdrawn from PyPI.

    python scripts/check_withdrawn_packages.py [folder of the source]

PyPI keeps a withdrawn ("yanked") file for whoever names its exact version, so an installation still works and nothing
else says that the publisher advises against it. Read are the constraints files, pyproject.toml, the package lists in
distribution/ and the versions named in the installer's and the build's own code. Exit code 0: none is withdrawn, 1: at
least one is, 2: PyPI did not answer for some, so nothing can be said about those. Uses the standard library only.
"""
import concurrent.futures
import json
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
INDEX = 'https://pypi.org/pypi/%s/%s/json'
SOURCES = ('constraints/*.txt', 'pyproject.toml', 'freevideo_engine/environments.py', 'freevideo_engine/page_environment.py',
           'freevideo_engine/large_packages.json', 'freevideo_engine/windows_arm64.json', 'distribution/*.json',
           'distribution/*.yml', '.github/workflows/*.yml', 'scripts/*.py')
PIN = re.compile(r'(?<![\w./=<>!~-])([A-Za-z][A-Za-z0-9_.-]*)(?:\[[\w,]+\])?==([0-9][A-Za-z0-9.!+-]*)')
WHEEL = re.compile(r'([A-Za-z][A-Za-z0-9_.]*)-([0-9][A-Za-z0-9.!+]*)(?:-[0-9]\w*)?-(?:py|cp)[\w.]*-\w+-[\w.]+\.whl')


def pins(root):
    """{(package, version): {files that name it}}; a version with a local part (+cu130) is not one of PyPI's."""
    found = {}

    def add(name, version, path):
        if '+' not in version:
            found.setdefault((re.sub(r'[-_.]+', '-', name).lower(), version.rstrip('.')), set()).add(path)

    def rows(value, path):
        if isinstance(value, dict):
            name = value.get('package') or value.get('name')
            if isinstance(name, str) and isinstance(value.get('version'), str):
                add(name, value['version'], path)
            value = value.values()
        if not isinstance(value, str):
            for item in value if hasattr(value, '__iter__') else ():
                rows(item, path)
            return
        for name, version in WHEEL.findall(value.rsplit('/', 1)[-1]):
            add(name, version, path)
    for pattern in SOURCES:
        for path in sorted(Path(root).glob(pattern)):
            text, name = path.read_text(encoding='utf-8'), path.relative_to(root).as_posix()
            if path.suffix == '.json':
                rows(json.loads(text), name)
            else:
                for found_at in PIN.finditer(text):   # in code only a quoted one: `count==0` is a comparison
                    if path.suffix != '.py' or text[found_at.start() - 1] in '\'"':
                        add(*found_at.groups(), name)
    return found


def fetch(name, version):
    request = urllib.request.Request(INDEX % (name, version), headers={'User-Agent': 'package-version-check'})
    with urllib.request.urlopen(request, timeout=20) as reply:
        return json.load(reply)['info']


def look(name, version, fetch=fetch, wait=time.sleep):
    """('kept' | 'withdrawn' | 'absent' | 'unknown', the publisher's reason or the error)."""
    for pause in (2, 6, None):
        try:
            info = fetch(name, version)
            return ('withdrawn', info.get('yanked_reason') or 'no reason given') if info.get('yanked') else ('kept', '')
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return 'absent', ''   # a wheel of another place (GitHub, the Torch index), or a word that is no package
            problem = error
        except (OSError, ValueError, KeyError) as error:
            problem = error
        if pause is None:
            return 'unknown', str(problem)
        wait(pause)


def main(root=ROOT, look=look, out=print):
    found = pins(root)
    if not found:
        out('No package version was found below %s' % root)
        return 2
    rows = sorted(found)
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        answers = dict(zip(rows, pool.map(lambda row: look(*row), rows)))
    kinds = {kind: [row for row in rows if answers[row][0] == kind] for kind in ('kept', 'withdrawn', 'absent', 'unknown')}
    for row in kinds['withdrawn']:
        out('WITHDRAWN %s %s: %s (%s)' % (*row, answers[row][1], ', '.join(sorted(found[row]))))
    for row in kinds['unknown']:
        out('NOT CHECKED %s %s: %s' % (*row, answers[row][1]))
    if kinds['absent']:
        out('Not on PyPI: ' + ', '.join('%s %s' % row for row in kinds['absent']))
    out('%d versions on PyPI, %d withdrawn, %d not checked' % (
        len(kinds['kept']) + len(kinds['withdrawn']), len(kinds['withdrawn']), len(kinds['unknown'])))
    return 1 if kinds['withdrawn'] else 2 if kinds['unknown'] or not kinds['kept'] else 0


if __name__ == '__main__':
    sys.exit(main(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT))

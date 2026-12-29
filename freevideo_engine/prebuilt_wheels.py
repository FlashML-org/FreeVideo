"""Pinned packages that exist only as source, shipped already built so that setup never builds them: one that PyPI has only so,
and the patched Diffusers.

A build on the user's computer fails when another program holds a file of the build folder (Windows error 145 or 32),
also when it is run again in a new folder. Each record is a JSON file: launchers already released accept no .whl in an
update. scripts/build_prebuilt_wheel.py writes the record from the hash-checked source."""
import base64
import hashlib
import json
import os
from pathlib import Path
import time

from .long_paths import plain
from .runtime_libraries import reinstall_arguments

RECORDS = Path(__file__).resolve().parent / 'prebuilt_wheels.json'
# For every installation command: uv (and pip) stop instead of building a package that has no wheel. uv still builds FreeVideo's own
# package, an editable one: it names the folder the program is in, and its build puts up with a held folder (build_backend).
ONLY_WHEELS = ('--only-binary', ':all:')


def wheels():
    return json.loads(RECORDS.read_text(encoding='utf-8'))['wheels']


def content(row):
    data = base64.b64decode(row['data'], validate=True)
    if len(data) != row['bytes'] or hashlib.sha256(data).hexdigest() != row['sha256']:
        raise ValueError('Prebuilt package does not match its record: ' + row['filename'])
    return data


def offered(root, rows):
    """uv's arguments that offer the wheels of `rows`, written below the installation: uv takes a wheel before the source."""
    folder = Path(plain(root)) / 'downloads' / 'prebuilt-wheels'
    for row in rows:
        data, path = content(row), folder / row['filename']
        for wait in (.5, 1.5, None):    # another program may hold a file just written for a moment
            try:
                if not (path.is_file() and path.read_bytes() == data):
                    folder.mkdir(parents=True, exist_ok=True)
                    partial = path.with_name('.%s-%d.partial' % (path.name, os.getpid()))
                    partial.write_bytes(data)
                    os.replace(partial, path)
                break
            except OSError:
                if wait is None:
                    raise
                time.sleep(wait)
    # uv cuts a plain folder name at these two signs; in an address they are spelled out.
    return ['--find-links', folder.as_uri() if any(mark in str(folder) for mark in '#,') else str(folder)]


def arguments(root):
    """For the step that installs the packages of an index. An installed package of the right version is left alone."""
    return offered(root, [row for row in wheels() if row['name'] != 'diffusers'])


def diffusers(root, *, uv=True):
    """For the step that installs the patched Diffusers, from its wheel alone. It is always put in anew: its version stays the
    same when the patches change, and an earlier FreeVideo may have installed it as a link to a folder. A damaged file is replaced too."""
    row = next(row for row in wheels() if row['name'] == 'diffusers')
    return ['--no-deps', '--no-index', *ONLY_WHEELS, *offered(root, [row]),
            *(reinstall_arguments(['diffusers']) if uv else ('--force-reinstall',)), 'diffusers==' + row['version']]

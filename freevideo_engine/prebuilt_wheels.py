"""Pinned packages that PyPI has only as source, shipped already built so that setup never builds them.

A build on the user's computer fails when another program holds a file of the build folder (Windows error 145 or 32),
also when it is run again in a new folder. Each record is a JSON file: launchers already released accept no .whl in an
update. scripts/build_prebuilt_wheel.py writes the record from the hash-checked source package."""
import base64
import hashlib
import json
import logging
import os
from pathlib import Path

from .long_paths import plain

RECORDS = Path(__file__).resolve().parent / 'prebuilt_wheels.json'


def wheels():
    return json.loads(RECORDS.read_text(encoding='utf-8'))['wheels']


def content(row):
    data = base64.b64decode(row['data'], validate=True)
    if len(data) != row['bytes'] or hashlib.sha256(data).hexdigest() != row['sha256']:
        raise ValueError('Prebuilt package does not match its record: ' + row['filename'])
    return data


def arguments(root):
    """uv's arguments that offer the prebuilt wheels: uv takes a wheel before the source of the same version.

    An installed package of the right version is left alone. Without a usable folder setup builds as before."""
    folder = Path(plain(root)) / 'downloads' / 'prebuilt-wheels'
    if any(mark in str(folder) for mark in '#,'):  # uv 0.9 cuts a find-links folder at these two and stops
        return []
    try:
        for row in wheels():
            data, path = content(row), folder / row['filename']
            if path.is_file() and path.read_bytes() == data:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            partial = path.with_name('.%s-%d.partial' % (path.name, os.getpid()))
            partial.write_bytes(data)
            os.replace(partial, path)
    except (OSError, ValueError, KeyError) as error:
        logging.getLogger(__name__).warning('Prebuilt packages are not used: %s', error)
        return []
    return ['--find-links', str(folder)]

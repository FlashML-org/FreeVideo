"""Where a model file is downloaded from. The model lists name every file by one repository, revision and path, and that name
stays: folders, ledgers and files already on the disk are known by it (and by their SHA-256). A repository of another name
that holds the very same files is written in one place only, model_repos.json (a file of its own: dependencies.json also
identifies what was compiled and installed, which another address does not change):

    "<repository in the lists>": {"kind": "video" or "text",
        "before": [places asked first], "after": [places asked when the listed repository gives nothing]}

A place is {"repo", "revision", "of": the listed revision it equals, "files": {path in the lists: path there}, "modelscope":
{"repo", "revision"}}. Without "files" it holds the whole listed revision under the same paths; with it, only the files named.
"""
import json
import os
from pathlib import Path
import subprocess
import threading
import time

PROBE_SECONDS = 5
# How long a repository that did not answer is left alone; one that answered is not asked again.
SILENT_SECONDS = 60
_answers, _lock = {}, threading.Lock()


def table():
    from .long_paths import io_path
    return json.loads(io_path(Path(__file__).with_name('model_repos.json')).read_text(encoding='utf-8'))


def is_video(row):
    """Whether the file is the video model's; the prompt model's has a folder of its own. Prepared weights are, from whichever
    repository they come: those of beside_models.json are not in the table. Any other repository the table does not have (a
    list written before it) goes by its owner's name, as it did."""
    if row.get('prepared'):
        return True
    kind = (table().get(row['repo']) or {}).get('kind')
    return kind == 'video' if kind else row['repo'].startswith('OpenVDN/')


def places(row, when):
    """The same file in the other repositories, as rows: `repo`, `revision`, and `remote_file` where its path differs."""
    found = []
    for place in (table().get(row.get('repo')) or {}).get(when) or ():
        remote = place['files'].get(row['file']) if 'files' in place else row['file']
        if place['of'] != row.get('revision') or not remote or row.get('official_only'):
            continue
        value = {key: item for key, item in row.items() if key != 'modelscope'}
        value.update(repo=place['repo'], revision=place['revision'],
                     listed={key: row[key] for key in ('repo', 'revision', 'modelscope') if key in row})
        if remote != row['file']:
            value['remote_file'] = remote
        if place.get('modelscope'):
            value['modelscope'] = dict(place['modelscope'], file=remote)
        found.append(value)
    return found


def current(networking, row, env=None, *, spec=None):
    """The row to download by: a repository asked first when it answers, else the listed one. Nothing is asked when the
    table has none, nor for a row already placed."""
    if row.get('listed'):
        return row
    return next((place for place in places(row, 'before') if answers(networking, place, env, spec=spec)), row)


def after(networking, row):
    """The rows to go on with when `row` gave nothing: the listed repository for one asked first, then those that answer."""
    own = row.get('listed')
    if own:
        row = dict({key: item for key, item in row.items() if key not in ('modelscope', 'remote_file')}, **own)
        yield row
    for place in places(row, 'after'):
        if answers(networking, place):
            yield place


def answers(networking, row, env=None, *, spec=None):
    """Whether one of the row's sources has the file, by asking for its first bytes. Remembered by repository, so a setup
    of forty files asks once: a yes for this process, a no for SILENT_SECONDS (the connection may come back)."""
    key = row['repo'], row['revision']
    with _lock:
        known, at = _answers.get(key, (False, None))
        if not known and (at is None or time.monotonic() - at > SILENT_SECONDS):
            known = _ask(networking, row, os.environ if env is None else env, spec)
            _answers[key] = known, time.monotonic()
        return known


def forget():
    with _lock:
        _answers.clear()


def _ask(networking, row, env, spec):
    from . import network
    family = network.model_family(row, spec)
    for source, url in network.model_urls(networking, row, env, spec=spec):
        route = network.route_order(networking, family, source, env)[0]
        try:
            network.sample(url, PROBE_SECONDS, 16, env=network.route_environment(networking, family, source, env, route))
            return True
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            continue
    return False

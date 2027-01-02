"""Where each file of this installation came from and how fast: a short list for the diagnostic report.

One line per try of a source, in `downloads.jsonl` beside the other settings of the installation. No address, no folder and no
proxy is written. `collect` is what a report gets: a file is named there only when FreeVideo itself names it in one of its
lists, so what a person added stays without a name.
"""
import functools
import json
import os
import re
import threading
import time
from pathlib import Path

from . import diagnostic_resources as diagnostic
from .long_paths import io_path

FILE = 'downloads.jsonl'
MOST_BYTES, KEPT_LINES = 256 * 1024, 200       # over so many bytes, the last so many lines stay
SMALL = 2**20               # a smaller file says nothing about a speed: noted only when a source did not give it
REPORTED = 40
NUMBERS = ('speed_limit',)  # MB a second of all downloads together, where a person had set one: then the speed says nothing about the source
FACTS = ('one_connection', 'no_effect')     # the source did not take several; the numbers a person had set and this try did not follow
ENDS = ('whole', 'left', 'stopped')
CATALOGUES = ('beside_models', 'prepared_models', 'model_files', 'dependencies', 'image_gen/image_models', 'fast_pack', 'video_parts/magi-2', 'subtitle_pack',
              'frame_upscale_model', 'depth_reference_model', 'rife_interp_model', 'torch_downloads', 'large_packages', 'uv_downloads',
              'prebuilt_wheels', 'bootstrap_versions', 'gcc_linux', 'git_linux', 'git_macos', 'curl_windows', 'model_code',
              'dubbing/cosyvoice3_pack', 'prompt_vlm/model')
# A text of a list, and the file name it ends with. Two plain steps: one pattern for both took 3 s over the lists' 6 MB.
TEXT, NAMED = re.compile(r'"([^"\\]*)"'), re.compile(r'[^/\s]+\.[A-Za-z0-9]{2,12}')
_open, _mutex = {}, threading.Lock()


class watching:
    """Around the download of one file: what was still open when it ends, for whatever reason, is written down too."""
    def __init__(self, network, path):
        settings = (network or {}).get('download_settings_path')
        self.key = (str(settings), Path(path).name) if settings else None
        self.partial = str(path) + '.partial'

    def __enter__(self):
        if self.key:
            with _mutex:
                if self.key in _open:
                    self.key = None         # the download around this one ends it
                else:
                    _open[self.key] = dict(partial=self.partial, tried=None)

    def __exit__(self, *_):
        if self.key:
            with _mutex:
                mine = _open.pop(self.key, None)
            if mine and mine['tried']:
                _close(self.key, mine, 'stopped')


def heard(network, row):
    """One event of a download (network.event). Whatever goes wrong here, the download goes on."""
    try:
        if row.get('source') == 'mirror':
            from . import download_mirror
            download_mirror.heard(network, row)
        key = (str(network.get('download_settings_path')), row.get('file'))
        with _mutex:
            mine = _open.get(key)
        if mine is None:
            return
        action = row.get('action')
        if action == 'attempt':
            if mine['tried']:
                _close(key, mine, 'left', held=row.get('resume_bytes'))
            mine['tried'] = dict(row, began=time.monotonic(), ended=None)
        elif mine['tried'] and action == 'parts-ended' and row.get('connections') == 1:
            mine['tried']['one_connection'] = True              # it went on over one, at least for some parts
        elif mine['tried'] and action == 'limits-without-effect':
            mine['tried']['no_effect'] = sorted({*mine['tried'].get('no_effect', ()), *row['values']})
        elif mine['tried'] and action == 'limits-changed':
            _close(key, mine, 'left', action, row.get('resume_bytes'))
        elif mine['tried'] and row.get('reason') and 'wait_seconds' in row or mine['tried'] and action == 'route-retry':
            _close(key, mine, 'left', row.get('reason'), row.get('resume_bytes'))
        elif mine['tried'] and action == 'verifying':
            mine['tried']['ended'] = time.monotonic()           # its check is not part of the transfer
        elif mine['tried'] and action == 'verified':
            _close(key, mine, 'whole', held=row.get('bytes'))
        elif mine['tried'] and action in ('fallback', 'paused'):
            _close(key, mine, 'left' if action == 'fallback' else 'stopped', row.get('reason'), row.get('retained_bytes'))
    except Exception:
        pass


def _close(key, mine, end, reason=None, held=None):
    tried, mine['tried'] = mine['tried'], None
    seconds = (tried['ended'] or time.monotonic()) - tried['began']
    if held is None:
        try:
            held = io_path(mine['partial']).stat().st_size
        except OSError:
            pass                # several connections write elsewhere: how much came is not said then
    came = None if held is None else max(0, held - (tried.get('resume_bytes') or 0))
    if end == 'whole' and came < SMALL:
        return
    _write(Path(key[0]).parent / FILE, dict(at=round(time.time()), file=key[1], end=end, seconds=round(seconds, 1),
           **({} if came is None else {'bytes': came}), **{name: tried[name] for name in ('category', 'source', 'route', 'method', *NUMBERS, *FACTS) if tried.get(name)}, **({'reason': reason} if reason else {})))


def _write(path, row):
    try:
        path = io_path(path)
        with _mutex:
            with path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(row) + '\n')
                big = stream.tell() > MOST_BYTES
            if big:
                from .monitoring import replace_bytes
                replace_bytes(path, b''.join(line + b'\n' for line in path.read_bytes().splitlines()[-KEPT_LINES:]),
                              temporary=path.with_name(path.name + '.new'))
    except (OSError, ValueError):
        pass


@functools.cache
def _named():
    """The names of the files FreeVideo's own lists hold."""
    from urllib.parse import unquote
    found = set()
    for name in CATALOGUES:
        try:
            text = (Path(__file__).parent / (name + '.json')).read_text(encoding='utf-8')
        except OSError:
            continue
        ends = (one.rsplit('/', 1)[-1] for one in TEXT.findall(text))
        found.update(unquote(one) for one in ends if NAMED.fullmatch(one))
    return frozenset(found)


def collect(root, *, since=None):
    """The last downloads of this installation for a report, the oldest first."""
    try:
        path = io_path(Path(root) / FILE)
        with path.open('rb') as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - MOST_BYTES))
            lines = stream.read(MOST_BYTES).splitlines()
    except OSError:
        return []
    rows, named = [], None
    for line in lines:
        try:
            row = diagnostic.mapping(json.loads(line))
        except ValueError:
            continue
        if row.get('end') not in ENDS or since is not None and not (isinstance(row.get('at'), (int, float)) and row['at'] >= since):
            continue
        clean = dict(diagnostic.numbers(row, ('at', 'bytes', 'seconds', *NUMBERS)), end=row['end'])
        for key in ('category', 'source', 'route', 'method', 'reason'):
            value = diagnostic.name(row.get(key))
            if value:
                clean[key] = value
        if row.get('one_connection') is True:
            clean['one_connection'] = True
        if unfollowed := [name for name in ('speed_limit', 'connections') if name in diagnostic.sequence(row.get('no_effect'))]:
            clean['no_effect'] = unfollowed
        if clean.get('bytes') and clean.get('seconds'):
            clean['bytes_per_second'] = round(clean['bytes'] / clean['seconds'])
        rows.append((clean, row.get('file')))
    result = []
    for clean, file in rows[-REPORTED:]:
        named = _named() if named is None else named
        result.append(dict(clean, file=file if isinstance(file, str) and file in named else 'other'))
    return result

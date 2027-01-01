"""What the technical records of a finished video take: about a fifth of a megabyte instead of more than one.

While a video is made its parts are written down several times over: by the encoder, the engine, the request, and all of
them once more in the diagnostic report. Once the next video is made, nothing reads the separate ones again. The report is
then kept compressed, the card's readings too (the Generation speed page draws them), and the request's summary, which the
library, the time estimate and "upscale" read, without what only the report needs. Only the reports and the card's readings
of the KEPT newest videos stay at all: an older video has no curve on that page, and its report is made from its summary
when somebody asks for it.

The film, its picture, its request, what the person wrote and anything not named here are never touched, nor are the records
of a request that failed. Every name begins with "video.": each earlier version knows such files as its own, and deletes
them with the work.
"""
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path
import time

from . import shared_file
from .long_paths import io_path

REPORT, PACKED = 'video.debug.json', 'video.report.json.gz'
MONITOR, MONITOR_PACKED = 'video.engine.gpu.csv', 'video.engine.gpu.csv.gz'
# In the report already, or read only right after the video was made.
COPIES = ('video.encoding.json', 'video.engine.json', 'video.engine.gpu.json', 'video.engine.memory.json',
          'video.sampling-memory.json', 'video.engine.log', 'video.encoding.log', 'video.lora.log', 'generate.log',
          'video.live.debug.json', 'video.prewarm.json', 'video.prewarm.log', 'video.prewarm-request.json')
# Of an attempt: the report has the rest. How many there were, how each ended and how long it took is read from the summary.
ATTEMPT = ('id', 'state', 'outcome', 'phase', 'seconds')
KEPT = 200
REST_SECONDS = 600              # written less than this ago: something may still read it
MOST = 64 * 2**20


def _regular(path):
    info = os.lstat(path)
    import stat
    return stat.S_ISREG(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400


def _put(path, data, times=None):
    """`data` at `path`, on the disk and not only in memory, and read back before it counts."""
    temporary = path.with_name('video.%s.partial' % os.urandom(8).hex())
    try:
        with open(temporary, 'xb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if temporary.read_bytes() != data:
            raise OSError('what was written differs')
        if times is not None:
            os.utime(temporary, ns=times)
        shared_file.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _settled(folder):
    """The names in `folder` are on the disk too; Windows writes them with the rename."""
    if os.name == 'nt':
        return
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _line(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()


def report(folder):
    """The bytes of the report kept compressed in this run folder, or None."""
    path = io_path(folder) / PACKED
    try:
        if not _regular(path):
            return None
        with gzip.open(path) as stream:
            data = stream.read(MOST + 1)
        return data if len(data) <= MOST else None
    except (OSError, EOFError):
        return None


def packed_away(folder):
    """Whether this finished video's report is no longer kept as its own file: one made on request is not left there either."""
    try:
        value = json.loads((io_path(folder) / 'video.request.json').read_bytes())
    except (OSError, ValueError):
        return False
    return was(value) is not None


def monitor(path):
    """The card's readings as text, from the file itself or the compressed one beside it; OSError without either."""
    path = Path(path)
    packed = path.with_name(path.name + '.gz')
    if os.path.lexists(path) or not os.path.lexists(packed):
        return path.open(newline='', encoding='utf-8', errors='replace')
    if not _regular(packed):
        raise OSError('not a file of ours')
    return gzip.open(packed, 'rt', newline='', encoding='utf-8', errors='replace')


def summary(value):
    """The request's summary without what only the report needs."""
    value = {key: part for key, part in value.items() if key != 'history_placement'}
    encoding = value.get('encoding')
    if isinstance(encoding, dict):
        value['encoding'] = {key: part for key, part in encoding.items() if key not in ('cache_source_metrics', 'load_stages')}
        source = encoding.get('cache_source_metrics')
        if isinstance(source, dict) and source.get('checkpoint'):       # which text encoder file it was
            value['encoding']['cache_source_metrics'] = dict(checkpoint=source['checkpoint'])
    if isinstance(value.get('resource_attempts'), list):
        rows = [row for row in value['resource_attempts'] if isinstance(row, dict)]
        value['resource_attempts'] = [{key: row[key] for key in ATTEMPT if key in row} for row in rows]
        if len(rows) > 1:       # monitoring.worker_gpu: the card's work of a request is that of all its attempts
            for small, row in zip(value['resource_attempts'], rows):
                if isinstance(row.get('resources'), dict) and row['resources'].get('gpu'):
                    small['resources'] = dict(gpu=row['resources']['gpu'])
    return value


def _seal(value):
    return hashlib.sha256(_line({key: part for key, part in value.items() if key != 'packed'})).hexdigest()


def was(value):
    """{suffix: {bytes, sha256}} of the request's summary and the engine's record before they were made small, from the small
    summary; None for any other, or one changed since. The saved results' index names a finished video by them."""
    packed = value.get('packed') if isinstance(value, dict) else None
    return packed.get('files') if isinstance(packed, dict) and packed.get('sum') == _seal(value) else None


def pack(folder):
    """Bytes freed in the run folder of a finished video. All that is small is written first and is on the disk before the first
    of the large ones goes: a stop or a power loss at any moment leaves the one or the other."""
    folder = io_path(folder)
    before = after = 0
    request = folder / 'video.request.json'
    report_file, monitor_file = folder / REPORT, folder / MONITOR
    if not _regular(report_file) or not _regular(request) or max(report_file.stat().st_size, request.stat().st_size) > MOST:
        return 0
    value, kept = json.loads(report_file.read_bytes()), json.loads(request.read_bytes())
    if not isinstance(value, dict) or not isinstance(kept, dict) or kept.get('success') is not True:
        return 0
    data = gzip.compress(_line(value), 6, mtime=0)
    _put(folder / PACKED, data)
    after += len(data)
    info = request.stat()
    if 'packed' not in kept:
        files = {suffix: dict(bytes=len(each), sha256=hashlib.sha256(each).hexdigest()) for suffix, each in (
            (suffix, (folder / ('video' + suffix)).read_bytes()) for suffix in ('.request.json', '.engine.json')
            if os.path.lexists(folder / ('video' + suffix)))}
        small = summary(kept)
        small['packed'] = dict(files=files, sum=_seal(small))
        small = _line(small) + b'\n'
        _put(request, small, (info.st_atime_ns, info.st_mtime_ns))       # a work's place in time is its record's
        before, after = before + info.st_size, after + len(small)
    if os.path.lexists(monitor_file) and _regular(monitor_file) and monitor_file.stat().st_size <= MOST:
        data = gzip.compress(monitor_file.read_bytes(), 6, mtime=0)
        _put(folder / MONITOR_PACKED, data)
        after += len(data)
    _settled(folder)
    # The report last: as long as it is there, a folder left half way is gone through again.
    for name in (*((MONITOR,) if os.path.lexists(folder / MONITOR_PACKED) else ()), *COPIES, REPORT):
        path = folder / name
        try:
            if _regular(path):
                size = path.stat().st_size
                path.unlink()
                before += size
        except FileNotFoundError:
            continue
        except OSError:         # Windows, somebody reads it: the next time
            break
    return before - after


def tidy(output_directory, now=None, busy=lambda: False, most=None, pause=0, wait=time.sleep):
    """Go through the library: all finished videos but the newest are kept small, and the reports of the KEPT newest only.
    Stops while a video is made (`busy`) or after `most` of them: the next time goes on. `pause`: seconds after each folder it
    changed. Compressing and deleting in hundreds of folders without a stop looks like a program that takes a person's files."""
    from .comfy_library import _ID, _plain, _RELEASING, _report
    from .runtime_alias import AliasUnavailable, checked_real_path
    freed, now = 0, time.time() if now is None else now
    try:
        root = Path(checked_real_path(output_directory)).resolve() / 'FreeVideo'
    except AliasUnavailable:
        return 0
    works = []
    for name in (REPORT, PACKED):
        for path in root.glob('*/*/' + name):
            folder = path.parent
            try:
                if _ID.fullmatch(folder.relative_to(root).as_posix()) and _plain(folder.parent) and _plain(folder):
                    works.append(((folder / 'video.request.json').stat().st_mtime, folder.as_posix(), name))
            except OSError:
                continue
    works.sort(reverse=True)
    order, packed = {}, 0
    for written, folder, name in works:
        order.setdefault(folder, len(order))
        if busy() or most is not None and packed >= most:
            break
        folder, changed = Path(folder), False
        try:
            with _RELEASING:
                state = json.loads((folder / 'comfy-request.json').read_text(encoding='utf-8'))
                if state.get('status') != 'complete':
                    continue
                if name == PACKED and order[folder.as_posix()] >= KEPT:
                    for each in (PACKED, MONITOR_PACKED):
                        if os.path.lexists(folder / each) and _regular(folder / each):
                            size, changed = (folder / each).stat().st_size, True
                            (folder / each).unlink()
                            freed += size
                elif name == REPORT and order[folder.as_posix()] and now - written > REST_SECONDS:
                    _report(folder / 'video.mp4')
                    packed, changed = packed + 1, True
                    freed += pack(folder)
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        if pause and changed:
            wait(pause)
    return freed


def tidy_quietly(output_directory, **more):
    try:
        from .report_later import write_missing
        write_missing(output_directory)
    except Exception:
        logging.warning('FreeVideo could not write the missing reports of finished videos.', exc_info=True)
    try:
        tidy(output_directory, **more)
    except Exception:
        logging.warning('FreeVideo could not make the records of finished videos small.', exc_info=True)

"""Durable transfers around the pinned providers' metadata and range clients."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import threading
import time

from . import download_hash, network
from .download_cache import discard_read_cache
from .download_limits import MOST_CONNECTIONS
from .download_parts import LET_GO_SECONDS
from .file_ops import in_use, publish

BLOCK = 4 * 2**20
KEEP_ATTEMPTS = 8       # about three seconds in all


class ResumeUnavailable(RuntimeError):
    pass


def keep_beginning(stage, row):
    """What Hugging Face's own client (Xet) had written when it was interrupted becomes the beginning of the file that every
    source can go on from (`<file>.partial`). Call it only after that client's process has ended. Returns the bytes kept, 0
    where there is nothing of that kind or the system does not let the file be renamed: then it stays where it was, whole.

    hf-xet writes one file in order, so those bytes are the file's first ones: compared byte by byte with the finished file
    for 1.6.1a0 (constraints/engine.txt), broken off at two places. Compare again when that version changes. The digest of the
    whole file is checked at the end in any case, so a beginning that is not one costs a download, never a wrong model.
    """
    stage = Path(stage)
    written = stage / 'model.xet.incomplete'
    target = stage / (row.get('remote_file') or row['file'])
    partial = target.with_suffix(target.suffix + '.partial')
    for attempt in range(KEEP_ATTEMPTS):
        try:
            size = written.stat().st_size if written.is_file() and not written.is_symlink() else 0
            if not 0 < size < row['bytes']:      # nothing, or a whole one: that one is checked where it lies
                return 0
            if partial.is_file() and partial.stat().st_size >= size:
                written.unlink()
                return partial.stat().st_size
            partial.parent.mkdir(parents=True, exist_ok=True)
            written.replace(partial)             # over a shorter one in one step: refused, both are still there
            return size
        except OSError as error:
            # A virus scanner or an indexer can have the file open for a moment after its writer ended.
            if not in_use(error) or attempt + 1 == KEEP_ATTEMPTS:
                return 0
            time.sleep(.1 * (attempt + 1))
    return 0


def ms_completed(target, total, part_size):
    target = Path(target)
    if target.is_file():
        return min(total, target.stat().st_size)
    merged = target.with_suffix(target.suffix+'.parallel_tmp')
    prefix = merged.stat().st_size if merged.is_file() else 0
    done = min(total, prefix)
    for start in range(0, total, part_size):
        end = min(total, start+part_size)
        part = target.with_name('%s_%d_%d' % (target.name, start, end-1))
        try:
            done += max(0, min(end, start+part.stat().st_size)-max(start, prefix))
        except FileNotFoundError:
            pass
    return min(total, done)


ASKED_AGAIN = 3         # a source that turned several away, when it turns the one away too


class TurnedAway(BaseException):
    """A source gave no part while several were asked of it. Not an Exception: the SDK would ask again at once, with as many."""


class Connections:
    """How many parts of one file are fetched at once: as many as the SDK does, or as the person asks for, also when that changes on
    the way. A source that turns several away is asked for one at a time from then on."""
    def __init__(self, usual, chosen, turned_away=lambda status: None):
        self.usual, self.chosen, self.turned_away = usual, chosen, turned_away
        self.running, self.alone, self.status, self.again, self.changed = 0, False, None, 0, threading.Condition()

    def number(self):
        return 1 if self.alone else min(self.chosen() or self.usual, MOST_CONNECTIONS)

    def look(self, status):
        """For each answer of the source."""
        if status not in (403, 416, 429, 503):
            self.again = 0
        elif self.chosen() and self.running > 1 or self.alone and self.again < ASKED_AGAIN:
            self.again += self.running == 1
            self.status = status
            raise TurnedAway()

    def run(self, act, tasks):
        waiting, failures = deque(tasks), []

        def work(task):
            while True:
                try:
                    act(task)
                except TurnedAway:
                    with self.changed:
                        waiting.appendleft(task)        # what came of it stays
                        first, self.alone = not self.alone, True
                        wait = first or self.running == 1
                    if first:
                        self.turned_away(self.status)
                    if wait:
                        time.sleep(LET_GO_SECONDS)      # the site may count those just ended for a moment yet
                except BaseException as error:
                    with self.changed:
                        failures.append(error)
                with self.changed:
                    if failures or not waiting or self.running > self.number():
                        self.running -= 1
                        self.changed.notify_all()
                        return
                    task = waiting.popleft()
        with self.changed:
            while self.running or waiting and not failures:
                while not failures and waiting and self.running < self.number():
                    self.running += 1           # each begins with a part of its own: never more of them than parts
                    threading.Thread(target=work, args=(waiting.popleft(),), daemon=True).start()
                self.changed.wait(.5)
        if failures:
            raise failures[0]


def ms_parallel(module, url, target, file_size, headers, cookies, progress_callbacks=None, *, connections=None):
    """Resume both range parts and a merge interrupted after parts were removed.

    The SDK normally opens its merge file with 'wb'. Keep its concurrent Range
    client, but append to our retained prefix and flush before deleting a part.
    Final pinned content verification is still required by the caller.
    """
    callbacks = progress_callbacks or []
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    merged = target.with_suffix(target.suffix + '.parallel_tmp')
    offset = merged.stat().st_size if merged.exists() else 0
    if offset > file_size:
        raise ValueError('Retained merge exceeds the pinned model size')
    def verifying(done, total):
        for callback in callbacks:
            report = getattr(callback, 'verify_progress', None)
            if report:
                report(done, total)
    if offset % module.DOWNLOAD_PART_SIZE:
        # A switched HTTP download may end in the middle of an SDK part.
        # Seed that part so its first Range starts after the retained prefix.
        # Only the one intersecting part is copied, using bounded buffers.
        start=offset-offset%module.DOWNLOAD_PART_SIZE
        end=min(file_size,start+module.DOWNLOAD_PART_SIZE)
        part=target.with_name('%s_%d_%d' % (target.name,start,end-1))
        existing=part.stat().st_size if part.exists() else 0
        if existing > end-start:
            raise ValueError('Retained part exceeds its range')
        with merged.open('rb') as prefix, part.open('a+b') as output:
            prefix.seek(start); output.seek(0)
            remaining=min(existing,offset-start)
            total = remaining
            verifying(0, total)
            while remaining:
                count=min(BLOCK,remaining)
                if prefix.read(count)!=output.read(count):
                    raise ValueError('Retained part differs from switched prefix')
                remaining-=count
                verifying(total-remaining, total)
            if existing<offset-start:
                prefix.seek(start+existing); output.seek(0,2)
                remaining=offset-start-existing
                while remaining:
                    block=prefix.read(min(BLOCK,remaining))
                    if not block:raise ValueError('Retained prefix changed while resuming')
                    output.write(block); remaining-=len(block)
                    discard_read_cache(prefix.fileno(),prefix.tell()-len(block),len(block))
                output.flush(); os.fsync(output.fileno())
    # A crash after fsync but before unlink can leave a duplicate complete
    # part. Compare it with the merged prefix before releasing the duplicate.
    for start in range(0, offset, module.DOWNLOAD_PART_SIZE):
        end = min(file_size, start+module.DOWNLOAD_PART_SIZE)
        part = target.with_name('%s_%d_%d' % (target.name, start, end-1))
        if end <= offset and part.is_file():
            if part.stat().st_size != end-start:
                raise ValueError('Unexpected size of a retained merged part')
            with merged.open('rb') as prefix, part.open('rb') as stream:
                prefix.seek(start)
                verifying(0, end-start)
                for block in iter(lambda: stream.read(BLOCK), b''):
                    if block != prefix.read(len(block)):
                        raise ValueError('Retained part differs from merged prefix')
                    discard_read_cache(prefix.fileno(), prefix.tell()-len(block), len(block))
                    discard_read_cache(stream.fileno(), stream.tell()-len(block), len(block))
                    verifying(stream.tell(), end-start)
            part.unlink()
    tasks = [(str(target), callbacks, start, min(file_size, start+module.DOWNLOAD_PART_SIZE)-1,
              url, target.name, headers, cookies)
             for start in range(0, file_size, module.DOWNLOAD_PART_SIZE)
             if min(file_size, start+module.DOWNLOAD_PART_SIZE) > offset]
    if connections is not None:
        connections.run(module._download_part_with_retry, tasks)
    else:
        with ThreadPoolExecutor(max_workers=min(module.DOWNLOAD_PARALLELS, 16)) as pool:
            list(pool.map(module._download_part_with_retry, tasks))
    for callback in callbacks:
        callback.end()
    def merging(done):
        for callback in callbacks:
            report = getattr(callback, 'merge_progress', None)
            if report:
                report(done, file_size)
    merging(0)
    digest = hashlib.sha256()
    if offset:
        read = 0
        with merged.open('rb') as prefix:
            for block in iter(lambda: prefix.read(BLOCK), b''):
                digest.update(block)
                discard_read_cache(prefix.fileno(), prefix.tell()-len(block), len(block))
                read += len(block)
                merging(read)
    with merged.open('ab') as output:
        for task in tasks:
            start, end = task[2:4]
            part = Path('%s_%d_%d' % (target, start, end))
            if part.stat().st_size != end-start+1:
                raise ValueError('Incomplete retained model range')
            with part.open('rb') as stream:
                stream.seek(max(0, offset-start))
                for block in iter(lambda: stream.read(BLOCK), b''):
                    output.write(block)
                    discard_read_cache(stream.fileno(), stream.tell()-len(block), len(block))
                    merging(output.tell())
            output.flush()
            os.fsync(output.fileno())
            with merged.open('rb') as written:      # the fingerprint is that of the file on the disk, not of what it was made from
                written.seek(offset)
                discard_read_cache(written.fileno(), offset, end+1-offset)
                for block in iter(lambda: written.read(BLOCK), b''):
                    digest.update(block)
                    discard_read_cache(written.fileno(), written.tell()-len(block), len(block))
            offset = end+1
            # The durable merged prefix owns these bytes now. A crash before
            # unlink leaves overlap, which the next merge skips without replay.
            part.unlink()
    if merged.stat().st_size != file_size:
        raise ValueError('Merged model has an unexpected size')
    publish(merged, target)
    download_hash.remember(target, digest.hexdigest())
    merging(file_size)
    return digest.hexdigest()


def hf_download(request, module, progress, *, incomplete_path, destination_path, url_to_download,
                headers, expected_size, filename, force_download, etag, xet_file_data, tqdm_class=None,
                backend_callback=None):
    """Keep what is there: an HTTP prefix, and what an interrupted Xet transfer wrote (keep_beginning), which HTTP goes on from.

    Hub 1.30 creates a fresh UUID temporary file and unlinks it on exceptions.
    FreeVideo owns the installation lease, so it can retain a stable file here.
    Metadata/authentication and the actual Xet engine remain provider-owned.
    """
    row, stage = request['row'], Path(request['stage'])
    destination = Path(destination_path)
    if destination.is_file() and not force_download:
        return
    if expected_size is not None and expected_size != row['bytes']:
        raise ValueError('Hub metadata size differs from the pinned model')
    for old in stage.rglob('*.incomplete'):
        if old.name != 'model.xet.incomplete' and old.is_file() and old.stat().st_size:
            if not request.get('allow_model_restart'):
                raise ResumeUnavailable('Older SDK partial has no reliable resume metadata; explicit restart required')
            network.retain_partial(old, 'restart-approved')
    if not request.get('require_xet'):
        keep_beginning(stage, row)
    http_partial = destination.with_suffix(destination.suffix + '.partial')
    continuing_http = http_partial.is_file() and http_partial.stat().st_size > 0
    temporary = stage / 'model.xet.incomplete'
    # Xet follows neither number of the person, and what it has begun only it can finish: a file begun while one is set comes in parts.
    in_parts = bool(request.get('follow_limits')) and not (temporary.exists() and temporary.stat().st_size)
    if xet_file_data is not None and module.is_xet_available() and not continuing_http and not in_parts:
        if temporary.exists() and temporary.stat().st_size:
            complete = temporary.stat().st_size == row['bytes'] and network.hash_file(temporary,
                'sha256' if row.get('sha256') else 'sha1', not row.get('sha256'), discard_cache=True) == (row.get('sha256') or row['git_blob'])
            if complete:
                publish(temporary, destination)
                return
            if not request.get('allow_model_restart'):
                raise ResumeUnavailable('Xet cannot resume this retained output; an explicit restart is required')
            network.retain_partial(temporary, 'restart-approved')
        module.xet_get(incomplete_path=temporary, xet_file_data=xet_file_data, headers=headers,
                       expected_size=row['bytes'], displayed_filename=filename, tqdm_class=tqdm_class)
        publish(temporary, destination)
    else:
        if request.get('require_xet'):
            raise ResumeUnavailable('HF selected HTTP but --model-downloader xet requires Xet; no fallback performed')
        if backend_callback:
            backend_callback('hf-http')
        # Let curl resume only a real contiguous HTTP prefix. It validates the
        # pinned digest and never appends an ignored Range response.
        network.download([(request['source'], url_to_download)], destination, row.get('sha256') or row['git_blob'],
            lambda done, total, rate: progress(done, total, rate), size=row['bytes'],
            network={'allow_model_restart': request.get('allow_model_restart', False), **({'limits_path': request['limits_path']} if request.get('limits_path') else {})},
            headers_for=lambda _: [key + ': ' + value for key, value in headers.items()],
            algorithm='sha256' if row.get('sha256') else 'sha1', git_blob=not row.get('sha256'),
            category=network.model_family(row))

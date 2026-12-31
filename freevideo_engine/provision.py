"""Pinned model download and bounded cache preparation inside the new environment."""
import argparse
import json
import os
from pathlib import Path
import time
import threading
from concurrent.futures import ThreadPoolExecutor, CancelledError

from .base_model import own_record
from .bootstrap import PACKAGE, model_target, installation_model_files
from .locking import runtime_lock
from . import kept_records
from .long_paths import plain
from .monitoring import save, load_ledger
from .install_tuning import hf_receipt, unchanged_before
from . import network
from .storage import record_download, compact_sources, fingerprint
from . import model_places, model_transfer
from . import model_repair
from . import disk_space
from .install_activity import byte_progress, step


def model_headers(source):
    """Automatic public mirrors never receive the user's Hub token."""
    from huggingface_hub import get_token
    token = get_token() if source in ('official', 'user') else None
    return ['Authorization: Bearer ' + token] if token else []


def file_identity(path, row):
    return dict(fingerprint(path), sha256=row.get('sha256'), git_blob=row.get('git_blob'))


def verified(path, row, stamps, *, mode='auto', hf_directory=None, producer_receipt=None, progress=None):
    if not path.is_file() or path.stat().st_size != row['bytes']:
        return False
    identity = file_identity(path, row)
    key = plain(str(path))      # as it is saved
    prior = stamps.get(key, {})
    reliable = 'change_time_ns' not in identity or identity['change_time_ns'] is not None
    if mode == 'auto' and reliable:
        # Recently closed Windows files can share a filesystem clock tick.
        # Hash those again instead of trusting a same-tick identity collision.
        settled = ('change_time_ns' not in identity or
                   max(identity['mtime_ns'], identity['change_time_ns']) < time.time_ns() - 10**9)
        if settled and isinstance(prior, dict) and all(prior.get(k) == v for k, v in identity.items()):
            return True
        method = None
        if not prior and hf_directory and hf_receipt(path, row, hf_directory):
            method = 'pinned_huggingface_download_receipt_unchanged_file'
        if not prior and producer_receipt and unchanged_before(path, producer_receipt):
            method = 'local_conversion_hash_manifest_unchanged_file'
        if method:
            stamps[key] = dict(identity, method=method)
            return True
    kwargs = dict(discard_cache=True)
    if progress is not None:
        kwargs['progress'] = progress
    matches = (network.hash_file(path, **kwargs) == row['sha256'] if row.get('sha256') else
               network.hash_file(path, 'sha1', git_blob=True, **kwargs) == row['git_blob'])
    if matches:
        stamps[key] = dict(identity, method='full_content_hash')
    return matches


# The other files a failed step names after its first error; the rest are counted.
LISTED_UNREACHABLE = 5
# Hundreds of small files are tried one after another, each through every source: with the network gone that takes
# many minutes. Once a file could not be fetched from any source and no byte has arrived for this long, the step stops
# and reports the network, keeping what is downloaded.
NETWORK_GIVE_UP_SECONDS = 120.
# A file no source could give while the network was down is tried again at the end of the step, once bytes have
# arrived since it failed (the network is back): up to this many more rounds, then the step fails naming it.
UNREACHABLE_ROUNDS = 2
# Room left beside the tested copy when a file that failed its check is replaced at once (#24).
REPLACE_RESERVE = 256 * 2**20
# What a source says when the connection itself is gone (network.download's classes); an HTTP answer, a wrong size or
# a damaged file is not tried again.
CONNECTION_LOST = frozenset(('dns', 'connect', 'timeout', 'reset', 'no-progress', 'proxy', 'incomplete'))


def connection_lost(error):
    """Every source of a file failed because the connection was gone, not because of what a source answered."""
    rows = getattr(error, 'package_attempts', None) or []
    return bool(rows) and not getattr(error, 'integrity', False) and all(
        row.get('error_class') in CONNECTION_LOST for row in rows)


def raise_unreachable(errors):
    """Once every other model file is done: fail with the first file no source could provide, naming the others.

    Each name is the file's own name from the pinned model list (download_one sets it), never a folder on this
    computer, so no part of the user's paths is added to the report."""
    if not errors:
        return
    first = errors[0]
    if len(errors) > 1:
        more = len(errors) - 1
        first.args = (str(first) + '\n%d more model file%s could not be downloaded from any source either: %s'
                      % (more, '' if more == 1 else 's', unreachable_names(errors[1:])),) + tuple(first.args[1:])
    raise first


def unreachable_names(errors):
    """Up to LISTED_UNREACHABLE file names (model_file), then how many more."""
    names = [getattr(error, 'model_file', None) or 'a model file' for error in errors]
    listed = ', '.join(names[:LISTED_UNREACHABLE])
    if len(names) > LISTED_UNREACHABLE:
        listed += ' and %d more' % (len(names) - LISTED_UNREACHABLE)
    return listed


def models(plan, *, beside=False):
    """`beside`: the installation in use goes on making videos meanwhile (prefetch). What is made here then leaves the disk to a video; a
    setup proper never waits for one, because that one may wait for the setup."""
    retained = []
    try:
        _models(plan, retained, beside)
    except BaseException as error:
        # All download/verifier threads have stopped before names are restored.
        for root, path, kept, approved, prior in reversed(retained):
            try:
                model_repair.restore(root, path, kept, approved, prior)
            except (OSError, ValueError) as rollback_error:
                error.add_note('Could not restore retained model %s: %s' % (path, rollback_error))
        raise


def _models(plan, retained, beside=False):
    # Use the same canonical spelling as compact_sources/ownership, including
    # Windows 8.3 temporary-directory aliases. Keep managed_model's link and
    # ownership checks intact; a different spelling must not lose the receipt.
    root = Path(plan['root']).expanduser().resolve()
    ledger = root / 'verified-models.json'
    stamps = load_ledger(ledger)
    model_dir, encoder_dir = (Path(plan[name]).expanduser().resolve() for name in ('model_dir', 'encoder_dir'))
    prepared = plan.get('prepared_model')
    from . import vae_files
    files = installation_model_files(prepared, plan.get('reuse_cache'), plan.get('sampling_caches'), vae_files.ALL, shared=plan.get('only') == 'shared')
    # An installation that has the decoder's FP32 shards converts them here to FP16 instead of downloading (vae_files).
    all_files = list(files)
    mode = plan.get('verification', 'auto')
    from .model_folder import without_held
    # One that is damaged is no reason to stop: the whole file comes instead, and is the one that is read.
    files = without_held(files, prepared, lambda path, size, sha256: verified(
        path, dict(bytes=size, sha256=sha256), stamps, mode=mode, progress=byte_progress('verify_progress', path)))
    from . import one_base
    if len(files) != len(all_files):
        save(ledger, stamps, durable=True)      # verify_cache does not read them again
    files += one_base.along(root, prepared, files, planned=plan.get('beside_files') or [])
    from . import setup_under_way, whole_from_base
    made_here = whole_from_base.instead(root, prepared, files, only=plan.get('from_base') or [], but=(plan.get('local_models') or {}).get('matches', {}))
    waiting = {row['file'] for row, *_ in made_here}
    files = [row for row in files if row['file'] not in waiting] + [small for _, small, _ in made_here]
    from .storage import release_owned
    release = lambda path: release_owned(root, model_dir, path)    # an FP32 shard goes only where this installation owns it
    from .local_models import key as local_key, import_file
    lock = threading.RLock()

    def emit(event, **details):
        with lock:
            # One write keeps concurrent progress events on separate lines.
            import sys
            sys.stdout.write(json.dumps(dict(event=event, **details)) + '\n')
            sys.stdout.flush()

    files, _ = vae_files.upgrade_here(files, model_dir, lambda: disk_space.free_bytes(model_dir), remove=release, emit=emit)
    replacements = {entry['path']: entry for entry in plan.get('replace_models', [])}
    if len(replacements) != len(plan.get('replace_models', [])):
        raise ValueError(model_repair.CHANGED)
    local_files, missing = [], []
    destinations = set()
    # Cheap metadata only: start known downloads without first hashing tens of
    # gigabytes of unrelated local weights. A local match is never downloaded.
    for row in files:
        path = model_target(row, model_dir, encoder_dir, prepared['directory'] if prepared else None)
        hf_directory = Path(prepared['directory']) if row.get('prepared') else model_dir if model_places.is_video(row) else encoder_dir
        if path in destinations:
            raise ValueError('Duplicate model destination in installation plan: ' + str(path))
        destinations.add(path)
        approved = replacements.get(str(path))
        if approved:
            if approved.get('expected_bytes') != row['bytes'] or approved.get('file') != path.name:
                raise ValueError(model_repair.CHANGED)
            model_repair.check(path, approved)
        local = (plan.get('local_models') or {}).get('matches', {}).get(local_key(row))
        entry = (row, path, hf_directory, local)
        (local_files if not approved and (path.exists() or path.is_symlink() or local) else missing).append(entry)
    if set(replacements) - {str(path) for path in destinations}:
        raise ValueError(model_repair.CHANGED)
    space_saver = plan.get('disk_mode') == 'extreme'
    if space_saver:
        from .install_disk import check_models
        check_models(local_files + missing, replacements=replacements)
    for name, approved in replacements.items():
        prior = model_repair.read(root).get(name)
        kept = model_repair.retain(root, Path(name), approved)
        retained.append((root, Path(name), kept, approved, prior))
        stamps.pop(name, None)
        emit('model_retained', file=name, keep_as=approved['keep_as'], retained=str(kept), bytes=approved['bytes'])
    stopped = threading.Event()
    failures = []
    ready = [0]

    def check():
        if stopped.is_set():
            raise CancelledError('Parallel model preparation stopped; all files retained')
        if space_saver:
            from .install_disk import check_floor
            check_floor((root, model_dir, encoder_dir))

    from .model_status import ModelProgress, NAMES, family
    model_progress = ModelProgress([(entry[0], 'found') for entry in local_files] +
                                   [(entry[0], 'download') for entry in missing] + [(row, 'found') for row, *_ in made_here], emit)
    model_progress.update()

    def complete(row, path, stamp, operation, origin=None):
        with lock:
            stamps[str(path)] = stamp
            if row.get('sampling_file'):
                save(path.with_suffix('.json'), dict(bytes=row['bytes'], sha256=row['sha256']))
            if origin:
                record_download(root, path, row, origin=origin)
            save(ledger, stamps, durable=True)
            ready[0] += 1
            emit('model_ready', index=ready[0], total=len(files) + len(made_here), file=str(path),
                 verification=stamp.get('method'), operation=operation)
        model_progress.update(row, phase='ready', done=row['bytes'], local=operation != 'download')

    def replace_mismatch(row, path, before):
        """Download the tested version of a local file that failed its check and put it in place (model_repair.
        replace_now). True when done; False when it cannot be (no room for a second copy, every source failed, the
        file changed meanwhile), and then nothing of the person's has changed. A stop is not swallowed."""
        if space_saver:
            return False            # the space saver keeps no second copy; the review decides there
        try:
            if disk_space.free_bytes(path.parent) < row['bytes'] + REPLACE_RESERVE:
                return False
        except OSError:
            return False
        emit('download_model', file=str(path), bytes=row['bytes'], name=NAMES[family(row)][0], replacing=True)
        model_progress.update(row, phase='downloading')
        last = [0.]
        def progress(done, total, speed, **extra):
            check()
            if time.monotonic() - last[0] >= 1:
                emit('download_progress', description=path.name, done_bytes=done, name=NAMES[family(row)][0],
                     total_bytes=total, bytes_per_second=speed, **extra)
                model_progress.update(row, phase='downloading', done=done, rate=speed)
                last[0] = time.monotonic()
        networking = dict(plan.get('network', {}))
        try:
            kept = model_repair.replace_now(root, path, row, lambda staged: model_transfer.download(
                row, staged, dict(plan, network=dict(networking, quiet=True, keep_going=True)), progress, model_headers))
        except (CancelledError, KeyboardInterrupt):
            raise
        except Exception as error:
            if stopped.is_set():
                raise           # another worker stopped the step: that error is the one reported
            emit('model_repair_failed', file=str(path), reason=type(error).__name__)
            return False
        if kept is None:
            return False
        emit('model_retained', file=str(path), keep_as=kept.name, retained=str(kept), bytes=before['bytes'])
        stamps.pop(str(path), None)
        complete(row, path, dict(file_identity(path, row), method='full_content_hash_resumable_download'),
                 'download', 'download')
        return True

    def verify_local():
        try:
            for index, (row, path, hf_directory, local) in enumerate(local_files):
                check()
                started, last = time.monotonic(), [0.]
                def progress(done, total):
                    check()
                    now = time.monotonic()
                    if done == 0 or done == total or now - last[0] >= .5:
                        emit('model_verification_progress', file=path.name, done_bytes=done,
                             name=NAMES[family(row)][0],
                             total_bytes=total, bytes_per_second=done / max(.001, now-started),
                             files_done=index, files_total=len(local_files), state='running')
                        model_progress.update(row, phase='verifying')
                        last[0] = now
                progress(0, row['bytes'])
                prior = {str(path): stamps.get(str(path), {})}
                before = model_repair.identity(path)
                if verified(path, row, prior, mode=mode, hf_directory=hf_directory, progress=progress):
                    complete(row, path, prior[str(path)], 'verify')
                elif path.exists() or path.is_symlink():
                    if before is None:
                        raise ValueError('Existing model failed integrity check; preserved without overwrite: ' + str(path))
                    model_repair.record(root, path, row, before)
                    # FreeVideo repairs it first (12-19 #24): the tested version is downloaded beside it and takes its
                    # place, the original kept as .replaced-<date>. Only when that cannot be done does the step stop
                    # with the card, the file left as it was.
                    if not replace_mismatch(row, path, before):
                        raise ValueError(model_repair.MISMATCH + ': ' + path.name + '\n' +
                                         model_repair.MISMATCH_PATH + ': ' + str(path) + '\n' +
                                         model_repair.CLI_FAILURE.format(file=path.name))
                elif local:
                    def local_progress(value):
                        check()
                        progress(value.get('done_bytes', 0), value.get('total_bytes', row['bytes']))
                    method = import_file(row, path, local, callback=local_progress)
                    complete(row, path, dict(file_identity(path, row), method='verified_local_' + method),
                             'verify', 'local-copy' if method == 'copy' else None)
                else:
                    # The reviewed existing file disappeared. A changed plan
                    # must not silently enlarge the approved download set.
                    raise FileNotFoundError('Local model disappeared; inspect setup again: ' + str(path))
            emit('model_verification_progress', files_done=len(local_files), files_total=len(local_files), state='complete')
        except BaseException as error:
            failures.append(error)
            stopped.set()
            emit('model_verification_progress', state='failed', files_total=len(local_files))
            raise

    # A file whose every source failed does not stop the others: they finish first, then the step fails
    # naming it (and how many more). Any other error (no space, a stop, a damaged file) stops at once,
    # and still names the files no source could provide before it.
    unreachable = []
    # Which file each of those errors is for and when it came, and when a byte last arrived (any file).
    failed, failed_at, arrived = {}, {}, [0.]

    def unreachable_file(error, entry):
        unreachable.append(error)
        failed[id(error)], failed_at[id(error)] = entry, time.monotonic()

    def download_missing():
        networking = dict(plan.get('network', {}))
        parent_check = networking.get('resource_check')
        def resource_check():
            check()
            if parent_check:
                parent_check()
        networking.update(resource_check=resource_check, keep_going=True)
        download_plan = dict(plan, network=networking)
        requested_workers = (plan.get('model_transfer') or {}).get('file_workers', 1)
        if space_saver:
            requested_workers = 1
        try:
            workers = max(1, min(len(missing), int(requested_workers)))
        except (TypeError, ValueError):
            workers = 1
        def download_one(entry, transfer_ready=None):
            row, path, hf_directory, _ = entry
            check()
            if space_saver:
                check_models(local_files + missing)
            # A user may copy a file in while setup is active. Do not claim
            # ownership of, replace, or download over that newly present file.
            if path.exists() or path.is_symlink():
                prior = {}
                if not verified(path, row, prior, mode=mode, hf_directory=hf_directory,
                                progress=byte_progress('verify_progress', path, name=NAMES[family(row)][0])):
                    raise ValueError('Model destination appeared with unexpected content: ' + str(path))
                complete(row, path, prior[str(path)], 'verify')
                return
            emit('download_model', file=str(path), bytes=row['bytes'], name=NAMES[family(row)][0])
            model_progress.update(row, phase='downloading')
            last_progress = [0.]
            def progress(done, total, speed, **extra):
                check()
                arrived[0] = time.monotonic()
                if time.monotonic() - last_progress[0] >= 1:
                    emit('download_progress', description=path.name, done_bytes=done,
                         name=NAMES[family(row)][0],
                         total_bytes=total, bytes_per_second=speed, **extra)
                    model_progress.update(row, phase='verifying' if done == row['bytes'] else 'downloading', done=done, rate=speed)
                    last_progress[0] = time.monotonic()
            def transfer_complete():
                # This event is emitted before the provider performs its
                # final pinned hash check.  Other file workers may already
                # be transferring the next shard, so the UI can distinguish
                # network completion from verified publication.
                emit('download_transfer_complete', file=str(path), bytes=row['bytes'])
                model_progress.update(row, phase='verifying', done=row['bytes'], rate=None)
                if transfer_ready is not None:
                    transfer_ready()
            try:
                if workers > 1:
                    model_transfer.download(row, path, download_plan, progress, model_headers,
                                            transfer_complete=transfer_complete)
                else:
                    # Keep compatibility with small test/tool integrations
                    # that implement the historic five-argument hook.
                    model_transfer.download(row, path, download_plan, progress, model_headers)
            except BaseException as error:
                model_progress.update(row, phase='paused')
                if isinstance(error, network.DownloadError):
                    error.model_file = Path(row['file']).name
                raise
            # download verified the complete content before renaming. Save the
            # final inode stamp without a second pass through large model files.
            complete(row, path, dict(file_identity(path, row), method='full_content_hash_resumable_download'),
                     'download', 'download')
        def download_small(entries):
            # Sampling tables are hundreds of small files: fetch them in parallel
            # with the request preflight's verified resumable transfers, instead
            # of one transfer process per file.
            from concurrent.futures import FIRST_EXCEPTION, wait
            moved = [time.monotonic()]   # when a byte last arrived or a file last finished
            def fetch(entry):
                row, path, hf_directory, _ = entry
                check()
                if path.exists() or path.is_symlink():
                    prior = {}
                    if not verified(path, row, prior, mode=mode, hf_directory=hf_directory):
                        raise ValueError('Model destination appeared with unexpected content: ' + str(path))
                    complete(row, path, prior[str(path)], 'verify')
                    return
                emit('download_model', file=str(path), bytes=row['bytes'], name=NAMES[family(row)][0])
                model_progress.update(row, phase='downloading')
                path.parent.mkdir(parents=True, exist_ok=True)
                last = [0.]
                def progress(done, size, speed, **_):
                    check()
                    moved[0] = arrived[0] = time.monotonic()
                    if time.monotonic() - last[0] >= .5:
                        model_progress.update(row, phase='downloading', done=done, rate=speed)
                        last[0] = time.monotonic()
                # Setup's approval to start a file over when its source cannot resume
                # (model_transfer passes it for the large files) covers the tables too.
                try:
                    network.download(network.model_urls(networking, row), path, row['sha256'], progress, keep_going=True,
                                     network=dict(networking, quiet=True, allow_model_restart=plan.get('allow_model_restart', False)),
                                     size=row['bytes'],
                                     category=network.model_family(row), headers_for=model_headers,
                                     keep_partial=True, stall_seconds=30, slow_seconds=15, low_speed_limit=64 * 1024)
                except network.DownloadError as error:
                    error.model_file = Path(row['file']).name
                    raise
                complete(row, path, dict(file_identity(path, row), method='full_content_hash_resumable_download'),
                         'download', 'download')
                moved[0] = time.monotonic()
            gave_up = False
            with ThreadPoolExecutor(max_workers=min(6, len(entries)), thread_name_prefix='sampling-download') as small_pool:
                started = [small_pool.submit(fetch, entry) for entry in entries]
                pending = set(started)
                while pending:
                    done, pending = wait(pending, timeout=5, return_when=FIRST_EXCEPTION)
                    lost = [future for future in started if future in done and future.exception() is not None]
                    for future in lost:
                        if isinstance(future.exception(), network.DownloadError) and future.exception() not in unreachable:
                            unreachable_file(future.exception(), entries[started.index(future)])
                    stop = next((future for future in lost
                                 if not isinstance(future.exception(), network.DownloadError)), None)
                    if stop is not None:
                        stopped.set()
                        for future in started:
                            future.cancel()
                        raise stop.exception()
                    if unreachable and pending and time.monotonic() - moved[0] >= NETWORK_GIVE_UP_SECONDS:
                        gave_up = True
                        stopped.set()
                        for future in started:
                            future.cancel()
                        break
            if gave_up:
                raise_unreachable(unreachable)

        def try_again():
            # The network came back after these files failed (bytes have arrived since): fetch them again, the small
            # tables together as before and the large files one after another, before the step names any of them.
            for _ in range(UNREACHABLE_ROUNDS):
                entries = [failed.get(id(error)) for error in unreachable]
                if (not entries or None in entries or not all(map(connection_lost, unreachable))
                        or arrived[0] <= min(failed_at[id(error)] for error in unreachable)):
                    break
                unreachable.clear()
                emit('download_retry_unreachable', files=len(entries))
                again = [entry for entry in entries if entry[0].get('sampling_file')]
                if again:
                    download_small(again)
                for entry in entries:
                    if not entry[0].get('sampling_file'):
                        try:
                            download_one(entry)
                        except network.DownloadError as error:
                            unreachable_file(error, entry)
            raise_unreachable(unreachable)
        small = [entry for entry in missing if entry[0].get('sampling_file')]
        large = [entry for entry in missing if not entry[0].get('sampling_file')]
        if small:
            download_small(small)
        # Explicitly preserve the old one-file behavior for plans without the
        # new policy field. When enabled, use a two-slot pipeline: one child
        # can finish its pinned hash while the next child transfers. The
        # transfer-ready callback dispatches the next file only after the
        # current body has ended, preventing multiple large network bodies
        # from being started at once.
        if workers == 1:
            for entry in large:
                try:
                    download_one(entry)
                except network.DownloadError as error:
                    unreachable_file(error, entry)
            try_again()
            return
        # Do not turn this into an unbounded file pool: each transfer child
        # has its own native range buffers and process guard. Two slots are
        # enough to overlap network I/O with the previous file's final hash.
        condition = threading.Condition()
        entries = iter(large)
        futures, state, owner = set(), {'active': 0, 'finished': 0, 'error': None}, {}
        pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='model-download')

        def submit_next():
            with condition:
                if stopped.is_set():
                    return False
                try:
                    entry = next(entries)
                except StopIteration:
                    return False
                state['active'] += 1
                # The callback is invoked before the worker returns, while
                # its final integrity check is still running. It may submit
                # the next file to the second slot.
                future = pool.submit(download_one, entry, submit_next)
                owner[future] = entry
                futures.add(future)
                future.add_done_callback(finished)
                return True

        def finished(future):
            error = None
            try:
                if future.cancelled():
                    error = CancelledError()
                else:
                    error = future.exception()
            except BaseException as caught:
                error = caught
            with condition:
                state['active'] -= 1
                state['finished'] += 1
                if isinstance(error, network.DownloadError) and state['error'] is None:
                    unreachable_file(error, owner.get(future))
                    error = None  # the next file goes on; the step fails once all are done
                if error is not None and state['error'] is None:
                    state['error'] = error
                    stopped.set()
                # Files without a transport callback (a copied-in file or a
                # tiny fallback transfer, or one whose sources all failed)
                # still advance the pipeline after they finish.
                if error is None and state['active'] == 0 and state['finished'] < len(large):
                    submit_next()
                condition.notify_all()

        try:
            submit_next()
            with condition:
                while state['finished'] < len(large) and state['error'] is None:
                    condition.wait(.2)
            if state['error'] is not None:
                raise state['error']
        finally:
            if state['error'] is not None:
                stopped.set()
            for future in futures:
                future.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
        try_again()

    def make_here():
        """The whole files made from the ones a model beside brought (whole_from_base); one that cannot be made is downloaded after all."""
        def target(row):
            return model_target(row, model_dir, encoder_dir, prepared['directory'])
        def made(row, index):
            complete(row, target(row), dict(file_identity(target(row), row), method='full_content_hash_made_here'), 'make', 'download')
            emit('model_making', index=index, total=len(made_here), file=target(row).name)
        emit('model_making', index=0, total=len(made_here), file='')
        def waits(index, waiting):
            emit('model_making', index=index, total=len(made_here), file='', waits=waiting)
        left = whole_from_base.make([(row, target(row), target(small), base) for row, small, base in made_here], check=check, made=made,
                                    way=lambda: beside and setup_under_way.video_made(root), waits=waits)
        if left:
            for row in left:
                emit('model_not_made', file=str(target(row)))
                model_progress.files[(row['repo'], row['file'])]['origin'] = 'download'
            missing[:] = [(row, target(row), Path(prepared['directory']), None) for row in left]
            download_missing()
    # One bounded disk verifier plus a bounded native multi-connection
    # downloader. Same-file SDK concurrency and its live RAM guard remain
    # unchanged; file_workers only overlaps separate files.
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='model-verification') as pool:
        if space_saver:
            verify_local()  # Local copies must also finish before downloads start.
        verification = pool.submit(verify_local) if local_files and not space_saver else None
        try:
            download_missing()
            if verification is not None:
                verification.result()
            if made_here:
                make_here()
        except BaseException as error:
            stopped.set()
            model_progress.update(phase='paused')
            # The first worker to fail stops the other, which then raises a
            # cancellation. Report the failure that stopped preparation.
            cause = next((f for f in failures if not isinstance(f, CancelledError)), None)
            stopping = cause if cause is not None and isinstance(error, CancelledError) else error
            if unreachable and not isinstance(stopping, network.DownloadError):
                stopping.add_note('Before setup stopped, no source could provide: ' + unreachable_names(unreachable))
            if stopping is not error:
                raise stopping
            raise
    # Every file is in place and checked: a decoder FP32 shard whose FP16 file came by download (the local conversion did
    # not check) is of no more use.
    vae_files.remove_superseded(all_files, model_dir, release)
    whole_from_base.tidy(prepared, all_files)
    # JSON is valid YAML and safely represents spaces and punctuation in paths.
    save(root / 'encoder-paths.yaml', {'freevideo': {'base_path': str(encoder_dir), 'text_encoders': 'text_encoders/'}},
         durable=True)


def verify_cache(plan, cache):
    """Verify every expected group before acknowledging readiness or cleanup."""
    cache = Path(cache).resolve()
    manifest = json.loads((cache / 'manifest.json').read_text(encoding='utf-8'))
    config = json.loads((Path(plan['model_dir']) / 'h3-base/transformer/config.json').read_text(encoding='utf-8'))
    count = config['num_layers']
    from .adaln_assets import SLIM_FORMATS, validate_catalog, check_table, asset_path
    slim = manifest.get('format') in SLIM_FORMATS
    kinds = ('blocks',) if slim else ('blocks', 'adaln')
    expected = {'root'} | {kind + '/' + '%02d' % i for kind in kinds for i in range(count)}
    groups = manifest.get('groups', [])
    if (manifest.get('precision') not in ('fp8', 'int8') or not manifest.get('linears')
            or len(groups) != len(expected) or {r.get('group') for r in groups} != expected):
        raise ValueError('Prepared cache is not complete; original model files retained')
    ledger = Path(plan['root']) / 'verified-cache.json'
    stamps = load_ledger(ledger)
    assets = list(validate_catalog(manifest, count))
    total = len(groups) + len(assets)
    from .model_folder import held, shared
    known = shared(cache)
    read = load_ledger(Path(plan['root']) / 'verified-models.json') if known else {}
    before = dict(read)
    step('Model files verifying', 0, total)
    for index, row in enumerate(groups, 1):
        if row['file'] != row['group'] + '.safetensors':
            raise ValueError('Unexpected FP8 group path; original files retained')
        two = held(cache, row['file'], known)       # read from two others, or this file
        if not all(verified(path, dict(row, bytes=size, sha256=sha256), read if two else stamps, mode=plan.get('verification', 'auto'),
                            producer_receipt=None if two else cache / 'manifest.json', progress=byte_progress('verify_progress', path))
                   for path, size, sha256 in two or [(cache / row['file'], row['bytes'], row['sha256'])]):
            raise ValueError('Existing FP8 cache failed integrity check: ' + row['file'] + '. Rerun setup with --rebuild-cache; failed files are retained.')
        step('Model files verifying', index, total)
    for index, (row, identity) in enumerate(assets, len(groups) + 1):
        path = asset_path(cache, row['file'])
        if not verified(path, row, stamps, mode=plan.get('verification', 'auto'),
                        progress=byte_progress('verify_progress', path)):
            raise ValueError('AdaLN model asset failed integrity check: ' + row['file'])
        check_table(path, row, identity, verify_hash=False)
        step('Model files verifying', index, total)
    save(ledger, stamps, durable=True)
    if read != before:
        save(Path(plan['root']) / 'verified-models.json', read, durable=True)
    return manifest


def prepare(plan, out):
    step('Model files preparing')
    root = Path(plan['root'])
    prepared = plan.get('prepared_model')
    cache_format = dict(capability=plan.get('inventory', {}).get('hardware', {}).get('capability'),
                        scale_granularity=plan.get('model_scale_granularity'))
    if prepared:
        from .prepared_model import verify_manifest
        verify_manifest(prepared)
        cache = Path(prepared['cache'])
        from .install_tuning import cache_compatible
        if not cache_compatible(cache, **cache_format):
            raise ValueError('Downloaded prepared model differs from this GPU scale format')
    elif plan.get('reuse_cache'):
        cache = Path(plan['reuse_cache'])
        from .install_tuning import cache_compatible
        manifest = json.loads((cache / 'manifest.json').read_text(encoding='utf-8'))
        if manifest.get('precision') not in ('fp8', 'int8'):
            raise ValueError('Reuse cache must contain FP8 or int8 storage.')
        if not cache_compatible(cache, **cache_format):
            raise ValueError('FP8 scale format differs from this GPU. Omit --cache to prepare the correct one.')
        from .other_installations import say_used
        say_used(root, cache)
    else:
        if plan.get('device_backend') == 'mps':
            raise ValueError('Mac setup requires verified prepared weights; select the prepared model source')
        from .paths import add_vdn
        add_vdn()
        import torch
        torch.set_num_threads(min(4, os.cpu_count() or 1))
        from .fp8 import prepare_streamed
        model_dir = Path(plan['model_dir'])
        base, checkpoint = model_dir / 'h3-base', model_dir / 'stage-dmd-step-250'
        with runtime_lock():
            cache = prepare_streamed(base, checkpoint, root / 'prepared')
    verify_cache(plan, cache)
    record = {'cache': str(cache), 'verified_at_epoch': time.time(),
              'model_revision': json.loads((PACKAGE / 'dependencies.json').read_text(encoding='utf-8'))['models']['vdn_revision']}
    record.update({key: said for key, said in own_record(root, cache).items() if key == 'model_revision'})
    if prepared:
        record['prepared_model'] = {k: prepared[k] for k in ('repo', 'revision', 'scale_granularity')}
    save(out, record)
    save(root / 'prepared-cache.json', record, durable=True)


def prefetch(plan, out):
    """Fetch the prepared format an installation is about to switch to, beside the one in use.

    Generation keeps running on the installed model: only the setup lease is
    held (no concurrent setup run). A shared encoder replacement clears readiness
    while it runs and restores it once it ends with the files back in place;
    otherwise machine.json and prepared-cache.json are not touched.
    The setup run that switches afterwards finds every file present and verified.
    """
    from .base_model import none_installed
    from .prepared_model import files as prepared_files
    root = Path(plan['root']).expanduser().resolve()
    prepared = plan.get('prepared_model')
    if not prepared or plan.get('reuse_cache'):
        raise ValueError('Prefetch needs a prepared model this installation does not use yet')
    machine = json.loads((root / 'machine.json').read_text(encoding='utf-8'))
    # One that has only models installed beside, and none of its own yet, makes videos too.
    none = none_installed(machine)
    if not machine.get('ready') or not (machine.get('cache') or none):
        raise ValueError('Prefetch runs beside a working installation; complete setup first')
    if not none and Path(machine['cache']).resolve() == Path(prepared['cache']).resolve():
        raise ValueError('This prepared model is already in use')
    with runtime_lock(root / 'setup.lock', inherit=False):
        encoder_repair = any(Path(row['path']).resolve().is_relative_to(Path(plan['encoder_dir']).resolve())
                             for row in plan.get('replace_models', []))
        def readiness(value):
            # Change only the flag: the file may have been updated since it was read.
            current = json.loads((root / 'machine.json').read_text(encoding='utf-8'))
            save(root / 'machine.json', dict(current, ready=value), durable=True)
            kept_records.mend(root)
        if encoder_repair:
            readiness(False)
        try:
            models(plan, beside=not encoder_repair)
        except BaseException as error:
            # models() restored every retained file unless it says otherwise.
            if encoder_repair and not any(note.startswith('Could not restore')
                                          for note in getattr(error, '__notes__', ())):
                readiness(True)
            raise
        if encoder_repair:
            readiness(True)
    directory = Path(prepared['directory'])
    from .model_folder import without_held
    rows = without_held(prepared_files(prepared), prepared)
    present = [row for row in rows if (directory / row['file']).is_file()
               and (directory / row['file']).stat().st_size == row['bytes']]
    result = dict(schema_version=1, scale_granularity=prepared['scale_granularity'], revision=prepared['revision'],
                  cache=prepared['cache'], files=len(rows), present=len(present),
                  bytes=sum(row['bytes'] for row in rows), complete=len(present) == len(rows), finished=time.time())
    save(out, result)
    print(json.dumps(dict(event='prefetch_complete', **result)), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', required=True, type=Path)
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument('--prepare', action='store_true')
    operation.add_argument('--cleanup', action='store_true')
    operation.add_argument('--prefetch', action='store_true',
                           help='Download and verify another prepared format while the installed one stays in use')
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    if (args.prepare or args.cleanup or args.prefetch) and args.out is None:
        parser.error('--out is required for preparation, cleanup and prefetch reports')
    plan = json.loads(args.plan.read_text(encoding='utf-8'))
    if args.cleanup:
        record = json.loads((Path(plan['root']) / 'prepared-cache.json').read_text(encoding='utf-8'))
        verify_cache(plan, record['cache'])
        reporters = {}
        def cleanup_progress(path, done, total):
            if path not in reporters:
                reporters[path] = byte_progress('verify_progress', path)
            reporters[path](done, total)
        result = compact_sources(plan, json.loads((PACKAGE / 'model_files.json').read_text(encoding='utf-8')), args.out,
                                 progress=cleanup_progress)
        print(json.dumps({'event': 'storage_compacted', **result}), flush=True)
    elif args.prepare:
        prepare(plan, args.out)
    elif args.prefetch:
        prefetch(plan, args.out)
    else:
        models(plan)


if __name__ == '__main__':
    main()

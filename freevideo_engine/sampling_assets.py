"""Sampling constants: the refinement tables every installation needs, plus the
optional quality levels, installed together or prepared before generation.

Uses the installer's catalogs, measurements, connection preferences and verified
resumable transfers. No model import, GPU work or prompt text is needed here.
"""
import json
import errno
from functools import lru_cache
from pathlib import Path
import re
import sys
import time
from . import disk_space
from .long_paths import io_path, plain_errors

COMMUNITY_PREFIX = 'community-sigma3-'
UPSCALE_PREFIX = 'upscale-sigma3-'
WORKERS = 6
UNAVAILABLE = 'SAMPLING_TABLE_UNAVAILABLE: '
NO_ROOM = 'Not enough disk space for sampling caches: %.0f MiB needed, %.0f MiB free in %s. Free space and retry.'
# A file every source failed for is tried once more, starting from another source, before the card (12-19 #29).
RETRIES = 1
# FreeVideo's own ModelScope copy of a sampling table the model's ModelScope mirror does not hold (the HF path under
# models/sampling-presets/, the same bytes and SHA-256): without it such a table had Hugging Face and hf-mirror only.
MIRROR = dict(repo='BowenXue/FreeVideo-releases', revision='50c5e93342feb490ed735e0ba64550fbfd3434f0',
              folder='models/sampling-presets')  # 50 upscale files checked back by size and SHA-256


class SamplingTableUnavailable(RuntimeError):
    """A request's tables could not be downloaded; keep the transfer cause copyable."""
    def __init__(self, details, cause):
        self.details = details
        super().__init__(UNAVAILABLE + json.dumps(details, separators=(',', ':')) + '\n' + str(cause))


class _DownloadFailure(Exception):
    def __init__(self, cause):
        self.cause = cause


def _cancel_or_disk(error):
    return (isinstance(error, (InterruptedError, KeyboardInterrupt)) or
            isinstance(error, OSError) and error.errno == errno.ENOSPC or
            bool(re.search(r'interrupt|cancel', type(error).__name__, re.I)) or
            bool(re.search(r'cancelled|canceled|interrupted|not enough disk space|insufficient disk space|'
                           r'no space left|\[Errno 28\]|\[WinError 112\]|取消|磁盘空间不足', str(error), re.I)))


def available_levels(cache, shared, manifest, kind, catalog):
    """Complete tables for this task and these weights, including the bundled 8 steps."""
    from . import adaln_assets as assets
    weights = assets.weight_identity(manifest)
    # Bundled tables have no task field; their exact clock identifies the task.
    # Match its published refinement clock's channels/dtype/modality contract.
    task_tables = [t for t in catalog if t.get('task') == kind and t['identity']['weights'] == weights]
    identities = [t['identity'] for t in task_tables]
    bundled = [t for t in manifest.get('adaln_tables', []) if kind in ('t2va', 'i2va') and
               t['identity']['weights'] == weights and any(
                   all(t['identity'].get(k) == identity.get(k) for k in ('channels', 'dtype', 'modality_rows'))
                   and len(t['identity']['timesteps'][0]) == len(identity['timesteps'][0])
                   for identity in identities)]

    def ready(table, embedded=False):
        for row in table['files']:
            found = False
            for folder in ((cache,) if embedded else (cache, shared)):
                path = assets.asset_path(folder, row['file'])
                try:
                    marker = path.with_suffix('.json')
                    # Imported shared tables need no receipt yet: prepare()
                    # verifies them and writes one without downloading.
                    if not embedded and (folder == cache or marker.is_file()):
                        receipt = json.loads(marker.read_text(encoding='utf-8'))
                        if any(receipt.get(k) != row[k] for k in ('bytes', 'sha256')):
                            continue
                    assets.check_table(path, row, table['identity'])
                    found = True
                    break
                except (OSError, ValueError, KeyError, TypeError):
                    continue
            if not found:
                return False
        return bool(table['files'])

    def base_ready(steps):
        return any(len(t['identity']['timesteps']) == steps and ready(t, True) for t in bundled) or any(
            not refinement(t) and not upscale(t) and len(t['identity']['timesteps']) == steps and ready(t)
            for t in task_tables)

    refine_ready = any(refinement(t) and ready(t) for t in task_tables)
    from .tiers import table
    return [i for i, tier in enumerate(table(sys.platform == 'darwin').values())
            if base_ready(tier['steps']) and (not tier['two_pass'] or refine_ready)]


@plain_errors
def tables():
    from .beside_install import banks as beside
    from .prepared_model import CATALOG
    catalog = json.loads(io_path(CATALOG).read_text(encoding='utf-8'))
    banks = catalog.get('optional_adaln_sets', []) + [catalog.get('optional_adaln', {})] + beside()
    seen, result = set(), []
    for bank in banks:
        for table in bank.get('tables', []):
            if table['directory'] in seen:
                continue
            seen.add(table['directory'])
            # The tables for other step counts (about 54 GB) are fetched only
            # by the request that uses one; offline packs leave them out.
            result.append(dict(table, download={k: bank[k] for k in ('repo', 'revision', 'prefix', 'modelscope') if k in bank},
                               on_demand=bool(bank.get('on_demand')),
                               offline_pack=bank.get('offline_pack', True) is not False))
    return result


def refinement(table):
    """Tables of the independent three-step refinement clock. A bank of beside_models.json holds those of both passes: there
    the table says it."""
    return bool(table.get('second_pass')) or table['download']['prefix'].startswith(COMMUNITY_PREFIX)


def upscale(table):
    """Tables of the clock that upscales a finished video (refine_schedule.UPSCALE). They are neither a first-pass
    level nor the refinement of a quality level; only an upscale request fetches them."""
    return table['download']['prefix'].startswith(UPSCALE_PREFIX)


def required(table):
    """The default 8 + 3 refinement must work offline after setup.

    On-demand tables (reference audio) are never part of setup or of "every
    quality level": the request that needs them fetches them before it starts.
    """
    return refinement(table) and not table.get('on_demand')


def preset(table):
    """Tables the "prepare all quality levels" option installs."""
    return not table.get('on_demand')


def files(selected=None):
    result = []
    for table in tables() if selected is None else selected:
        remote = table['download']
        result.extend(dict(row, repo=remote['repo'], revision=remote['revision'],
            file=remote['prefix'] + '/' + row['file'], sampling_file=row['file'])
            for row in table['files'])
    return result


def usable_with(cache):
    """Published tables match prepared weights; a locally converted cache may not."""
    from . import adaln_assets as assets
    try:
        manifest = json.loads((io_path(cache) / 'manifest.json').read_text(encoding='utf-8'))
        weights = assets.weight_identity(manifest)
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return any(table['identity']['weights'] == weights for table in tables())


def installed(machine):
    """Every quality level is on disk, or none applies to these weights."""
    if not usable_with(machine['cache']):
        return True
    folders = (io_path(cache_root(machine['model_root'])), io_path(machine['cache']))
    def present(row):
        return any((folder / row['sampling_file']).is_file()
                   and (folder / row['sampling_file']).stat().st_size == row['bytes'] for folder in folders)
    return all(present(row) for row in files([t for t in tables() if preset(t)]))


def install_files(everything):
    """Setup always installs the refinement tables; the option adds every level."""
    return files([t for t in tables() if (preset(t) if everything else required(t))])


@lru_cache(maxsize=1)
def total_bytes():
    """Extra bytes the "prepare all quality levels" option adds to setup."""
    return sum(row['bytes'] for table in tables() if preset(table) and not required(table) for row in table['files'])


def cache_root(model_root):
    return Path(model_root) / 'sampling-cache'


def given(media):
    """What the person gave a video to go by, in the words of the page: 'audio', 'images' or None. A continuation reads the
    tables of references with none given, and a reference video is neither: those are not told of what they did not add."""
    kinds = {ref['kind'] for ref in media.get('references', []) if ref.get('early_steps') != 0}
    return 'audio' if 'audio' in kinds else 'images' if kinds == {'image'} else None


def engine_task(media, base=None):
    """The task the engine selects after encoding these references.

    A reference video counts as audio when it has an audio stream, exactly as
    the encoder decides, unless the request turned that video's sound off;
    tables therefore match before the request starts. A voice-only reference
    video is read as audio and never counts as a picture.
    """
    from .media_request import task_for
    task = task_for(media)
    if task != 'ref2va' or media.get('conditioning_info'):
        return task
    visual = audio = False
    for ref in media.get('references', []):
        voice = ref['kind'] == 'video' and ref.get('voice_only')
        visual |= ref['kind'] in ('image', 'video') and not voice
        audio |= ref['kind'] == 'audio' or bool(voice)
        if ref['kind'] == 'video' and not audio and ref.get('sound') is not False and not ref.get('guide'):
            path = Path(ref['path'])
            if base is not None and not path.is_absolute():
                path = Path(base) / path
            try:
                import av
                with av.open(str(path)) as container:
                    audio = bool(container.streams.audio)
            except Exception:  # Unreadable media fail in the encoder with details.
                pass
    return 'ref2va_av' if visual and audio else 'ref2va_audio' if audio else 'ref2va'


def retire_superseded(machine):
    """Remove reference-audio tables 0.3.5 replaced, once their replacements are on disk.

    Never fails a request: what cannot be removed stays and is reported.
    """
    from .paths import model_root
    from .superseded_tables import retire
    shared = cache_root(machine['model_root'])
    roots = [shared, Path(machine['cache'])]
    # 0.2.0 engine processes fetched tables below FREEVIDEO_HOME/models as well.
    legacy = cache_root(model_root())
    if legacy != shared:
        roots.append(legacy)
    try:
        result = retire(roots, tables())
    except Exception as error:  # Cleanup is best effort; the request continues.
        result = dict(removed=[], kept=[], removed_bytes=0, error=type(error).__name__)
    if result['removed'] or result['kept'] or result.get('error'):
        print(json.dumps(dict(event='superseded_tables', removed=len(result['removed']),
                              removed_bytes=result['removed_bytes'], kept=result['kept'][:10],
                              error=result.get('error'))), flush=True)
    return result


def shifts(table):
    """(video, audio): the time shifts of the steps this table is for, read from its times.

    Of N even steps, step K has the time t with t / (1 - t) = K / (N - K) / shift. A single step is the same with every
    shift: nothing is given for it."""
    times = table['identity']['timesteps']
    if len(times) == 1:
        return ()
    ratio = 1 / (len(times) - 1)
    return tuple(ratio * (1 - time) / time for time in times[1][:2])


def _at(table, both, points):
    """Whether this table is for these unshifted noise levels (step_grid.points) at these time shifts. The first step begins at
    time 0 with all of them: its row holds that time once."""
    times = table['identity']['timesteps']
    return len(times) == len(points) - 1 and all(abs(found - (1 - level) / (1 - level + shift * level)) < 1e-5
        for row, level in zip(times[1:], points[1:]) for found, shift in zip(row, both))


def _for_steps(table, sampling):
    """Whether this table is one of a first pass at the request's step count, time shifts and noise levels."""
    both, points = sampling.get('shifts') or (12., 3.), sampling.get('points')
    return len(table['identity']['timesteps']) == sampling['base_steps'] and (
        _at(table, both, points) if points else all(abs(found - given) < .01 * given for found, given in zip(shifts(table), both)))


def _kind(task):
    return 'i2va' if task in ('i2va', 'l2va', 'fl2va', 'ref2va') else task


def _kind_of(rows):
    """The kind of request a computed table is for, read from its times (adaln.modality_timesteps): pictures add a time
    just below 1, reference sound the time 1."""
    last = rows[0][-1]
    pictures = any(.99 < time < 1. for time in rows[0])
    return ('ref2va_av' if pictures else 'ref2va_audio') if last == 1. else 'i2va' if pictures else 't2va'


def _made_for(folder, count, steps, kind):
    """Whether all `count` tables are in this folder and are for so many steps of such a request, by the first one's own header.

    A request with pictures and one with sound have the same number of times, so these two are not told apart. It is asked only the
    first time after the folder's identity.json was damaged; mistaken, the page does not say beforehand that the original weights come."""
    from . import adaln_assets as assets
    times = dict(t2va=2, i2va=3, ref2va_audio=3, ref2va_av=4)[kind]         # different ones in a step after the first
    try:
        header = assets.tensor_header(folder / '00.safetensors')
        return (len(header) == steps and header['step_%d' % (steps - 1)]['shape'][0] == 3 * (times if steps > 1 else times - 1)
                and all((folder / ('%02d.json' % index)).is_file() for index in range(count)))
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return False


def original_weights(cache, manifest, sampling, task):
    """What a request needs whose step count (or time shifts) no table was published for: the original modulation
    weights of the model, which the engine downloads once and computes the table from
    (adaln_assets.restore_projections). {} when there is a table or nothing to compute one from, else {missing: [rows],
    download, table_bytes}: `missing` is empty when the weights are here, the table takes its room all the same."""
    from . import adaln_assets as assets
    from .policy import adaln_extra_bytes
    from .refine_schedule import UPSCALE
    source = (manifest.get('adaln_sources') or {}).get('download') or {}
    # A finished video made larger has no first pass; a LoRA with a modulation of its own brings its tables or none.
    groups = assets.projection_groups(manifest)
    if not groups or sampling.get('refine_schedule') == UPSCALE or sampling.get('modulation'):
        return {}
    kind, weights, cache = _kind(task), assets.weight_identity(manifest), Path(cache)
    if any(t.get('task', kind) == kind and _kind_of(t['identity']['timesteps']) == kind and _for_steps(t, sampling)
           for t in manifest.get('adaln_tables', [])):
        return {}
    computed = 0
    for marker in io_path(cache).glob('adaln-tables-v2-*/identity.json'):
        try:
            identity = json.loads(marker.read_text(encoding='utf-8'))
            if (identity['weights'] == weights and _kind_of(identity['timesteps']) == kind and _for_steps(dict(identity=identity), sampling)):
                computed = max(computed, sum((marker.parent / ('%02d.json' % index)).is_file() for index in range(len(groups))))
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            # The engine writes this file again and goes on with the tables: they say themselves of how many steps they are.
            if _made_for(marker.parent, len(groups), sampling['base_steps'], kind):
                computed = len(groups)
    if computed == len(groups):
        return {}
    missing = []
    for row in groups:
        try:
            if io_path(assets.asset_path(cache, row['file'], look=True)).stat().st_size == row['bytes']:
                continue
        except OSError:
            pass
        missing.append(row)
    if missing and not source:
        return {}
    # Counted as beyond eight steps: the first eight of these are the table's own. A table begun and not finished goes on.
    size = adaln_extra_bytes(dict(steps=sampling['base_steps'] + 8, task=task)) * (len(groups) - computed) // len(groups)
    return dict(missing=missing, download=dict(source, prefix=source.get('prefix', 'cache')), table_bytes=size)


def select(manifest, sampling, task, catalog=None, cache=None):
    """The published tables one request samples with; the single selection rule.

    prepare() fetches exactly these and pending() reports them without touching disk. A cache that holds the original
    projections computes the upscale clock's table from them, as before it was published (TableCache does the same).
    `sampling` names the time shifts (video, audio), the noise levels (points) and the modulation only where an
    acceleration LoRA has its own; with a modulation of its own its tables are those of other weights (weight_delta).
    """
    from . import adaln_assets as assets
    from .refine_schedule import COMMUNITY, UPSCALE
    from .weight_delta import tables_manifest
    weights = assets.weight_identity(tables_manifest(manifest, sampling))
    kind = _kind(task)
    def needed(table):
        count = len(table['identity']['timesteps'])
        if upscale(table):
            return (count == 3 and sampling.get('refine_schedule') == UPSCALE
                    and not (cache is not None and assets.sources_present(cache, manifest)))
        return (count == 3 and sampling.get('refine_schedule') == COMMUNITY if refinement(table)
                else _for_steps(table, sampling))
    return kind, [t for t in (tables() if catalog is None else catalog) if t.get('task') == kind
                  and needed(t) and t['identity']['weights'] == weights]


def pending(root, machine, sampling, task):
    """Read-only: table files this request would download. Nothing is written,
    moved or fetched; a file of the right size counts as present (prepare()
    hashes it once and downloads again if it does not match)."""
    from . import adaln_assets as assets
    cache = Path(machine['cache'])
    try:
        manifest = json.loads(io_path(cache / 'manifest.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    _, selected = select(manifest, sampling, task, cache=cache)
    shared = cache_root(machine['model_root'])
    missing = []
    for table in selected:
        for row in table['files']:
            for folder in (cache, shared):
                path = assets.asset_path(folder, row['file'], look=True)
                try:
                    if io_path(path).stat().st_size == row['bytes']:
                        break
                except OSError:
                    pass
            else:
                missing.append(dict(table=table, row=row))
    if not any(not refinement(table) and not upscale(table) for table in selected):
        weights = original_weights(cache, manifest, sampling, task)
        missing += [dict(table=dict(download=weights['download']), row=row) for row in weights.get('missing', [])]
    return missing


def mirrored(remote, row):
    """The download spec of one table file: Hugging Face (and its mirror) by repo and revision, and, for a bank the
    model's own ModelScope mirror does not hold (the upscale tables of 11-26), FreeVideo's ModelScope copy at the same
    path (network.modelscope_mapping reads it from the row). A bank that mirror holds keeps it, pinned as it is."""
    from . import network
    path = remote['prefix'] + '/' + row['file']
    spec = dict(repo=remote['repo'], revision=remote['revision'], file=path)
    if remote.get('modelscope'):            # a bank of beside_models.json says where its own copy is
        spec['modelscope'] = dict(remote['modelscope'], file=path)
    elif 'modelscope' not in remote and network.modelscope_mapping(spec) is None:
        spec['modelscope'] = dict(repo=MIRROR['repo'], revision=MIRROR['revision'], file=MIRROR['folder'] + '/' + path)
    return spec


def prepare(root, machine, sampling, task, *, progress, interrupted=None, environ=None, references=None):
    """Fetch only this request's missing tables before starting its timer. `references`: what they are said to be for (`given`)."""
    from .refine_schedule import UPSCALE
    cache = Path(machine['cache'])
    if not (cache / 'manifest.json').is_file():
        return dict(seconds=0., downloaded_bytes=0)  # Generation reports an invalid installation.
    manifest = json.loads((cache / 'manifest.json').read_text(encoding='utf-8'))
    catalog = tables()
    kind, selected = select(manifest, sampling, task, catalog, cache=cache)
    root = Path(root)
    shared = cache_root(machine['model_root'])
    if not any(not refinement(table) and not upscale(table) for table in selected):
        # Said before anything is started, not after the text was read and the model half loaded.
        weights = original_weights(cache, manifest, sampling, task)
        if weights:
            needed = sum(row['bytes'] for row in weights['missing']) + weights['table_bytes'] + 1024**3
            free = disk_space.free_bytes(cache)
            if free < needed:
                raise ValueError(NO_ROOM % (needed / 2**20, free / 2**20, cache))
    try:
        done = bring(root, cache, shared, selected, progress=progress, interrupted=interrupted, environ=environ)
    except _DownloadFailure as failure:
        # An acceleration with time shifts, noise levels or a modulation of its own has tables of its own: the levels whose
        # usual tables are here are no way out of it.
        own = any(sampling.get(key) for key in ('shifts', 'points', 'modulation'))
        available = [] if own else available_levels(cache, shared, manifest, kind, catalog)
        details = dict(base_steps=sampling['base_steps'], two_pass=bool(sampling.get('enabled')),
                       refine_steps=sampling.get('refine_steps', 0), missing_bytes=failure.bytes,
                       available=available,
                       decimal_sizes=sys.platform == 'darwin',
                       **({'step_cache': sampling['step_cache']} if sampling.get('step_cache') else {}),
                       **({'scale': sampling['scale']} if sampling.get('scale', 2) != 2 else {}),
                       # An upscale of a finished video is no quality level: its card says what it was for.
                       **({'upscale': True} if sampling.get('refine_schedule') == UPSCALE else {}),
                       # With no level to go on with, the card says what the files are for and not a level.
                       **({'references': references} if references and not available else {}))
        raise SamplingTableUnavailable(details, failure.cause) from failure.cause
    retire_superseded(machine)
    return done


def bring(root, cache, shared, selected, *, progress, interrupted=None, environ=None):
    """Fetch what is missing of these tables into `shared`. `cache`: weights that may have some of their own, or None."""
    from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
    import threading
    from . import adaln_assets as assets, network, provision
    from .monitoring import save, load_ledger
    stop = threading.Event()
    def check():
        if stop.is_set():
            raise RuntimeError('Sampling cache download stopped')
        if interrupted:
            interrupted()
    ledger = root / 'verified-models.json'
    stamps = load_ledger(ledger)
    missing, recorded = [], len(stamps)
    for table in selected:
        for row in table['files']:
            check()
            # The engine verifies a cache's own receipt and content before use. One that cannot be read counts as none.
            local, published = cache and assets.asset_path(cache, row['file']), dict(bytes=row['bytes'], sha256=row['sha256'])
            if local and local.is_file() and assets.receipt(local.with_suffix('.json')):
                continue
            path = assets.asset_path(shared, row['file'])
            if provision.verified(path, row, stamps):
                if assets.receipt(path.with_suffix('.json')) != published:
                    save(path.with_suffix('.json'), published)
                continue
            if path.exists():
                # A damaged or superseded copy must not block every request.
                network.retain_partial(path, 'set-aside')
                if path.with_suffix('.json').exists():
                    network.retain_partial(path.with_suffix('.json'), 'set-aside')
            missing.append((table, row, path))
    if len(stamps) != recorded:
        save(ledger, stamps, durable=True)
    if not missing:
        return dict(seconds=0., downloaded_bytes=0)
    started = time.monotonic()
    total = sum(row['bytes'] for _, row, _ in missing)
    shared.mkdir(parents=True, exist_ok=True)
    free = disk_space.free_bytes(shared)
    if free < total + 256 * 2**20:
        raise ValueError(NO_ROOM % ((total + 256 * 2**20) / 2**20, free / 2**20, shared))
    lock = threading.Lock()
    done, speeds, shown = [0] * len(missing), [0.] * len(missing), [0.]
    def emit(stage='download', force=False):
        check()
        with lock:
            now = time.monotonic()
            if not force and now - shown[0] < .25:
                return
            shown[0] = now
            current = sum(done)
            progress(dict(phase='dependencies', stage=stage, label='Installing sampling cache',
                done=current, total=total, unit='bytes', bytes_per_second=sum(speeds),
                overall=dict(status='preparing', estimated=False, fraction=current/total, elapsed_seconds=0.)))
    # Sources ranked at setup, with the current download settings and fallback;
    # no new speed test before every request.
    networking = assets._download_plan(root)
    networking.update(quiet=True, resource_check=check)
    from .prepared_model import token
    secret = token(environ)
    headers = lambda source: ['Authorization: Bearer '+secret] if secret and source == 'official' else []
    def fetch(index, table, row, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        remote = table['download']
        spec = mirrored(remote, row)
        def moved(current, size, speed, **_):
            done[index], speeds[index] = current, speed or 0.
            emit()
        urls = network.model_urls(networking, spec, environ)
        for attempt in range(1 + RETRIES):
            try:
                network.download(urls, path, row['sha256'], moved,
                    network=networking, keep_going=network.REQUEST_WAITS, size=row['bytes'], category=network.model_family(spec), headers_for=headers,
                    keep_partial=True, stall_seconds=30, slow_seconds=15, low_speed_limit=64*1024)
                break
            except Exception as error:
                if _cancel_or_disk(error):
                    raise
                if attempt == RETRIES:
                    raise _DownloadFailure(error) from error
                # Every source failed this round: once more, the next source first, from what was already received.
                check()
                urls = urls[1:] + urls[:1]
        # network.download already verified the SHA-256.
        assets.check_table(path, row, table['identity'], verify_hash=False)
        save(path.with_suffix('.json'), dict(bytes=row['bytes'], sha256=row['sha256']))
        with lock:
            done[index], speeds[index] = row['bytes'], 0.
            stamps[str(path)] = provision.file_identity(path, row)
            save(ledger, stamps, durable=True)
        emit(force=True)
    emit(force=True)
    # Each table is fifty small files; several transfers hide per-file latency.
    failure = None
    with ThreadPoolExecutor(max_workers=min(WORKERS, len(missing)), thread_name_prefix='sampling-cache') as pool:
        futures = [pool.submit(fetch, index, *item) for index, item in enumerate(missing)]
        # A cancel reaches one worker (ComfyUI clears its flag once raised): stop
        # the rest at once instead of waiting for earlier transfers to finish.
        completed, _ = wait(futures, return_when=FIRST_EXCEPTION)
        failed = next((future for future in futures if future in completed and future.exception()), None)
        if failed is not None:
            stop.set()
            for future in futures:
                future.cancel()
            failure = failed.exception()
    if failure is not None:
        failure.bytes = total
        raise failure
    return dict(seconds=time.monotonic() - started, downloaded_bytes=total)

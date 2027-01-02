"""Advisory capabilities route: bounded history IO and a CPU background cache."""
import asyncio
from collections import OrderedDict
from concurrent.futures import Future
import hashlib
import json
import logging
from pathlib import Path
import platform
import re
import threading
import time

from . import __version__
from .capabilities import (UNAVAILABLE, build, content_revision, normalize_references,
                           reference_parameters, sizes_for)
from .effort_forecast import local_records, same_device
from .geometry import LONGEST_SIDE
from .media_request import TASKS

COMPUTING = {'version': 1, 'status': 'computing', 'retry_after_seconds': 1}
DEFAULT_QUERY = ('16:9', None, 't2va', False, None)
LONGEST_WAIT_SECONDS = None  # Product decision pending; no time cutoff today.


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()[:12]


def _machine_context():
    from .background_compile import compile_owed
    from .comfy_bridge import installation
    root, machine = installation(standing=True)
    machine = dict(machine)
    device = machine.get('device_identity') if machine.get('device_backend') == 'mps' else machine.get('gpu_uuid')
    # Older machine.json stores totals only in its setup plan. Match the saved
    # device before using that snapshot, just as start_context does for ETA.
    observed = {}
    if machine.get('setup_run'):
        try:
            with (Path(machine['setup_run']) / 'plan.json').open('rb') as stream:
                raw = stream.read(1024 * 1024 + 1)
            if len(raw) <= 1024 * 1024:
                found = json.loads(raw).get('inventory', {}).get('hardware', {})
                if same_device(found, device):
                    observed = {k: found[k] for k in ('gpu_name', 'capability', 'ram_total', 'vram_total',
                                                     'system', 'metal_recommended_working_set_bytes') if k in found}
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    if isinstance(machine.get('hardware'), dict):
        observed.update(machine['hardware'])
    machine['hardware'] = observed
    from .accel_use import own_in_use
    from .chosen_model import is_own, usual_runs
    machine['other_weights'] = is_own(machine)
    usual = usual_runs(machine)
    if usual and not own_in_use(root):        # what every time of a request that names no model goes by (capabilities._admit)
        machine['usual'] = usual
    # Receipt read only: tells the page the first run still compiles.
    machine['compile_owed'] = compile_owed(root)
    try:
        # Read only as well: whether the first Fast request still prepares the adapter (fast_mode.setup_owed).
        from .fast_tier import setup_owed
        machine['fast_setup_owed'] = setup_owed(machine.get('cache'))
    except Exception:
        logging.debug('[FreeVideo] The Fast level preparation could not be read for the capability grid.', exc_info=True)
    if machine.get('device_backend') != 'mps' and not str(machine.get('prepared_format', 'int8')).startswith('int8'):
        # An FP8 installation: whether the launcher offers the int8 model, and its download (the Fast level needs it).
        try:
            from .model_upgrade import offer
            offered = offer(root)
            machine['model_switch'] = {k: offered.get(k) for k in ('status', 'purpose', 'download_bytes', 'fast_bytes') if k != 'fast_bytes' or offered.get(k)}
        except Exception:
            logging.debug('[FreeVideo] The model switch could not be read for the capability grid.', exc_info=True)
    return machine


def _context(output_directory):
    machine = _machine_context()
    device = machine.get('device_identity') if machine.get('device_backend') == 'mps' else machine.get('gpu_uuid')
    # Do not inherit the sampling-estimate route's 15-second history cache:
    # reopening the grid after a generation must notice the new timing record.
    rows = local_records(output_directory, device, system=machine.get('system'), stage_details=True, refresh=True)
    return machine, rows


def mac_fast_grid():
    """What a Mac's page gets from the capabilities route: no grid (status stays unavailable, so the length,
    size and estimate readers keep their own Mac behavior), only whether the fastest mode is listed and why not,
    marked fast_only. A machine that cannot be read gets the plain unavailable answer."""
    from .capabilities import _fast_mode_listing, _machine
    try:
        context = _machine_context()
        # This route asks only on Apple silicon: an installation whose setup run (and its plan's system) is gone is
        # still a Mac.
        if not context.get('system') and not (context.get('hardware') or {}).get('system'):
            context['system'] = 'Darwin'
        machine = _machine(context)
    except Exception:
        logging.debug('[FreeVideo] The fastest mode listing could not be read on this Mac.', exc_info=True)
        machine = None
    if machine is None or not machine['mac']:
        return dict(UNAVAILABLE)
    return dict(UNAVAILABLE, fast_only=True, machine=dict(system=machine['system']),
                fast_mode=_fast_mode_listing(machine))


def _apple_silicon():
    return platform.system() == 'Darwin' and platform.machine().lower() in ('arm64', 'aarch64')


class CapabilityCache:
    """One builder per server, at most 32 query variants, no foreground builds."""
    def __init__(self, output_directory, server=None):
        self.output_directory = output_directory
        self.server = server
        self.lock = threading.Condition()
        self.entries = OrderedDict([(DEFAULT_QUERY, dict(COMPUTING))])
        self.pending = OrderedDict()
        self.snapshot = None
        self.exact = {}     # query -> (its answer, what build said of the times in it), for with_loads
        self.signature = None
        self.generation = 0
        self.initialized = False
        self.failed = False
        self.logged = False
        self.check_task = None
        self.checked_at = 0.
        self.refresh_requested = True
        self.refresh_done = Future()
        self.active_refresh = None
        threading.Thread(target=self._work, name='freevideo-capabilities', daemon=True).start()

    def _log_once(self):
        with self.lock:
            if self.logged:
                return
            self.logged = True
        # Exception messages can contain installation/report paths. Keep this
        # advisory failure private and never let it interfere with generation.
        logging.warning('FreeVideo capabilities are unavailable; background estimation failed.')

    def refresh(self):
        """History/saved snapshot IO only; called in a thread, never the loop."""
        try:
            machine, records = _context(self.output_directory)
            # Count/time alone misses old records lacking chronology, or a
            # replaced record at the same count: hash the allowlisted timings.
            signature = _hash((machine, records, __version__))
            with self.lock:
                if signature != self.signature or self.failed:
                    self.signature = signature
                    self.snapshot = (machine, records)
                    self.generation += 1
                    self.failed = False
                    mac = machine.get('device_backend') == 'mps' or (machine.get('device_identity') or {}).get('backend') == 'mps'
                    for key in self.entries:
                        if mac:
                            self.entries[key] = dict(UNAVAILABLE)
                        elif self.entries[key]['status'] != 'ready':
                            self.entries[key] = dict(COMPUTING)
                        if not mac:
                            self.pending[key] = None
                    if mac:
                        self.pending.clear()
                    self.lock.notify()
        except Exception:
            self._log_once()
            with self.lock:
                self.failed = True
                self.generation += 1
                self.pending.clear()
                for key in self.entries:
                    if self.entries[key]['status'] != 'ready':
                        self.entries[key] = dict(UNAVAILABLE)
        finally:
            with self.lock:
                self.initialized = True

    def _request_refresh(self, *, join_active=False):
        with self.lock:
            if join_active and self.active_refresh is not None:
                return self.active_refresh
            if not self.refresh_requested:
                self.refresh_requested = True
                self.refresh_done = Future()
            self.lock.notify()
            return self.refresh_done

    def changed(self):
        """Best-effort wakeup from generation; IO/builds stay on the worker.

        Calls coalesce into one pending read. A change during a read requests
        one more read so a report written mid-snapshot cannot be missed.
        """
        try:
            self._request_refresh()
        except Exception:
            pass

    def _notify(self, key, result):
        aspect, size, task, adapters, references = key
        try:
            if self.server is not None:
                # ComfyUI's send_sync schedules delivery on its event loop,
                # exactly as comfy_progress.publish does from worker threads.
                self.server.send_sync('freevideo_capabilities', dict(
                    version=1, revision=result['revision'], aspect=aspect,
                    width=size[0] if size else None, height=size[1] if size else None,
                    task=task, adapters=adapters, references=reference_parameters(references)))
        except Exception:
            pass

    def _work(self):
        while True:
            with self.lock:
                while not self.pending and not self.refresh_requested:
                    self.lock.wait()
                if self.refresh_requested:
                    self.refresh_requested = False
                    done = self.active_refresh = self.refresh_done
                else:
                    done = None
                if done is not None:
                    key = None
                else:
                    # The key asked last first (pending follows the entries' order, the one asked last at the end): after
                    # a restart the page's own size is ready before the size-less grid seeded for the agent and command
                    # line (DEFAULT_QUERY, about 5x the work: 1.5 s against 0.3 s on an RTX PRO 6000 host, 12-18), and
                    # while a size is changed, the size now shown before the ones passed on the way.
                    key, _ = self.pending.popitem(last=True)
                    generation = self.generation
                    machine, records = self.snapshot
            if done is not None:
                self.refresh()
                with self.lock:
                    self.active_refresh = None
                done.set_result(None)
                continue
            try:
                aspect, size, task, adapters, references = key
                exact = {}
                result = build(machine, records, aspect=aspect, size=size, task=task, without=exact,
                               adapters=adapters, version=__version__,
                               references=reference_parameters(references),
                               longest_wait_seconds=LONGEST_WAIT_SECONDS)
                if result['status'] == 'ready':
                    result = dict(result, revision=content_revision(result))
                built = True
            except Exception:
                self._log_once()
                result = dict(UNAVAILABLE)
                built = False
            notify = False
            with self.lock:
                if key in self.entries and generation == self.generation:
                    previous = self.entries[key]
                    if built or previous['status'] != 'ready':
                        self.entries[key] = result
                        self.exact[key] = result, exact if built else {}
                        notify = (previous['status'] == result['status'] == 'ready'
                                  and previous['revision'] != result['revision'])
            if notify:
                self._notify(key, result)

    async def check(self):
        # Await a worker snapshot for at most 50 ms; no IO on the event loop.
        # shield prevents timeout from cancelling the shared completion.
        if not self.initialized:
            return
        if self.check_task is None or self.check_task.done():
            if time.monotonic() - self.checked_at < 1:
                return
            self.checked_at = time.monotonic()
            done = self._request_refresh(join_active=True)
            async def wait_snapshot():
                await asyncio.shield(asyncio.wrap_future(done))
            self.check_task = asyncio.create_task(wait_snapshot())
        try:
            await asyncio.wait_for(asyncio.shield(self.check_task), timeout=.05)
        except asyncio.TimeoutError:
            pass

    def get(self, key):
        with self.lock:
            if self.snapshot is not None:
                machine = self.snapshot[0]
                if machine.get('device_backend') == 'mps' or (machine.get('device_identity') or {}).get('backend') == 'mps':
                    return dict(UNAVAILABLE)
            if key not in self.entries:
                if len(self.entries) == 32:
                    old, _ = self.entries.popitem(last=False)
                    self.pending.pop(old, None)
                    self.exact.pop(old, None)
                self.entries[key] = dict(UNAVAILABLE if self.failed else COMPUTING)
                if self.initialized and not self.failed:
                    self.pending[key] = None
                    self.lock.notify()
            self.entries.move_to_end(key)
            return self.entries[key]


# What the creation page sends when Generate went on without the longest single run; nothing else is kept.
ASSUMED_INPUTS = (('width', 1, 16384), ('height', 1, 16384), ('requested_seconds', 0, 86400),
                  ('waited_seconds', 0, 600), ('jobs', 1, 1000))


def _assumed_row(value):
    from .chain_plan import single_seconds
    row = {}
    for name, least, most in ASSUMED_INPUTS:
        number = value[name]
        if type(number) not in (int, float) or not least <= number <= most:
            raise ValueError(name)
        row[name] = number
    return dict(row, at=round(time.time()), timed_out=True, assumed_single_seconds=single_seconds(None))


def _keep_assumed(row):
    """The same record as the Agent's, which the diagnostic report reads; it never fails a request."""
    try:
        from .agent.length import record_assumed
        from .comfy_bridge import installation_root
        record_assumed(installation_root(), row)
    except Exception:
        pass


def _query(query):
    aspect = query.get('aspect', '16:9')
    size = None
    if 'width' in query or 'height' in query:
        if 'width' not in query or 'height' not in query:
            raise ValueError('Specify both width and height.')
        size = (int(query['width']), int(query['height']))
    task = query.get('task', 't2va')
    if task not in TASKS or query.get('adapters', '0') not in ('0', '1'):
        raise ValueError('Unsupported task or adapters flag.')
    sizes_for(aspect, size)
    references = None
    if 'references' in query:
        raw = query['references']
        if len(raw) > 16384:
            raise ValueError('Reference metadata is too large.')
        references = json.loads(raw)
        if references is None:
            raise ValueError('Use a reference metadata list.')
    for forbidden in ('reference_video_tokens', 'reference_audio_tokens', 'reference_rows'):
        if forbidden in query:
            raise ValueError('Send material metadata, not row counts.')
    return aspect, size, task, query.get('adapters') == '1', normalize_references(task, references)


def _usage_query(query):
    """Same canvas/material fields as capabilities, plus this request's duration/profile."""
    from .geometry import geometry
    from .tiers import TIERS, step_cache_known
    kind = query.get('kind', 'video')
    if kind not in ('video', 'image'):
        raise ValueError('Unsupported generation kind.')
    if kind == 'image':
        width, height = int(query.get('width', 1024)), int(query.get('height', 1024))
        if width < 256 or height < 256:
            raise ValueError('Use image dimensions of at least 256.')
        # The estimate is for what would be made: a size past Qwen-Image's area is made smaller.
        from .image_gen.image_model import QWEN, within_most
        from .image_gen.service import MAX_IMAGES
        count = int(query.get('image_references', '0'))
        if not 0 <= count <= MAX_IMAGES:
            raise ValueError(f'Use at most {MAX_IMAGES} image references.')
        width, height = within_most(QWEN, width, height, count > 0)
        # Image preflight normalizes each reference to 1024**2 pixels.
        return dict(kind=kind, width=width, height=height, reference_pixels=count * 1024**2)
    _, size, task, _, references = _query(query)
    width, height = size or (1344, 768)
    tier = query.get('tier', 'light')
    if tier not in (*TIERS, 'custom'):
        raise ValueError('Unsupported tier.')
    defaults = TIERS.get(tier, TIERS['light'])
    flag = query.get('two_pass', '1' if defaults['two_pass'] else '0')
    if flag not in ('0', '1'):
        raise ValueError('Use a boolean two_pass flag.')
    steps, refine = int(query.get('base_steps', defaults['steps'])), int(query.get('refine_steps', 3))
    cache = query.get('step_cache', defaults['step_cache'])
    cache = None if cache in (None, 'none', '') else cache
    upscale = float(query.get('upscale_factor', defaults['upscale']))
    if steps < 1 or not 0 <= refine <= 31 or not step_cache_known(cache) or upscale not in (1.2, 1.5, 2):
        raise ValueError('Unsupported sampling profile.')
    if 'frames' in query and 'seconds' in query:
        raise ValueError('Specify frames or seconds, not both.')
    shape = geometry(width, height, frames=int(query['frames'])) if 'frames' in query else geometry(
        width, height, seconds=float(query.get('seconds', 10.125)))
    return dict(kind=kind, width=width, height=height, frames=shape['frames'], steps=steps,
                two_pass=flag == '1', task=task, refine=refine, references=reference_parameters(references),
                step_cache=cache, upscale=upscale, **({'any_first': True} if query.get('any_first') == '1' else {}))


def _other_usage(params, failure=False):
    from . import other_usage
    try:
        machine = _machine_context()
        usage = other_usage.read(machine)
        return other_usage.notice(other_usage.net(usage, machine)) if failure else other_usage.for_request(machine, usage, **params)
    except Exception:
        return None


# The card and its whole-video correction, kept briefly per output folder: a menu asks once per size and length, and
# reading the local records (local_records with refresh) stats every saved request. The upscale times file itself is
# read on every question (a few milliseconds), so a finished upscale corrects the next answer at once.
UPSCALE_CONTEXT_SECONDS = 15.
_upscale_contexts = {}
_upscale_context_lock = threading.Lock()
# One reading per output folder at a time: the menus of a page ask together, and the rest wait for that one answer
# rather than each reading the same records again.
_upscale_readings = {}


def _upscale_context(output_directory, clock=None):
    clock = clock or time.monotonic
    key = str(output_directory)
    with _upscale_context_lock:
        kept = _upscale_contexts.get(key)
        if kept and clock() - kept[0] < UPSCALE_CONTEXT_SECONDS:
            return kept[1]
        reading = _upscale_readings.setdefault(key, threading.Lock())
    with reading:
        with _upscale_context_lock:
            kept = _upscale_contexts.get(key)
            if kept and clock() - kept[0] < UPSCALE_CONTEXT_SECONDS:
                return kept[1]
        return _read_upscale_context(output_directory, key, clock)


def _read_upscale_context(output_directory, key, clock):
    from .capabilities import _calibration, _forecast_hardware, _machine
    context, records = _context(output_directory)
    machine = _machine(context)
    value = None
    if machine is not None:
        hardware = _forecast_hardware(machine)
        calibration = None
        try:
            from .stage_estimate import _params
            calibration = _calibration(machine, hardware, records, _params(None), __version__)
        except (LookupError, TypeError, ValueError, ArithmeticError):
            pass
        value = (hardware, calibration['ratio'] if calibration else None)
    with _upscale_context_lock:
        _upscale_contexts[key] = (clock(), value)
        while len(_upscale_contexts) > 8:
            oldest = next(iter(_upscale_contexts))
            _upscale_contexts.pop(oldest)
            _upscale_readings.pop(oldest, None)
    return value


def upscale_estimates(output_directory, width, height, frames, detailed_frames=None):
    """The upscale menu's times for a finished width x height video of `frames` frames (upscale_estimate): seconds or
    None for each row (fast, detailed, 4k), and the sizes they make. `detailed_frames`: the detailed step's length on its
    24 fps clock, for a source at another rate. Nothing here starts a GPU process."""
    from . import frame_upscale, upscale_estimate, work_upscale
    from .comfy_bridge import installation_root
    sizes = {'fast': frame_upscale.fast_size(width, height), 'detailed': work_upscale.size(width, height),
             '4k': frame_upscale.size(width, height)}
    found = _upscale_context(output_directory)
    if found is None:
        return dict(seconds={kind: None for kind in sizes}, sizes=sizes)
    hardware, ratio = found
    seconds = upscale_estimate.estimates(hardware, installation_root(), (width, height), frames, sizes=sizes,
                                         generation_ratio=ratio, detailed_frames=detailed_frames)
    return dict(seconds=seconds, sizes=sizes)


def loads_due():
    """{model: seconds its last load took here} of the video models that are not the one the next video finds in memory; {} where that
    is not known: this service made no video yet, or something else waits for its turn before that video."""
    from . import host
    from .accel_record import loads
    from .comfy_bridge import installation_root, loaded_model
    loaded = loaded_model()
    if loaded is None:
        return {}
    server = host.server(load=False)
    queue, jobs = getattr(server, 'prompt_queue', None), getattr(server, '_freevideo_agent', None)
    if queue is not None and queue.get_current_queue()[1] or jobs is not None and any(row['status'] in ('waiting', 'queued') for row in jobs.rows()):
        return {}
    return {model: seconds for model, seconds in loads(installation_root()).items() if model != loaded}


def with_loads(cache, key, result):
    """The grid's answer (cache.get(key)), for the page that shows its times, with `switch_seconds` beside the times of each level
    whose video model has to be loaded in place of the one in memory (capabilities.switch_seconds); the very same answer where
    none has."""
    try:
        due = loads_due() if result.get('status') == 'ready' else {}
        if not due:
            return result
        with cache.lock:
            snapshot, (of, exact) = cache.snapshot, cache.exact.get(key, (None, {}))
        if of is not result:            # another answer has taken its place since
            return result
        from .accel_use import model_for
        from .capabilities import switch_seconds
        from .comfy_bridge import installation_root
        root, longer = installation_root(), {}
        for name, row in dict(result['tiers'], fast=result['fast_mode']).items():
            if name not in exact:
                continue
            model = model_for(root, snapshot[0], dict(base_steps=row['steps'], two_pass=row['two_pass'], step_cache=row['step_cache'],
                                                      upscale_factor=row['upscale'], fast_mode='fast2' if name == 'fast' else None))
            if model in due:
                longer[name] = dict(switch_seconds=switch_seconds(exact[name], due[model]))
        return dict(result, tiers={name: dict(row, **longer.get(name, {})) for name, row in result['tiers'].items()},
                    fast_mode=dict(result['fast_mode'], **longer.get('fast', {}))) if longer else result
    except Exception:
        logging.debug('[FreeVideo] Whether another model has to be loaded could not be read.', exc_info=True)
        return result


def load_for(snapshot, query):
    """{load: seconds} for a request with steps of the panel's own whose video model has to be loaded in place of the one in memory,
    else {} (custom_estimate)."""
    try:
        due = loads_due() if snapshot else {}
        if not due:
            return {}
        from .accel_use import model_for
        from .comfy_bridge import installation_root
        model = model_for(installation_root(), snapshot[0], dict(base_steps=query['steps'], two_pass=query['two_pass'], step_cache=query['step_cache'],
                                                                 upscale_factor=query['upscale'], refine_steps=query['refine_steps']), levels_too=True)
        return dict(load=due[model]) if model in due else {}
    except Exception:
        logging.debug('[FreeVideo] Whether another model has to be loaded could not be read.', exc_info=True)
        return {}


def custom_estimate(snapshot, query):
    """The time of a text-to-video request with a step count of the panel's own (the advanced options), as the planner
    times Generate's key (capabilities.request_seconds): None until the grid's inputs are read, or where it does not fit.
    A two-pass level's steps are distilled ones, so another count is not the level's time scaled: it is planned again."""
    from .capabilities import request_seconds
    from .geometry import geometry
    if snapshot is None:
        return None
    machine, records = snapshot
    frames = geometry(seconds=query['seconds'])['frames']
    seconds = request_seconds(machine, records, width=query['width'], height=query['height'], frames=frames,
                              steps=query['steps'], two_pass=query['two_pass'], adapters=query['adapters'],
                              step_cache=query['step_cache'], upscale=query['upscale'], version=__version__,
                              refine_steps=query.get('refine_steps', 3), any_first=query.get('any_first', False),
                              **{key: query[key] for key in ('made_for', 'lora', 'load') if key in query})
    return max(1, int(seconds + .5)) if seconds is not None and seconds > 0 else None


def _custom_query(query):
    """The custom request's numbers, each checked; ValueError names the first one that is wrong."""
    from .tiers import step_cache_known
    from .two_pass import SCALES

    def whole(name, low, high):
        text = str(query.get(name) or '').strip()
        if not re.fullmatch(r'[0-9]{1,5}', text) or not low <= int(text) <= high:
            raise ValueError('Use a whole number from %d to %d for %s.' % (low, high, name))
        return int(text)
    flags = {}
    for name in ('two_pass', 'adapters', 'any_first'):      # any_first: a level a person made, whose counts are all made as they are
        value = query.get(name, '0')
        if value not in ('0', '1'):
            raise ValueError('Use 0 or 1 for %s.' % name)
        flags[name] = value == '1'
    if not flags['any_first']:
        del flags['any_first']
    cache = query.get('step_cache') or None
    if not step_cache_known(cache):
        raise ValueError('Unknown step cache.')
    upscale = query.get('upscale', '2')
    scales = {'%g' % value: value for value in SCALES}
    if upscale not in scales:
        raise ValueError('Use %s for upscale.' % ', '.join(scales))
    # A length may have a fraction (a length typed in, or a source's own): up to three decimals, more than 0 s.
    text = str(query.get('seconds') or '').strip()
    if not re.fullmatch(r'[0-9]{1,5}(\.[0-9]{1,3})?', text) or not 0 < float(text) <= 86400:
        raise ValueError('Use a number of seconds above 0 and up to 86400 for seconds.')
    return dict(width=whole('width', 64, LONGEST_SIDE), height=whole('height', 64, LONGEST_SIDE), seconds=float(text),
                steps=whole('steps', 1, 99999), step_cache=cache, upscale=scales[upscale],
                refine_steps=whole('refine_steps', 1, 31) if query.get('refine_steps') else 3, **flags)


UPSCALE_QUERY_LIMITS = (('width', 16384), ('height', 16384), ('frames', 24 * 86400))


def _upscale_query(query):
    """(width, height, frames) from the query; otherwise one sentence naming each value that is missing or wrong."""
    values, missing, not_whole, too_large = [], [], [], []
    for name, limit in UPSCALE_QUERY_LIMITS:
        text = str(query.get(name) or '').strip()
        if not text:
            missing.append(name)
        elif not re.fullmatch(r'[0-9]+', text) or not text.strip('0'):
            not_whole.append(name)
        # Only the digits after leading zeros are converted, and only when no longer than the limit: past 4300 digits
        # (leading zeros count) int() raises Python's own message.
        elif len(text.lstrip('0')) > len(str(limit)) or int(text.lstrip('0')) > limit:
            too_large.append('%s above %d' % (name, limit))
        else:
            values.append(int(text.lstrip('0')))
    problems = [label + ': ' + ', '.join(names) for label, names in
                (('missing', missing), ('not a whole number above 0', not_whole), ('too large', too_large)) if names]
    if problems:
        raise ValueError('width, height and frames must be whole numbers above 0 (%s)' % '; '.join(problems))
    return tuple(values)


def register():
    from aiohttp import web
    from . import host
    folder_paths = host.folders()
    server = host.server()
    if server is None or getattr(server, '_freevideo_capabilities', False):
        return
    mac = _apple_silicon()
    cache = None if mac else CapabilityCache(folder_paths.get_output_directory(), server)
    server._freevideo_capabilities = cache if cache is not None else True

    @server.routes.get('/freevideo/other-usage')
    async def other_usage(request):
        result = None
        if not mac:
            try:
                params = _usage_query(request.query)
            except (ValueError, TypeError, OverflowError, RecursionError) as error:
                raise web.HTTPBadRequest(text=str(error)) from error
            result = await asyncio.to_thread(_other_usage, params, request.query.get('failure') == '1')
        return web.json_response(dict(status='ok', notice=result), headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/upscale-estimate')
    async def upscale_estimate(request):
        try:
            width, height, frames = _upscale_query(request.query)
            detailed = request.query.get('detailed_frames')
            detailed = None if detailed is None else _upscale_query(dict(request.query, frames=detailed))[2]
        except (ValueError, TypeError, OverflowError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        try:
            result = await asyncio.to_thread(upscale_estimates, folder_paths.get_output_directory(), width, height, frames, detailed)
        except Exception:
            logging.debug('[FreeVideo] Upscale times could not be estimated.', exc_info=True)
            result = dict(seconds=dict(fast=None, detailed=None, **{'4k': None}), sizes=None)
        return web.json_response(result, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/capabilities/estimate')
    async def custom(request):
        try:
            query = _custom_query(request.query)
        except (ValueError, TypeError, OverflowError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        seconds = None
        if cache is not None:
            with cache.lock:
                snapshot = cache.snapshot
            try:
                from .accel_use import model_in_use
                from .comfy_bridge import installation_root
                own = None if query.get('any_first') else await asyncio.to_thread(model_in_use, installation_root(), dict(base_steps=query['steps'],
                    two_pass=query['two_pass'], step_cache=query['step_cache'], upscale_factor=query['upscale'],
                    refine_steps=query['refine_steps']))
                if own:     # made with that model: planned with its steps, timed by its own runs
                    query.update(made_for=own['made_for'], lora=own['lora'] or own['request']['model'])     # without a LoRA: no run is found for the name
                query.update(await asyncio.to_thread(load_for, snapshot, query))
                seconds = await asyncio.to_thread(custom_estimate, snapshot, query)
            except Exception:
                logging.debug('[FreeVideo] A custom step count could not be timed.', exc_info=True)
        return web.json_response(dict(seconds=seconds), headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/capabilities/assumed')
    async def assumed(request):
        try:
            row = _assumed_row(await request.json())
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as error:
            raise web.HTTPBadRequest(text='Expected numbers.') from error
        await asyncio.to_thread(_keep_assumed, row)
        return web.json_response(dict(status='ok'))

    async def with_set(result):
        """The set in use on the launcher's acceleration page goes with every answer: Create and the cards list it as a level."""
        from . import accel_use, comfy_bridge
        from .continuation import every_level
        return dict(result, **await asyncio.to_thread(accel_use.in_grid, comfy_bridge.installation_root),
                    # Whether a video that goes on from another may be made at the levels of one pass.
                    **({'extend_every_level': True} if every_level() else {}))

    @server.routes.get('/freevideo/capabilities')
    async def capabilities(request):
        if mac:
            return web.json_response(await with_set(await asyncio.to_thread(mac_fast_grid)), headers={'Cache-Control': 'no-store'})
        try:
            key = _query(request.query)
        except (ValueError, TypeError, OverflowError, RecursionError) as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        try:
            await cache.check()
            result = await asyncio.to_thread(with_loads, cache, key, cache.get(key))
        except Exception:
            cache._log_once()
            result = dict(UNAVAILABLE)
        return web.json_response(await with_set(result), headers={'Cache-Control': 'no-store'})


def changed():
    """Notify only an already registered route, without affecting generation."""
    try:
        from . import host
        server = host.server(load=False)
        cache = getattr(server, '_freevideo_capabilities', None)
        if isinstance(cache, CapabilityCache):
            cache.changed()
    except Exception:
        pass

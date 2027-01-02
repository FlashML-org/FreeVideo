"""ComfyUI orchestration without importing Torch or a model into its process.

The installed engine owns resource policy, input caches, retries and history.
This bridge only retains a request, supervises that CLI and forwards progress.
"""
import functools
import json
import logging
import math
import contextlib
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid
from collections import deque

from .long_paths import io_path, resolved, plain, plain_data, plain_errors
from . import processes
from .base_model import none_installed
from .geometry import geometry
from .input_error import InputError
from .comfy_environment import isolated_environment
from .monitoring import save
from .request_paths import on_network
from . import interrupted_runs
from . import report_later
from . import macos_resume, stopped_run as stopped_text

# A request's process writes its report last. Once that says the video is made it only has to exit; one that does not is
# ended after this long, for until then the video is in the library while its task says 99%.
MADE_GRACE_SECONDS = 30.


class MadeWatch:
    """Whether the process started now has written that its video is made, and for how long it runs on since."""

    def __init__(self, output, clock=time.monotonic):
        self.path, self.clock, self.since = output.with_suffix('.request.json'), clock, None
        self.stamp = self._stamp()       # one left by a run before this one says nothing of it

    def _stamp(self):
        try:
            found = self.path.stat()
        except OSError:
            return None
        return found.st_mtime_ns, found.st_size

    def overdue(self):
        """Seconds since it was made, once that is longer than an exit takes; None before."""
        if self.since is None:
            stamp = self._stamp()
            if stamp is None or stamp == self.stamp:
                return None
            try:
                made = json.loads(self.path.read_text(encoding='utf-8')).get('success') is True
            except (OSError, ValueError, AttributeError):
                return None              # half written: read again at the next look
            self.stamp = stamp
            if made:
                self.since = self.clock()
            return None
        waited = self.clock() - self.since
        return waited if waited >= MADE_GRACE_SECONDS else None


# Longer than the longest yield window of a speculative placement (idle_encoder.KEPT_YIELD_SECONDS when the
# worker keeps video models, plus its join slack), so a warm-up of the previous request on the same device
# releases the lease before the wait runs out.
DEVICE_LEASE_WAIT_SECONDS = 30.
# For tests and the bit-for-bit gates only, never set in the product: with FREEVIDEO_KEEP_DECODED=1 a saved video keeps
# the frames and audio it was encoded from (video.artifacts/rgb.npy, audio.npy), so two runs of one request can be
# compared before the lossy encoding, and what it was sampled from (latents.pt, conditioning.pt).
KEEP_DECODED = 'FREEVIDEO_KEEP_DECODED'


@contextlib.contextmanager
def _device_generation_lease(environment):
    """An executor of a multi-GPU pool holds its own device's lease, not the shared installation lock.

    The child inherits the device lease; hosts without a pool leave the environment alone and
    the child takes the installation lock itself, as before.
    """
    from .comfy_environment import executor_device
    uuid = executor_device(environment)
    if not uuid:
        yield ()
        return
    from types import SimpleNamespace
    from .gpu_pool import child_lease_environment, generation_lease
    from .locking import LOCK_ENV
    device = SimpleNamespace(uuid=uuid)
    with generation_lease(device, wait_seconds=DEVICE_LEASE_WAIT_SECONDS) as descriptor:
        os.set_inheritable(descriptor, True)
        environment.update(child_lease_environment(device), **{LOCK_ENV: str(descriptor)})
        try:
            yield (descriptor,)
        finally:
            environment.pop(LOCK_ENV, None)


def _timing_seconds(value):
    """Read a finite positive forecast value without inventing a duration."""
    if isinstance(value, dict):
        value = value.get('estimate')
    return value if type(value) in (int, float) and math.isfinite(value) and value > 0 else None


def progress_history_forecast(root, machine, canvas):
    """Approximate UI timing from recent complete videos on this device.

    Placement can change with free memory, so these durations only seed the
    waiting animation. They never feed the resource policy or capacity checks;
    the current request's layer/step timings replace the sampling estimate.
    Read the existing history without creating or migrating a database.
    """
    import platform
    import sqlite3
    from contextlib import closing
    from statistics import median
    from .compatibility import _read_uri
    path = Path(root) / 'resource-history.sqlite3'
    if not machine.get('gpu_uuid') or not path.is_file():
        return {}
    try:
        # SQLite's transaction context commits/rolls back but does not close.
        # Close this read-only handle immediately, including on query failure.
        with closing(sqlite3.connect(_read_uri(path), uri=True, timeout=.1)) as db:
            rows = db.execute("SELECT identity_json,geometry_json,observation_json FROM attempts "
                              "WHERE state='success' AND observation_json IS NOT NULL "
                              "ORDER BY started DESC LIMIT 64").fetchall()
        samples = []
        from .two_pass import same_strategy
        for raw_identity, raw_canvas, raw_observation in rows:
            identity, shape, observation = map(json.loads, (raw_identity, raw_canvas, raw_observation))
            if not all(isinstance(value, dict) for value in (identity, shape, observation)):
                continue
            gpu = identity.get('gpu', {})
            gpu_uuid = gpu.get('uuid') if isinstance(gpu, dict) else None
            if ((gpu_uuid or identity.get('gpu_uuid')) != machine['gpu_uuid']
                    or identity.get('system') != platform.system()
                    or any(shape.get(key) != canvas.get(key) for key in ('width', 'height', 'frames'))
                    or not same_strategy(shape, canvas)
                    or observation.get('validated') is not True or observation.get('full_request') is not True):
                continue
            stages = observation.get('stage_seconds')
            if (isinstance(stages, dict)
                    and all(_timing_seconds(stages.get(key)) is not None
                            for key in ('load_seconds', 'sample_seconds', 'decode_save_seconds'))):
                samples.append(stages)
            if len(samples) == 3:
                break
        return {'stages': {key: median(row[key] for row in samples)
                          for key in ('load_seconds', 'sample_seconds', 'decode_save_seconds')}} if samples else {}
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return {}  # A progress estimate cannot prevent generation.


class _SafeProgress:
    """Any failure of the estimate falls back to plain progress messages."""
    def __init__(self, inner):
        self.inner = inner

    def _call(self, name, *args, **kwargs):
        try:
            return getattr(self.inner, name)(*args, **kwargs)
        except Exception:
            self.inner = _PlainProgress()  # A progress estimate cannot prevent generation.
            return getattr(self.inner, name)(*args, **kwargs)

    def annotate(self, message, *, event=None):
        return self._call('annotate', message, event=event)

    def observe(self, event):
        return self._call('observe', event)

    def heartbeat(self):
        return self._call('heartbeat')

    def configure(self, **facts):
        return self._call('configure', **facts)

    def stood(self, seconds):
        return self._call('stood', seconds)


class _PlainProgress:
    """Pass engine messages through unchanged when no estimate can be built."""
    def annotate(self, message, *, event=None):
        return dict(message)

    def observe(self, event):
        pass

    def heartbeat(self):
        return None

    def configure(self, **facts):
        pass

    def stood(self, seconds):
        pass


def _engine_version():
    from . import __version__
    return __version__


# Names emitted by both decoders; forecast keys use the same suffixes.
WORK_LABELS = {'encoding': 'Encoding text and images', 'load': 'Preparing offloaded weight storage',
               'decode': 'Decoding the video'}
# Seconds of block loading before the blocks' pace says how long the load takes.
LOAD_RATE_MIN_SECONDS = 5.
LOAD_RATE_MIN_PART = 10
WORK_UNITS = ('bytes', 'layers', 'files', 'frames', 'chunks')
_DECODE_PARTS = {'Loading video VAE': 'vae_load', 'Decoding the video': 'video_decode',
                 'Loading and decoding audio': 'audio_load_decode', 'Saving MP4 and audio': 'encode'}


# The video model settings of the last generation that finished (generate: engine_settings), the settings known at
# its start (early_settings), its sampling plan and the name of its model; `making`: the model of the one being made.
_LAST_ENGINE = {}


def kept_engine_settings(fast_mode, loras, preview, upscale, model=(), attention=None, **per_video):
    """What a request asks of the video model that a kept one may have to be loaded again for (resident_models.engine_parts).

    Size, length and steps are given to a kept engine; the fastest mode's is built for its own. A named attention is
    given to it too, but not where the head is not cut in parts: there the model is loaded again."""
    asked = dict(fast=fast_mode, loras=loras, preview=bool(preview), upscale=bool(upscale),
                 **({'model': model} if model else {}), **({'attention': attention} if attention else {}))
    return json.dumps(dict(asked, **per_video) if fast_mode is not None else asked, sort_keys=True, default=str)


NOT_READ = object()   # configure(): the resident worker's decisions were not read for this call


def resident_after(rows):
    """The models the resident worker holds after its decisions since the last request (resident_process), read in
    their order: a release gives everything back, a kept worker holds what its decision names. None when they do not
    say: no decision, a worker kept without naming what it holds (a warm-up that loaded nothing, an older worker), or a
    trim (which may give the video model back). Not the union of every kept decision: a model kept, then released with
    the worker, is not in memory (a Fast video 12-18 counted so loaded its model again for 46 s)."""
    held = None
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        action = row.get('action')
        if action == 'released':
            held = set()
        elif action == 'kept':
            names = row.get('held')
            held = {name for name in names if isinstance(name, str)} if isinstance(names, list) else None
        elif action == 'trimmed':
            held = set() if held == set() else None
    return held


# encoder_held: the longest a video's start waits for the worker's answer; a later answer is not used.
ENCODER_HELD_WAIT = .5


def encoder_held(endpoint, wait=ENCODER_HELD_WAIT):
    """Whether the resident worker at ``endpoint`` holds the text encoder now (its status' models): True or False when
    it answers within ``wait`` seconds, None when there is no worker or it cannot say in time. A warm-up's own state
    says so only when it finished (encoder_prewarm 'ready'); one stopped by the video after placing the encoder, or an
    encoder kept from the last video, was not known before the encode had run (10 of 11 such runs, 12-18)."""
    if not endpoint:
        return None
    import threading
    answer = []

    def ask():
        try:
            from .resident_process import ENV, status
            answer.append(status({ENV: endpoint}))
        except Exception:
            pass
    thread = threading.Thread(target=ask, name='freevideo-progress-encoder', daemon=True)
    thread.start()
    thread.join(wait)
    held = answer[0] if answer else None
    models = held.get('models') if isinstance(held, dict) else None
    if not isinstance(models, list):
        return None
    return any(isinstance(row, dict) and row.get('role') == 'encoder' for row in models)


def _kept_so_far():
    """The models the resident worker holds since the last request (resident_after), read without taking its decisions
    (the request takes them just before the engine starts) and without waiting for a worker that is starting; None when
    there is no resident worker to ask or its decisions do not say."""
    try:
        from .resident_process import OWNER
        rows = OWNER.peek_decisions()
    except Exception:
        return None
    return resident_after(rows)


def kept_for(kept, settings, model):
    """What of the models the worker holds (resident_after) serves a video with these engine settings of this video model."""
    if kept is None or 'engine' not in kept or _LAST_ENGINE.get('settings') == settings:
        return kept
    # Another model's weights are in its place: it is loaded, and the other models stay as they are.
    if _LAST_ENGINE.get('model') not in (None, model):
        return kept - {'engine'}
    # A kept engine built for other settings is loaded again; one kept from a preload before this process knew any settings
    # may serve these: either way the loaded event says, and until then it is not known. The fastest mode's engine is kept
    # like the others (its LoRA is part of the engine's key): two in a row on a test machine 12-18 loaded in 0.1-0.3 s.
    return None


def loaded_model():
    """The name of the video model ('vdn': a first installation's) that is in memory now, or will be once the video being made is
    done; None where this process does not know: it made no video yet, or the model was given back since."""
    if _LAST_ENGINE.get('making'):
        return _LAST_ENGINE['making']
    kept = _kept_so_far()
    if kept is None:
        # A video that has just ended: whether its model is kept is decided a moment later, until then the worker has it.
        from .resident_process import OWNER
        worker = OWNER.process
        if OWNER.peek_decisions() or worker is None or worker.poll() is not None:
            return None
    elif 'engine' not in kept:
        return None
    return _LAST_ENGINE.get('model')


# Acceptance M2: the most the bar rises in one second while it follows a time left measured on this run: 8 points, or
# twice this run's own average pace (the whole bar over its whole time as measured), whichever is more, so a run shorter
# than 12.5 s still keeps up with itself.
MEASURED_RISE = .08
PACE_RISE = 2.


class WholeVideoProgress:
    """One elapsed/remaining clock, bounded by evidence of completed work.

    This display estimator never changes the inference plan. Stage predictions
    set the initial ruler; only real events release its count ceiling. Replay
    options control smoothing, silent countdown and the ceiling's time shares.
    """
    DECODE_PARTS = tuple(_DECODE_PARTS.values())

    def __init__(self, clock=time.perf_counter, *, hardware=None, request=None,
                 cold_flags=None, records=(), rate=.005, smoothing='track',
                 silence='stage', ceiling='stretch', tau=10., max_rise=.019, final=.98, slow_start=True, started=None,
                 facts=None):
        from . import stage_estimate
        from .effort_forecast import stage_forecast
        if not math.isfinite(rate) or rate < 0:
            raise ValueError('Progress smoothing rate must be finite and nonnegative')
        for name, value, choices in (('smoothing', smoothing, ('countdown', 'hold', 'track')),
                                     ('silence', silence, ('freeze', 'stage')),
                                     ('ceiling', ceiling, ('prior', 'current', 'stretch'))):
            if value not in choices:
                raise ValueError(f'Invalid progress {name}: {value!r}')
        self.clock, self.rate = clock, rate
        self.smoothing, self.silence, self.ceiling = smoothing, silence, ceiling
        # tau: time constant of a downward correction ('track'); max_rise: the
        # most the shown fraction may rise in any one second (None: no cap).
        self.tau, self.max_rise = tau, max_rise
        # final: once every frame is decoded, the bar approaches this fraction
        # over the predicted audio and save time (None: no approach).
        self.final = final
        # slow_start: on a 16 GB machine, a load much slower than predicted
        # scales the later stages until history or measured speed takes over.
        self.slow_start = slow_start
        self.started = self.phase_started = self.last_tick = self.last_event = clock() if started is None else started
        self.last_publish = self.started
        self.pace_said, self.pace_at = None, self.started
        self.rise_window = deque()
        self.hardware = dict(hardware or {})
        self.request = dict(width=1344, height=768, frames=243, base_steps=8,
                            refine_steps=3, two_pass=True, flow='full', task='t2va')
        self.request.update({k: v for k, v in (request or {}).items() if v is not None})
        self.cold_flags = dict(cold_flags or {})
        self.records = records
        # facts: the installation as the capability grid reads it, so that the first estimate is the key's.
        self.facts = facts
        self.params = stage_estimate._params(None)
        self.prior = stage_estimate.predict_prior(self.hardware, self.request, self.cold_flags, self.params)
        self.weights = {k: self.prior['stages'][k]['seconds'] for k in stage_estimate.STAGES}
        local = stage_forecast(records, self.request, self.cold_flags, self.weights, version=_engine_version())
        self.remaining_source = 'local' if local.get('stages') else 'similar'
        self.typical = local['typical']
        self.local = local
        self.weights.update(local.get('stages', {}))
        self.decode_scale = self._decode_scale(local)
        self.weights['decode_save'] *= self.decode_scale
        self.key_factor = self._key_factor(local)
        self.weights = {k: v * self.key_factor for k, v in self.weights.items()}
        self.completed = {k for k, v in self.weights.items() if v == 0}
        self.measured = {}
        self.spent = {}
        self.forecasts = dict(self.weights)
        self.phase_counts = {}
        self.reused = set()
        self.phase = 'encode'
        self.completed.discard(self.phase)
        self.sampling_plan = {}
        self.steps = {'pass1': {}, 'pass2': {}}
        self.live_calibration = True
        self.count = None
        self.fraction = 0.
        self.ceiling_base = 0.
        self.last_ceiling = 0.
        self.ceiling_weights = dict(self.weights)
        self.remaining_target = self.remaining_shown = sum(self.weights.values())
        self.total = self.remaining_target
        self.last_message = {}
        self.finished = False
        self.decode_remaining = None
        self.decode_parts = {}
        self.decode_part = None
        self.decode_rest = None
        self.decode_marks = []  # (frames decoded, seconds since the decode began) at each progress report
        self.decode_tail = self._history_tail(local)
        self.retry_decode_only = False
        self.retry_reuse_first = False
        self.history = None  # (output directory, machine, opened): read late by _late_history.
        self.shown_source = self.remaining_source

    @classmethod
    def for_request(cls, machine, canvas, output_directory, *, base_steps=8,
                    refine_steps=3, two_pass=True, preview=False, upscale=False,
                    encoder_prewarm=None, options=None, step_cache=None, upscale_factor=2, fast=None, made_for=None,
                    lora=None):
        import platform
        from .effort_forecast import start_context
        started, opened = time.perf_counter(), time.monotonic()
        observed, records = start_context(output_directory, machine)
        observed_hardware = dict(observed)
        hardware = cls._hardware(observed, machine)
        # machine.vram_gib/ram_gib can be user policy caps, not physical totals.
        # A worker process being alive is not proof that a model is resident.
        warm = encoder_prewarm or {}
        flags = {'encode_cached': True if upscale else None}
        if warm.get('gpu_preload') is True and warm.get('state') in ('ready', 'complete') and not warm.get('worker_released'):
            flags['encoder_cold'] = False
        tracker = cls(hardware=hardware, records=records, cold_flags=flags, started=started,
                      request=dict(canvas, base_steps=base_steps, refine_steps=refine_steps,
                                   two_pass=two_pass, flow='upscale' if upscale else 'preview' if preview else 'full',
                                   step_cache=step_cache, upscale_factor=upscale_factor, fast=fast, made_for=made_for,
                                   **({'lora': lora} if lora else {})),
                      facts=dict(machine, hardware={**observed_hardware, **(machine.get('hardware') or {})}),
                      **(options or {}))
        tracker.history = (output_directory, machine, opened)
        return tracker

    @staticmethod
    def _hardware(observed, machine):
        import platform
        observed = dict(observed)
        if isinstance(machine.get('hardware'), dict):
            observed.update(machine['hardware'])
        device = machine.get('device_identity')
        device = device if isinstance(device, dict) else {}
        hardware = dict(gpu_name=observed.get('gpu_name') or machine.get('gpu_name') or device.get('name'),
                        compute_capability=observed.get('capability'),
                        os=observed.get('system') or machine.get('system') or platform.system())
        for target, source in (('ram_total_gib', 'ram_total'), ('vram_total_gib', 'vram_total')):
            value = observed.get(source) or device.get('unified_ram_bytes')
            if _timing_seconds(value):
                hardware[target] = value / 2**30
        return hardware

    def _late_history(self):
        """Use history the background read finished after this request began."""
        from .effort_forecast import start_context, history_read_at
        if self.history is None or self.remaining_source == 'measured':
            return
        output_directory, machine, opened = self.history
        if (history_read_at(output_directory, machine) or 0.) < opened:
            return
        self.history = None  # One late update per request.
        # Work on the live state, but restore all of it if anything fails.
        saved = {key: dict(value) if isinstance(value, dict) else value for key, value in vars(self).items()}
        try:
            observed, rows = start_context(output_directory, machine, timeout=0.)
            for key, value in self._hardware(observed, machine).items():
                if value is not None and self.hardware.get(key) is None:
                    self.hardware[key] = value
            self.records = rows
            self._reforecast()
            self.remaining_target = self._target(self.clock())
        except Exception:
            # Damaged history keeps the estimate the request already has.
            vars(self).clear()
            vars(self).update(saved)

    def configure(self, *, plan=None, media=None, conditioning=False, placement=None, sampled=None, reference=None,
                  kept=NOT_READ, encoder=None):
        """Use facts already obtained by the bridge; never inspect media/models. ``kept`` is what the resident worker
        holds (resident_after), None when its decisions do not say; left out, nothing is read about it. ``encoder``
        is whether the worker holds the text encoder now (encoder_held), None when not asked or it could not say."""
        self._late_history()
        read = kept is not NOT_READ or encoder is not None
        before, flags = (self._target(self.clock()) if read else None), dict(self.cold_flags)
        if type(encoder) is bool:
            # The worker that will encode holds the text encoder (kept from the last video or placed by the warm-up,
            # whether or not that warm-up was then stopped) or does not: the encode takes as long as runs in that state.
            self.cold_flags['encoder_cold'] = not encoder
        if kept is NOT_READ:
            pass
        elif kept is None:
            # The decisions do not say what the worker holds: the loaded event will.
            for flag in ('model_cold', 'decoder_cold'):
                self.cold_flags.pop(flag, None)
        else:
            # What the resident worker holds after its decisions since the last request (resident_after): this one
            # neither loads those models nor prepares the video model's kernels again, and loads the video model it
            # does not hold (released with the worker, or not kept). Other parts not named stay unknown.
            # The fastest mode decodes with its pixel head, not the video decoder; its history counts the decoder in
            # memory when the model was (effort_forecast.timing_record), so here too both must be kept.
            fast = bool(self.request.get('fast'))
            self.cold_flags['model_cold'] = 'engine' not in kept
            if 'video_vae' in kept if not fast else {'engine', 'pixel_head'} <= set(kept):
                self.cold_flags['decoder_cold'] = False
            else:
                self.cold_flags.pop('decoder_cold', None)
        from .media_request import task_for
        if sampled:
            # The engine samples this canvas, which can differ from the requested size.
            self.request.update({k: sampled[k] for k in ('width', 'height', 'frames') if sampled.get(k) is not None})
        if plan:
            self.sampling_plan = plan
            self.request.update(two_pass=bool(plan.get('enabled')), base_steps=plan.get('base_steps', 8),
                                refine_steps=plan.get('refine_steps', 0),
                                sampling_geometry={k: plan[k] for k in ('first', 'second') if plan.get(k)})
            for key in ('pass1_resident_blocks', 'pass2_resident_blocks'):
                value = plan.get(key)
                if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 50:
                    self.request[key] = value
        if placement:
            # generate.py's video_start/decode_resume carry the selected full
            # canvas engine/decoder plan. Pass 1 can admit extra temporary
            # cache, so its residency stays unknown for a two-pass request.
            engine, decoder = placement.get('engine'), placement.get('decoder')
            engine = engine if isinstance(engine, dict) else {}
            decoder = decoder if isinstance(decoder, dict) else {}
            blocks = engine.get('resident_blocks')
            # A block given for the second transfer slot still counts for the estimate (policy.Policy).
            if type(placement.get('estimate_resident_blocks')) is int:
                blocks = placement['estimate_resident_blocks']
            if type(blocks) in (int, float) and math.isfinite(blocks) and 0 <= blocks <= 50:
                key = 'pass2_resident_blocks' if self.request['two_pass'] else 'pass1_resident_blocks'
                self.request[key] = blocks
            blocks = decoder.get('resident_blocks')
            if type(blocks) in (int, float) and math.isfinite(blocks) and 0 <= blocks <= 36:
                self.request['decoder_resident_blocks'] = blocks
            if type(decoder.get('offload')) is bool:
                self.request['decoder_offload'] = decoder['offload']
            if self.request.get('step_cache') is not None:
                # The planner keeps the first-block cache only where it fits; the
                # estimate follows the cache this placement actually uses.
                if engine.get('step_cache') is None:
                    self.request.pop('step_cache')
                else:
                    self.request['step_cache'] = engine['step_cache']
        if media is not None:
            self.request.update(task=task_for(media), lora_count=len(media.get('loras') or []),
                                reference_count=len(media.get('references') or []) +
                                sum(bool(media.get(k)) for k in ('first', 'last')))
        if conditioning:
            self.cold_flags['encode_cached'] = True
        if reference:
            # The prepared references: their rows enlarge every sampling step
            # and their length sets the encoding time, neither known from the request.
            rows, seconds = reference.get('reference_video_tokens'), reference.get('reference_seconds')
            if type(rows) is int and rows > 0:
                self.request['reference_video_tokens'] = rows
            if type(seconds) in (int, float) and math.isfinite(seconds) and seconds > 0:
                self.request['reference_seconds'] = float(seconds)
        self._reforecast()
        if before is not None and self.cold_flags != flags:
            self._settle(before)

    def _settle(self, before):
        """The estimate fell because this request skips work (a model already in memory): the time left shown
        drops by as much at once, since that work is known not to happen, not estimated away."""
        self.remaining_target = self._target(self.clock())
        drop = before - self.remaining_target
        if drop > 0:
            self.remaining_shown = max(self.remaining_target, self.remaining_shown - drop)

    def _reforecast(self, *, reset_source=False):
        from .stage_estimate import predict_prior, STAGES
        from .effort_forecast import stage_forecast
        self.prior = predict_prior(self.hardware, self.request, self.cold_flags, self.params)
        weights = {k: self.prior['stages'][k]['seconds'] for k in STAGES}
        local = stage_forecast(self.records, self.request, self.cold_flags, weights, version=_engine_version())
        weights.update(local.get('stages', {}))
        self.typical = local['typical']
        self.local = local
        scales = self._machine_scales(local)
        if scales:
            # No whole run of this machine describes this request: its runs at this size give their stages, and those
            # of other sizes say how fast it is at the rest.
            measured = local.get('sampled') or {}
            weights.update({k: measured[k] if k in measured else self.prior['stages'][k]['seconds'] * scales.get(k, 1.)
                            for k in STAGES if not (k == 'encode' and self.cold_flags.get('encode_cached') is True)})
            self.scaled = {k: weights[k] for k in ('upscale', 'decode_save') if k in measured or k in scales}
            self.decode_scale = scales.get('decode_save', 1.)
            self.key_factor = 1.
        else:
            self.scaled = {}
            self.decode_scale = self._decode_scale(local)
            weights['decode_save'] *= self.decode_scale
            self.key_factor = self._key_factor(local)
        weights = {k: v * self.key_factor for k, v in weights.items()}
        if reset_source or self.remaining_source != 'measured':
            self.remaining_source = 'local' if local.get('stages') else 'similar'
        for key, value in weights.items():
            if key not in self.completed:
                self.weights[key] = value
                self.forecasts[key] = value
        self.decode_tail = self._history_tail(local)

    def _history_tail(self, local):
        """Seconds after the last decoded frame (colour, audio, MP4, saving): this machine's runs at this size when it
        has them; otherwise decode and save less the model's frame decode, which on a fast card leaves too little."""
        if _timing_seconds(local.get('decode_tail')):
            return self.key_factor * local['decode_tail']
        return max(0., self.weights['decode_save']
                   - self.key_factor * self.decode_scale * self.prior['stages']['video_decode']['seconds'])

    def _machine_scales(self, local):
        """This machine's speed per stage from its runs of other sizes (effort_forecast.machine_scales); {} when a
        whole run already describes this request, and without history."""
        if local.get('samples') or not self.records:
            return {}
        from .effort_forecast import machine_scales
        try:
            return machine_scales(self.records, self.request, self.hardware, self.params)
        except Exception:
            logging.debug('[FreeVideo] This machine\'s speed could not be read from its history.', exc_info=True)
            return {}

    def _decode_scale(self, local):
        """This machine's decode-and-save time relative to the model at this frame size (effort_forecast.decode_scale);
        1 when a whole matching run already gives the stage, or without such history."""
        if 'decode_save' in (local.get('stages') or {}):
            return 1.
        from .effort_forecast import decode_scale
        try:
            return decode_scale(self.records or [], self.request, self.hardware, self.params) or 1.
        except Exception:
            return 1.

    def _key_factor(self, local):
        """Without local history of this request, what brings the model's stages to the time on Generate's key: the
        planner's request and this machine's calibration (capabilities.request_seconds). 1 when history gives the
        stages, for the other flows, and where the key has no figure."""
        request = self.request
        if self.facts is None or local.get('stages') or request['flow'] != 'full' or request.get('fast'):
            return 1.
        try:
            from . import capabilities
            from .stage_estimate import predict_prior, STAGES
            key = capabilities.request_seconds(
                self.facts, self.records or [], width=request['width'], height=request['height'],
                frames=request['frames'], steps=request['base_steps'], two_pass=request['two_pass'],
                adapters=bool(request.get('lora_count')), step_cache=request.get('step_cache'),
                upscale=request.get('upscale_factor') or 2, version=_engine_version(), made_for=request.get('made_for'),
                lora=request.get('lora'), refine_steps=request.get('refine_steps') or 3)
            plain = {k: v for k, v in dict(request, task='t2va').items() if not k.startswith('reference_')}
            typical = predict_prior(self.hardware, plain, capabilities.TYPICAL_FLAGS, self.params)['stages']
            model = sum(typical[k]['seconds'] * (self.decode_scale if k == 'decode_save' else 1.) for k in STAGES)
            return key / model if key and model > 0 else 1.
        except Exception:
            logging.debug('[FreeVideo] The key\'s estimate could not be worked out for the progress.', exc_info=True)
            return 1.

    def forecast(self, value):
        """Consume older worker forecasts without closing or crediting a phase."""
        value = value.get('forecast', value) if isinstance(value, dict) else {}
        if not isinstance(value, dict):
            return
        stages = value.get('stages') or {}
        if not isinstance(stages, dict):
            return
        # Decoder substeps remain useful after sampling speed is measured.
        for part in self.DECODE_PARTS:
            seconds = _timing_seconds(stages.get(part + '_seconds'))
            if part == 'vae_load' and self.cold_flags.get('decoder_cold') is False:
                # The decoder is already in memory: the worker's forecast of its load does not apply.
                seconds = None
            if seconds is not None:
                self.decode_parts[part] = seconds
        # Worker predictions lack the bridge's two-record similarity evidence;
        # they must never create a local typical or replace live measurements.
        if self.remaining_source == 'measured':
            return
        mapping = {'encode': 'text_encode_seconds', 'load': 'load_seconds', 'decode_save': 'decode_save_seconds'}
        for key, source in mapping.items():
            seconds = _timing_seconds(stages.get(source))
            if seconds is not None and key not in self.completed:
                self.weights[key] = seconds
        sample = _timing_seconds(stages.get('sample_seconds'))
        if sample:
            keys = [k for k in ('pass1', 'upscale', 'pass2') if k not in self.completed]
            total = sum(self.weights[k] for k in keys)
            if total:
                for key in keys:
                    self.weights[key] *= sample / total
        work = _timing_seconds(stages.get('work_seconds'))
        parts = [_timing_seconds(stages.get(k)) for k in ('load_seconds', 'sample_seconds', 'decode_save_seconds')]
        if work and all(v is not None for v in parts) and 'decode_save' not in self.completed:
            self.weights['decode_save'] += max(0., work - sum(parts))
        self.forecasts.update({k: v for k, v in self.weights.items() if k not in self.completed})

    def _enter(self, phase, now):
        from .stage_estimate import STAGES
        if phase == self.phase:
            return
        self._late_history()
        if phase == 'load' and self.phase == 'upscale':
            # The model handed over between the passes belongs to the gap
            # between them, which is a stage of its own; a retry reloads
            # through _retry instead.
            return
        if self.phase is not None:
            self.spent[self.phase] = max(0., now - self.phase_started)
            self.phase_counts[self.phase] = self.count
            self.forecasts[self.phase] = self.weights[self.phase]
        # A brief model check can interrupt encoding, and loading can return
        # between passes. Only predecessors of the active phase are finished.
        self.completed = (set(STAGES[:STAGES.index(phase)]) | self.reused) - {phase}
        for key in STAGES:
            if key in self.completed and key in self.spent:
                self.measured[key] = self.weights[key] = max(.001, self.spent[key])
            elif key in self.measured:
                self.measured.pop(key)
                self.weights[key] = max(self.forecasts.get(key, 0.), self.spent.get(key, 0.))
        self.phase, self.phase_started = phase, now - self.spent.get(phase, 0.)
        self.count = self.phase_counts.get(phase, self._initial_count())
        self.decode_remaining = None

    def _initial_count(self):
        from .stage_estimate import canvases, step_counts
        if self.phase == 'load':
            return (0, 50, 1)
        if self.phase in ('pass1', 'pass2'):
            count = step_counts(self.request)[0 if self.phase == 'pass1' else 1]
            return (0, count * 50, 1)
        if self.phase == 'decode_save':
            return (0, canvases(self.request)[2]['frames'], 1)
        return None

    def _set_count(self, done, total, margin=1):
        # Duplicate/delayed logs cannot undo already witnessed counts. Using
        # the smallest known unit avoids lowering the ceiling on the first
        # counted event after an uncounted stage-start notification.
        candidate = (max(0, done), total, margin)
        old = self.count
        if old is None or (candidate[0] + margin) / max(total, 1) >= (old[0] + old[2]) / max(old[1], 1):
            self.count = candidate

    def _phase_for(self, message, event):
        name = event.get('event')
        if self.retry_decode_only:
            return 'decode_save'
        if name == 'decode_resume' or message.get('phase') == 'sample_finalize':
            return 'decode_save'
        if message.get('stage') in ('latent_upscale', 'first_pass_reused'):
            return 'upscale'
        phase = message.get('timing_phase') or message.get('phase')
        if phase == 'encoding' and any(self.steps.values()):
            # After synchronized sampling steps, encoder-file lines are late
            # notifications from the finished prompt, not a new encoding run.
            return None
        if phase == 'sampling':
            # `loaded` falsely looks like sampling 0/N in the legacy converter.
            if name == 'loaded':
                return 'load'
            done = message.get('done', 0)
            base = self.request['base_steps']
            if self.request['flow'] == 'upscale' or self.retry_reuse_first:
                return 'pass2'
            if self.request['flow'] != 'preview' and self.request['two_pass']:
                if done > base or (done == base and (name == 'sampling_start' or message.get('stage') in ('layers', 'inputs', 'kernel_prepare'))):
                    return 'pass2'
            return 'pass1'
        return {'encoding': 'encode', 'load': 'load', 'decode': 'decode_save'}.get(phase) if isinstance(phase, str) else None

    def _retry(self, retry, now):
        # A retry changes the plan; the earlier load no longer says how fast
        # this machine is, and measured steps arrive again soon.
        self.slow_start = False
        self.retry_decode_only = retry.get('reuse_sampling') is True
        self.retry_reuse_first = retry.get('reuse_first_pass') is True
        start = 'decode_save' if self.retry_decode_only else 'load'
        if not self.retry_decode_only:
            self.steps['pass2'].clear()
            if not retry.get('reuse_first_pass'):
                self.steps['pass1'].clear()
        from .stage_estimate import STAGES
        self.spent = {k: v for k, v in self.spent.items() if STAGES.index(k) < STAGES.index(start)}
        self.phase_counts = {}
        self.decode_part, self.decode_rest = None, None
        self.decode_marks = []
        self.reused = set(STAGES[:STAGES.index(start)])
        self.completed = set(self.reused)
        if self.retry_reuse_first and not self.retry_decode_only:
            self.completed.add('pass1')
            self.reused.add('pass1')
        self.phase, self.phase_started = start, now
        self.count, self.decode_remaining = self._initial_count(), None
        self.live_calibration = False
        # Recovery can change placement. Wait for the new attempt's plan;
        # retained step durations are not new measurements of pending work.
        for key in ('pass1_resident_blocks', 'pass2_resident_blocks',
                    'decoder_resident_blocks', 'decoder_offload'):
            self.request.pop(key, None)
        self._reforecast(reset_source=True)
        self.ceiling_base = self.fraction
        self.ceiling_weights = {k: v for k, v in self.weights.items() if k not in self.completed}

    def _counts_and_live(self, message, event, now):
        from .stage_estimate import predict_live, step_counts
        phase = self.phase
        done, total = message.get('done'), message.get('total')
        if phase in ('pass1', 'pass2'):
            index = 0 if phase == 'pass1' else 1
            count = step_counts(self.request)[index]
            offset = self.request['base_steps'] if index else 0
            if type(done) is int:
                local_done = max(0, min(count, done - offset))
                blocks, block = message.get('blocks'), message.get('block')
                if type(blocks) is int and blocks > 0 and type(block) is int:
                    # One step of margin: layer events are dispatch estimates,
                    # steps are the synchronized counts (a first step may compile).
                    self._set_count(local_done * blocks + max(0, block - 1), count * blocks,
                                    blocks if self.ceiling == 'stretch' else 1)
                else:
                    # Keep the same one-layer margin across step boundaries;
                    # changing from one step to one layer could lower a ceiling.
                    self._set_count(local_done * 50, count * 50, 50 if self.ceiling == 'stretch' else 1)
                seconds = _timing_seconds(message.get('last_step_seconds'))
                if seconds and local_done > 0:
                    self.steps[phase][local_done] = seconds
                    if 1 in self.steps[phase] and 2 in self.steps[phase]:
                        self.live_calibration = True
        elif phase == 'load':
            if event.get('event') == 'loaded':
                total = self.count[1] if self.count else 50
                done = total
            elif event.get('event') == 'prepared_blocks':
                done, total = message.get('done'), message.get('total')
            elif event.get('event') == 'model_load_phase':
                done, total = event.get('done'), event.get('total')
            # LoRA groups describe a substage, not completion of the whole load.
            if type(done) is int and type(total) is int and total > 0 and message.get('unit') != 'bytes':
                self._set_count(done, total)
                # Blocks come from the drive at the drive's speed: once some are in, the rest is as long as they took
                # (never shorter than the forecast, which a slow drive has already outrun). The first blocks start
                # the drive's read-ahead and say little, so the pace counts from a tenth of the blocks.
                spent = now - self.phase_started
                if 0 < done < total and done * LOAD_RATE_MIN_PART >= total and spent >= LOAD_RATE_MIN_SECONDS:
                    self.weights[phase] = max(self.weights.get(phase, 0.), spent + spent * (total - done) / done)
        elif phase == 'encode' and message.get('stage') == 'media':
            # Reference video encoding costs far more than the stage's fixed
            # estimate on a modest GPU; once a chunk is done its rate gives the
            # rest. Only the stage under way is rescaled.
            elapsed = _timing_seconds(message.get('elapsed_seconds'))
            if type(done) is int and type(total) is int and 0 < done <= total and elapsed:
                self._set_count(done, total)
                self.weights[phase] = now - self.phase_started + elapsed * (total - done) / done
        elif phase == 'decode_save' and message.get('stage') == 'video':
            elapsed = _timing_seconds(message.get('elapsed_seconds'))
            if type(done) is int and type(total) is int and 0 <= done <= total and total > 0:
                self._set_count(done, total)
                if elapsed and done > 0:
                    if not self.decode_marks or done > self.decode_marks[-1][0]:
                        self.decode_marks.append((done, elapsed))
                    self.decode_remaining = self._decode_rate(done, elapsed) * (total - done) + self._after_frames(total)
                    self.weights[phase] = now - self.phase_started + self.decode_remaining
                    self.remaining_source = 'measured'
        elif phase == 'decode_save' and (event.get('event') == 'decode_phase' or message.get('decode_part')):
            # These real transitions finish video frames even for a decoder
            # that does not stream progress callbacks.
            part = message.get('decode_part') or _DECODE_PARTS.get(event.get('phase') if isinstance(event.get('phase'), str) else '')
            if part in self.DECODE_PARTS and part != self.decode_part:
                rest = self.DECODE_PARTS[self.DECODE_PARTS.index(part):]
                self.decode_part = part
                # With the tail after the frames measured on this machine (_after_frames), the parts after the frames
                # keep it: the worker's own forecast for audio and the MP4 was 35 s for 4.5 s in the fastest mode.
                measured_tail = part in ('audio_load_decode', 'encode') and _timing_seconds(self.local.get('decode_tail'))
                if all(k in self.decode_parts for k in rest) and not measured_tail:
                    self.decode_rest = sum(self.decode_parts[k] for k in rest[1:])
                    self.decode_remaining = self.decode_parts[part] + self.decode_rest
                    self.weights[phase] = now - self.phase_started + self.decode_remaining
            if part in ('audio_load_decode', 'encode'):
                total = self.count[1] if self.count else self.request['frames']
                self._set_count(total, total)
                if self.decode_remaining is None:
                    # Without frame callbacks this is the first sign that the
                    # video is decoded; only the measured tail remains.
                    self.decode_remaining = self._after_frames(total)
                    self.weights[phase] = now - self.phase_started + self.decode_remaining
                    self.remaining_source = 'measured'
        # Only contiguous, actually completed steps calibrate the model.
        steps = {}
        for key, values in self.steps.items():
            steps[key] = []
            for i in range(1, len(values) + 1):
                if i not in values:
                    break
                steps[key].append(values[i])
        if self.live_calibration and any(len(v) >= 2 for v in steps.values()):
            done_stages = [('decode' if k == 'decode_save' else k) for k in self.completed]
            live = predict_live(dict(hardware=self.hardware, request=self.request, cold_flags=self.cold_flags,
                pass1_steps=steps['pass1'], pass2_steps=steps['pass2'], completed_stages=done_stages,
                current_stage=phase, step_elapsed_seconds=message.get('step_elapsed_seconds', 0.),
                pass_wall_overhead_done=[k for k, v in steps.items() if v]), self.params)
            # With matching history on this machine, scale its own stage times
            # by the measured warm step instead of the general model.
            from statistics import median
            history, warm, ratio = self.local.get('stages') or {}, self.local.get('warm') or {}, None
            for key in ('pass2', 'pass1'):
                if len(steps[key]) >= 2 and warm.get(key):
                    ratio = min(2., max(.5, median(steps[key][1:]) / warm[key]))
                    break
            for key in ('pass1', 'upscale', 'pass2', 'decode_save'):
                if key in self.completed or (key == 'decode_save' and self.decode_remaining is not None):
                    continue
                if key in getattr(self, 'scaled', {}):
                    # This machine's own time for the stage at another size, carried to this one: the live model
                    # knows this machine only through its sampling steps.
                    self.weights[key] = self.scaled[key]
                    continue
                if ratio is not None and key in history:
                    self.weights[key] = history[key] * (1. if key == 'decode_save' else ratio)
                    continue
                remaining = live['stages'][key]['seconds'] * (self.decode_scale if key == 'decode_save' else 1.)
                if key == phase:
                    if key == 'decode_save':
                        # decode/save prediction is a full duration until frames arrive.
                        self.weights[key] = remaining
                    else:
                        self.weights[key] = now - self.phase_started + remaining
                else:
                    self.weights[key] = remaining
            # This machine's own tail at this size wins over the model's (decode and save less frame decode).
            self.decode_tail = (self.key_factor * self.local['decode_tail'] if _timing_seconds(self.local.get('decode_tail'))
                                else self.decode_scale * max(0., live['stages']['decode_save']['seconds']
                                                             - live['stages']['video_decode']['seconds']))
            self.remaining_source = 'measured'

    def _decode_rate(self, done, elapsed):
        """Seconds per frame for the frames still to decode. From the third report on, the last two chunks: a decoder that
        slows part way (memory or power running short on a large frame) shows it within two chunks, where the average
        since the start would lag behind. Before that, the average, which also absorbs the first chunk's start-up."""
        if len(self.decode_marks) >= 3:
            before_done, before_elapsed = self.decode_marks[-3]
            if done > before_done and elapsed > before_elapsed:
                return (elapsed - before_elapsed) / (done - before_done)
        return elapsed / done

    def _after_frames(self, frames):
        # Audio, MP4 and saving after the last decoded frame: about 2 s plus
        # 0.03 s per frame (measured, slightly below the median, so the bar
        # rarely jumps at saving), never more than the model's tail.
        if _timing_seconds(self.local.get('decode_tail')):
            # This machine measured the whole tail at this size (colour, saving the frames, audio, MP4): the worker's
            # parts below leave out colour and saving the frames, and the formula is a guess.
            return self.key_factor * self.local['decode_tail']
        if self.decode_rest is not None and self.decode_part == 'video_decode':
            return self.decode_rest
        return min(self.decode_tail, 2. + .03 * frames)

    def _slow_factor(self, now):
        # A disk-bound 16 GB machine that loads much slower than predicted is
        # slower in every later stage too (reports: about the square root of
        # the load ratio). Larger memory or a slow encode does not predict it.
        if not self.slow_start or self.remaining_source != 'similar':
            return 1.
        ram = self.hardware.get('ram_total_gib')
        if ram is None or ram > 16.5:
            return 1.
        predicted = self.prior['stages']['load']['seconds']
        actual = self.measured.get('load') or (now - self.phase_started if self.phase == 'load' else None)
        if not actual or predicted <= 1 or actual / predicted <= 2:
            return 1.
        return min(4., math.sqrt(actual / predicted))

    def _target(self, now):
        factor = self._slow_factor(now)
        later = ('pass1', 'upscale', 'pass2', 'decode_save')
        remaining = sum(v * (factor if k in later else 1.)
                        for k, v in self.weights.items() if k not in self.completed and k != self.phase)
        elapsed = max(0., now - self.phase_started)
        # The stage under way is scaled too until its speed is measured.
        current = self.weights.get(self.phase, 0.) * (factor if self.phase in later else 1.) - elapsed
        if current < 0:
            current = max(3., .1 * elapsed)
        return max(0., remaining + current)

    def _ceiling(self, now):
        weights = (self.ceiling_weights if self.ceiling == 'prior' else
                   {k: self.weights[k] for k in self.ceiling_weights})
        stretch = self.ceiling == 'stretch' and (self.count is None or self.count[0] <= 0)
        if stretch and self.phase in weights:
            # An overrunning stage without counted work keeps its end ahead of
            # it, by the same remainder the remaining-time target assumes.
            elapsed = max(0., now - self.phase_started)
            weights[self.phase] = max(weights[self.phase], elapsed + max(3., .1 * elapsed))
        total = sum(weights.values())
        if total <= 0:
            if self.ceiling in ('current', 'stretch'):
                self.last_ceiling = .99
            return .99
        credit = sum(v for k, v in weights.items() if k in self.completed)
        # An uncounted stage earns its allowance over time, not at its entry.
        # This also avoids releasing all of upscale's share at a boundary.
        duration = weights.get(self.phase, 0.)
        fraction = min(1., max(0., now - self.phase_started) / max(duration, .001))
        if self.count is not None and not stretch:
            done, count, margin = self.count
            fraction = min(1., max(0., (done + margin) / max(count, 1)))
        credit += duration * fraction
        value = min(.99, self.ceiling_base + (1. - self.ceiling_base) * credit / total)
        if self.ceiling in ('current', 'stretch'):
            self.last_ceiling = max(self.last_ceiling, value)
            value = self.last_ceiling
        return value

    def _smooth(self, dt):
        if self.smoothing == 'track':
            shown, target = self.remaining_shown, self.remaining_target
            if target > shown:
                # Slower than predicted: stop counting down, then rise gently.
                # A time that ran out starts again from the remainder an
                # overrunning stage keeps; from zero it could never rise.
                shown = max(shown, min(target, 3.))
                self.remaining_shown = min(target, shown + self.rate * shown * dt)
            else:
                shown = max(target, shown - dt)
                # With the time left measured on this run, the time constant fits the request: at most a tenth of
                # its whole time, so a 15 s run's time left settles within it (a long run keeps tau; an estimate from
                # other runs is still followed slowly).
                tau = self.tau if self.remaining_source != 'measured' else min(
                    self.tau, .1 * (max(0., self.clock() - self.started) + target))
                self.remaining_shown = max(0., shown - (shown - target) * (1. - math.exp(-dt / max(tau, .001))))
            return
        # Hold suppresses countdown only for an upward target correction.
        # Both policies approach the target without crossing it by correction;
        # countdown itself can pass below it. Keep a positive running remainder.
        if self.smoothing == 'hold' and self.remaining_target > self.remaining_shown:
            shown = self.remaining_shown
        else:
            floor = 3. if self.smoothing == 'countdown' else min(3., self.remaining_shown)
            shown = max(floor, self.remaining_shown - dt)
        limit = self.rate * shown * dt
        self.remaining_shown = max(0., shown + max(-limit, min(limit, self.remaining_target - shown)))

    def _render(self, message, now, *, heartbeat=False):
        if self.remaining_source == 'local' and self.shown_source == 'similar':
            # History read after the start replaces the estimate from similar
            # settings: this computer's record corrects it once, so do not smooth.
            # (A first measurement keeps smoothing; two steps are still noisy.)
            self.remaining_shown = self.remaining_target
        self.shown_source = self.remaining_source
        elapsed = max(0., now - self.started)
        candidate = elapsed / max(elapsed + self.remaining_shown, .001)
        if (self.final is not None and self.phase == 'decode_save' and self.count
                and self.count[0] >= self.count[1] > 0):
            # Every frame is decoded; only audio, MP4 and saving remain, often
            # for a few seconds only. Move there as fast as the rise limit allows.
            candidate = max(candidate, self.final)
        ceiling = self._ceiling(now)
        limit = .99
        # Retain the value in force one second ago and all newer changes.
        while len(self.rise_window) > 1 and self.rise_window[1][0] <= now - 1.:
            self.rise_window.popleft()
        if self.max_rise is not None:
            base = self.rise_window[0][1] if self.rise_window else self.fraction
            rise = self.max_rise
            if self.remaining_source in ('measured', 'local'):
                # Acceptance M2: with the time left measured on this run or read from this machine's own runs in this
                # mode (1% of the bar is 1% of the time: also runs in another state, whose stages are taken
                # as this request will run them; M2 had held those to 2 points a second, 12 points behind on a second
                # 30 s run), the bar moves evenly with it and reaches the end when the
                # time left does, so it never waits there and jumps to 100%; it still never passes the time-left
                # fraction or the ceiling below, and never rises in a second more than MEASURED_RISE or PACE_RISE times
                # its average pace (a measured time left that turns short while the bar is behind does not make it
                # leap).
                pace = PACE_RISE / max(elapsed + self.remaining_shown, 1.)
                # 1% of the bar is 1% of the time: a bar that fell behind (an estimate that came down)
                # catches up at up to the same PACE_RISE times its average pace, not only evenly to the end, so it is
                # back with the time within seconds instead of trailing it until the end. Not while decoding: a
                # decode's time left is read from a few chunks and often turns short, and the bar would run ahead of it.
                catch_up = pace if self.phase != 'decode_save' else 0.
                rise = max(rise, catch_up, min(max(MEASURED_RISE, pace), (1. - base) / max(self.remaining_shown, 1.)))
            limit = min(limit, base + rise)
        self.fraction = max(self.fraction, min(limit, candidate, ceiling))
        if not self.rise_window or self.rise_window[-1][1] != self.fraction:
            if len(self.rise_window) > 1 and self.rise_window[-1][0] == now:
                self.rise_window.pop()
            self.rise_window.append((now, self.fraction))
        overall = dict(status='complete' if self.finished else 'running', estimated=True,
                       fraction=1. if self.finished else self.fraction,
                       remaining_seconds=0. if self.finished else self.remaining_shown,
                       elapsed_seconds=elapsed, remaining_source=self.remaining_source,
                       phase_start_fraction=self.fraction, phase_weight=0., remaining_floor_seconds=0.,
                       at_ceiling=not self.finished and candidate >= ceiling,
                       sampling_time_weighted=True)
        key = self.phase
        if key in self.steps:
            key += '_first' if not self.steps[key] else '_warm'
        if key in self.typical:
            overall.update(typical_seconds=self.typical[key], typical_source='local')
        if heartbeat:
            overall['heartbeat'] = True
        self.last_publish = now
        message = dict(message, overall=overall)
        if isinstance(message.get('pace'), dict):
            message['pace'] = self._pace(message['pace'], now)
        return message

    def _pace(self, said, now):
        """The engine's word that this pass is slow, as the page shows it: what is left at the present speed, a second pass as slow as this one."""
        if said is not self.pace_said:          # else the same message is sent again, a little later
            self.pace_said, self.pace_at = said, now
        left = _timing_seconds(said.get('seconds'))
        if left is not None and self.phase in self.steps:
            later = [key for key in ('pass1', 'upscale', 'pass2', 'decode_save') if key not in self.completed]
            for key in later[later.index(self.phase) + 1:] if self.phase in later else ():
                left += self.weights.get(key, 0.) * (max(1., float(said.get('times') or 1.)) if key == 'pass2' else 1.)
        return dict(slow=True, remaining_seconds=None if left is None else round(max(1., left - (now - self.pace_at)), 1))

    def annotate(self, message, *, event=None):
        message, event = dict(message), event or {}
        now = self.clock()
        if self.finished:
            return self._render(message, now)
        dt = max(0., now - self.last_tick)
        old_phase, old_part = self.phase, self.decode_part
        waiting_for_pass = (self.phase in self.steps and self.count is not None
                            and self.count[0] >= self.count[1] > 0)
        plan = event if event.get('event') == 'sampling_plan' else message.get('sampling_plan')
        if isinstance(plan, dict):
            self.configure(plan=plan)
        if isinstance(message.get('prediction'), dict):
            self.forecast(message['prediction'])
        retried = isinstance(message.get('retry'), dict) or message.get('stage') == 'preview_mismatch'
        if isinstance(message.get('retry'), dict):
            self._retry(message['retry'], now)
        if message.get('stage') == 'preview_mismatch':
            self.request['flow'] = 'full'
            self._retry({}, now)
        if event.get('event') in ('video_start', 'decode_resume'):
            self.configure(placement=event)
        if event.get('event') == 'reference_media':
            self.configure(reference=event)
        phase = self._phase_for(message, event)
        if phase:
            self._enter(phase, now)
            if phase in self.steps and phase != old_phase and phase not in self.spent:
                # A first layer reports time inside its step, not the model
                # handover before it. Backdate only that witnessed work.
                inside = _timing_seconds(message.get('step_elapsed_seconds')) or 0.
                self.phase_started = now - inside
                if waiting_for_pass:
                    dt = min(dt, inside)
        flags, before = dict(self.cold_flags), self._target(now)
        if event.get('event') == 'conditioning_cache_hit':
            self.cold_flags['encode_cached'] = True
        if event.get('event') == 'conditioning_reused':
            self.cold_flags['encode_cached'] = True
        if event.get('event') == 'encoder_device_reuse' or (event.get('event') == 'encoder_cache_hit'
                                                             and event.get('gpu_ready') is True):
            self.cold_flags['encoder_cold'] = False
        if event.get('event') == 'loaded' and type(event.get('resident_cache_hit')) is bool:
            # The video model says whether it was already in memory: the stages after the load follow from that.
            self.cold_flags['model_cold'] = not event['resident_cache_hit']
        if self.cold_flags != flags:
            # What this run finds in memory or in the prompt cache changes what it still has to do.
            self._reforecast()
            self._settle(before)
        if event.get('event') == 'compute_device':
            self.hardware.update(gpu_name=event.get('name') or self.hardware.get('gpu_name'))
            if _timing_seconds(event.get('vram_total_bytes')):
                self.hardware['vram_total_gib'] = event['vram_total_bytes'] / 2**30
            self._reforecast()
        if not retried:
            self._counts_and_live(message, event, now)
        self.remaining_target = self._target(now)
        self._smooth(dt)
        if retried:
            # A new attempt is estimated afresh: the time left of the attempt
            # that failed says nothing about it, and may already have run out.
            self.remaining_shown = self.remaining_target
        if self.phase == 'decode_save' and self.decode_rest is not None and (
                self.decode_part != old_part or message.get('stage') == 'video'):
            # A decoder boundary gives the pending substeps directly; the
            # fraction still obeys its monotonic, per-second rise limit.
            self.remaining_shown = self.remaining_target
        self.last_tick = self.last_event = now
        self.total = sum(self.weights.values())
        self.finished = message.get('phase') == 'complete' or message.get('overall', {}).get('status') == 'complete'
        if self.finished:
            self.measured[self.phase] = max(.001, now - self.phase_started)
            self.weights[self.phase] = self.measured[self.phase]
            self.total = sum(self.weights.values())
            self.completed.update(self.weights)
            self.remaining_target = self.remaining_shown = 0.
            self.fraction = 1.
        if message.keys() - {'report_id'}:
            self.last_message = {k: v for k, v in message.items() if k not in ('overall', 'reset', 'new_request', 'prediction', 'sampling_plan')}
        else:
            message = dict(self.last_message, **message)
        return self._render(message, now)

    def stood(self, seconds):
        """Nothing was made for so long, and that was no part of making it: neither the bar nor the time left counts it."""
        self.started, self.phase_started = self.started + seconds, self.phase_started + seconds
        self.last_tick = self.last_event = self.last_publish = self.clock()
        self.rise_window.clear()
        self.rise_window.append((self.last_tick, self.fraction))

    def observe(self, event):
        """Use an engine event that has no progress message, without publishing."""
        published, window = self.last_publish, self.rise_window.copy()
        self.annotate({}, event=event)
        self.last_publish, self.rise_window = published, window

    def heartbeat(self):
        now = self.clock()
        if self.finished or now - self.last_publish < 1.:
            return None
        if (self.phase in self.steps and self.count is not None
                and self.count[0] >= self.count[1] > 0):
            # Between passes no pending step time is being spent.
            self.last_tick = now
        elif self.silence == 'stage':
            # Admit only the part of this interval inside the predicted stage.
            # Crossing its end freezes at the boundary, even with sparse polls.
            end = self.phase_started + self.weights.get(self.phase, 0.)
            dt = max(0., min(now, end) - max(self.last_tick, self.phase_started))
            if dt:
                self.remaining_target = max(0., self.remaining_target - dt)
                self._smooth(dt)
            self.last_tick = max(self.last_tick, min(now, end))
        # Silent time is not counted down until the next engine event shows
        # the engine is still working; that event then counts all of it.
        return self._render(self.last_message, now, heartbeat=True)


@functools.lru_cache(maxsize=1)
def source_root():
    """This program's own folder: it stays where it is while it runs."""
    return Path(__file__).resolve().parents[1]


# Where the installation's path leads, kept a little while: it is asked for by nearly every request and once a second by the
# queue, and each time every folder above it was looked at.
ROOT_SECONDS = 30.
_roots = {}


def _real_root(root, clock=time.monotonic):
    key, now = str(root), clock()
    kept = _roots.get(key)
    if kept is None or not 0 <= now - kept[0] < ROOT_SECONDS:
        if len(_roots) >= 16:
            _roots.clear()
        kept = _roots[key] = now, Path(plain(resolved(root)))
    return kept[1]


@plain_errors
def installation_root(source=None, environ=None):
    source = io_path(source or source_root())
    environ = os.environ if environ is None else environ
    selected = environ.get('FREEVIDEO_HOME')
    config = source / 'comfyui.json'
    if not selected and config.is_file():
        selected = json.loads(config.read_text(encoding='utf-8')).get('installation')
        if not isinstance(selected, str) or not selected.strip():
            raise ValueError('comfyui.json must contain an installation directory.')
    root = io_path(Path(selected).expanduser()) if selected else source
    if not root.is_absolute():
        root = source / root
    return _real_root(root)


def engine_model_root(source=None, environ=None):
    """The model folder the engine process reads (paths.installed_model_root under FREEVIDEO_HOME=installation_root).

    ComfyUI started without the launcher has no FREEVIDEO_HOME, so the installation is the one comfyui.json names;
    code in the ComfyUI process that reads or writes the engine's models resolves the folder here, not with paths.
    """
    environ = os.environ if environ is None else environ
    if environ.get('FREEVIDEO_MODEL_ROOT'):
        return Path(environ['FREEVIDEO_MODEL_ROOT']).expanduser()
    root = installation_root(source, environ)
    try:
        return Path(json.loads((io_path(root) / 'machine.json').read_text(encoding='utf-8'))['model_root']).expanduser()
    except (OSError, ValueError, KeyError, TypeError):
        from .portable import first_places              # an offline installation has no record before its first start
        found = first_places(root)
        return Path(found['model_root']) if found else root / 'models'


@plain_errors
def installation(source=None, environ=None, *, standing=False):
    """(folder, record) of the installation, refused while it is not ready. `standing`: only to read what a request may ask for, or to
    take one that waits its turn: while a setup works on an installation that was ready, the record it began from."""
    from .comfy_launcher_api import repair_hint
    root = installation_root(source, environ)
    try:
        machine = json.loads((io_path(root) / 'machine.json').read_text(encoding='utf-8'))
    except FileNotFoundError as error:
        raise ValueError('FreeVideo setup is missing. ' + repair_hint() + ' Or run setup.cmd (Windows) or setup.sh (Linux) '
                         'in the FreeVideo folder, or set FREEVIDEO_HOME to your existing installation. '
                         'A prepared engine installation is required.') from error
    before = None
    if standing and isinstance(machine, dict) and not machine.get('ready'):
        from . import setup_under_way
        before = setup_under_way.standing(root, machine)
        machine = before or machine
    required = ('root', 'python', 'cache', 'base', 'checkpoint', 'comfy_python',
                'comfy_root', 'vdn_root', 'model_paths', 'model_root', 'encoder')
    if isinstance(machine, dict) and none_installed(machine):
        # An image-only installation has no prepared video model, so no sampling cache.
        required = tuple(k for k in required if k != 'cache')
    if not isinstance(machine, dict) or not machine.get('ready') or any(not machine.get(k) for k in required):
        raise ValueError('FreeVideo setup is incomplete in %s. %s Existing files are reused.' % (root, repair_hint()))
    identity = 'device_identity' if machine.get('device_backend') == 'mps' else 'gpu_uuid'
    if not machine.get(identity):
        raise ValueError('FreeVideo device configuration is missing. ' + repair_hint())
    if resolved(Path(machine['root']).expanduser()) != resolved(root):
        raise ValueError('The FreeVideo installation was moved. Rerun setup in the selected folder.')
    if before is None and not io_path(machine['python']).is_file():       # its environment may be the thing being renewed
        raise ValueError('The FreeVideo Python environment is missing. Rerun setup in %s.' % root)
    from .comfy_environment import executor_device
    device_id = executor_device(environ)
    if device_id:
        from .gpu_pool import enumerate_devices
        env = os.environ if environ is None else environ
        if env.get('CUDA_VISIBLE_DEVICES') != device_id:
            raise ValueError('Executor device binding changed')
        device = next((item for item in enumerate_devices(env) if item.uuid == device_id), None)
        if device is None:
            raise ValueError('Executor device is unavailable')
        machine = on_device(machine, device)
    else:
        from .comfy_environment import stand_in
        other = stand_in(environ)
        if other is not None and machine.get('gpu_uuid'):
            machine = on_device(machine, other)
    return root, plain_data(machine)


def on_device(machine, device):
    """The installation as it is on another of the computer's cards (gpu_pool.Device)."""
    machine = dict(machine, gpu_uuid=device.uuid, gpu_name=device.name)
    if isinstance(machine.get('hardware'), dict):
        hardware = dict(machine['hardware'], gpu_uuid=device.uuid, gpu_name=device.name,
                        capability=device.capability, vram_total=device.total_bytes)
        hardware.pop('vram_free', None)
        machine['hardware'] = hardware
    return machine


def validate_request(prompt, width, height, seconds, seed, *, continue_from=None, frames=None,
                     two_pass=True, preview=False, refine_from=None, media=None, original_audio=False,
                     allow_empty_prompt=False):
    # Only a request the user sent on purpose without a description may leave it empty.
    if not isinstance(prompt, str) or not (prompt.strip() or allow_empty_prompt is True):
        raise InputError('text', 'Enter a prompt describing the video and its audio.')
    if type(seed) is not int or not 0 <= seed <= 2**53 - 1:
        raise InputError('seed', 'Seed must be an integer between 0 and 9007199254740991.')
    if frames is not None:
        from .continuation import part_frames
        part_frames(frames)
    elif isinstance(seconds, bool) or not isinstance(seconds, (float, int)) or not math.isfinite(seconds):
        raise InputError('seconds', 'Duration must be a positive number of seconds.')
    canvas = geometry(width, height, frames=frames, seconds=None if frames is not None else seconds,
                      shortest=frames is not None and continue_from is not None)
    if continue_from is not None:
        from .continuation import validate_path, validate_route
        validate_route(two_pass=two_pass, preview=preview, refine_from=refine_from, media=media,
                       original_audio=original_audio)
        validate_path(continue_from)
    return canvas


class EventTail:
    """Read bounded complete JSON lines; do not hold worker log handles open."""
    def __init__(self, path):
        self.path = Path(path)
        self.offset = 0
        self.identity = None
        self.pending = b''

    def reset(self):
        self.offset = 0
        self.identity = None
        self.pending = b''

    def events(self):
        try:
            with self.path.open('rb') as stream:
                stat = os.fstat(stream.fileno())
                identity = (stat.st_dev, stat.st_ino)
                if identity != self.identity or stat.st_size < self.offset:
                    self.reset()
                self.identity = identity
                stream.seek(self.offset)
                data = stream.read(64 * 1024)
                self.offset += len(data)
        except FileNotFoundError:
            return []
        lines = (self.pending + data).split(b'\n')
        self.pending = lines.pop()
        if len(self.pending) > 64 * 1024:
            self.pending = b''
        result = []
        for line in lines:
            if not line.startswith(b'{'):
                continue
            try:
                event = json.loads(line)
                if isinstance(event, dict):
                    result.append(event)
            except (ValueError, UnicodeError):
                pass
        return result


def preview_state(event):
    """The few facts the page needs to show the newest frame preview, or None."""
    values = {key: event.get(key) for key in ('serial', 'step', 'total', 'frames', 'frame_width', 'frame_height')}
    if any(type(value) is not int or value < 1 or value > 100000 for value in values.values()) or values['frames'] > 16:
        return None
    duration = event.get('duration_ms')  # optional: the playback speed follows the video's length
    if type(duration) is int and 0 < duration <= 86400000:
        values['duration_ms'] = duration
    return values


def preview_update(current, event):
    """The page's frame picture after a frame_preview / frame_preview_clear event."""
    if event.get('event') == 'frame_preview_clear':
        return None
    return preview_state(event) or current


def progress_message(event):
    from .sampling_progress import progress_message as sampling_message
    sampling = sampling_message(event)
    if sampling is not None:
        sampling['timing_phase'] = 'sampling'
        return sampling
    name = event.get('event')
    if name == 'encoder_phase':
        labels = {
            'worker_import': 'Starting text encoder',
            'worker_cuda_setup': 'Preparing text encoder GPU',
            'encoder_torch_import': 'Starting text encoder',
            'encoder_options': 'Starting text encoder',
            'encoder_cuda_setup': 'Preparing text encoder GPU',
            'encoder_path_config': 'Starting text encoder',
            'encoder_native_import': 'Starting text encoder',
            'encoder_media_prepare': 'Preparing reference media',
            'encoder_lookup': 'Checking text encoder cache',
            'encoder_load': 'Loading text encoder',
            'encoder_checkpoint_map': 'Reading text encoder weights',
            'encoder_construct': 'Preparing text encoder model',
            'encoder_tokenize': 'Preparing the prompt and images',
            'encoder_device_load': 'Loading text encoder onto GPU',
            'encoder_page_release': 'Preparing text encoding',
            'encoder_compute': 'Encoding text and images',
            'encoder_oom': 'Releasing encoder weights after insufficient GPU memory',
            'encoder_retry': 'Retrying text encoding with more GPU workspace',
            'encoder_spill': 'Leaving more GPU memory for text encoding',
            'encoder_low_memory': 'Encoding long references',
            'encoder_conditioning_pack': 'Preparing prompt data',
            'keyframe_vae': 'Encoding reference media',
            'media_vae': 'Encoding reference media',
            'encoder_save': 'Saving prompt cache',
        }
        label = labels.get(event.get('stage'))
        return dict(label=label, timing_phase='encoding') if label else None
    if name == 'sampling_plan':
        first, second = event.get('first', {}), event.get('second')
        if event.get('enabled') and event.get('preview'):
            return dict(label='First-pass preview · %d × %d · %d steps' % (first['width'], first['height'], event.get('base_steps', 8)),
                        detail='Run the second pass from the result', sampling_plan=event)
        if event.get('enabled') and second:
            return dict(label='Two-pass · %d × %d → %d × %d · %d + %d steps' %
                        (first['width'], first['height'], second['width'], second['height'],
                         event.get('base_steps', 8), event.get('refine_steps', 3)),
                        detail='Audio is preserved from the first pass', sampling_plan=event)
        return dict(label='Single-pass · %d step%s' % (event.get('base_steps', 8), '' if event.get('base_steps', 8) == 1 else 's'), detail=event.get('reason'), sampling_plan=event)
    if name == 'latent_upscaler_prepare':
        return dict(label='Preparing two-pass upscaler', timing_phase='load')
    if name == 'first_pass_reused':
        done, total = event.get('completed_steps', 8), event.get('total', 11)
        return dict(label='Continuing from the preview' if event.get('source') == 'preview'
                    else 'Using the first pass already done, continuing with the second pass' if event.get('source') == 'stopped_run'
                    else 'Reusing the completed first pass', phase='sampling', stage='first_pass_reused',
                    done=done, total=total, display_fraction=done / total, timing_phase='sampling',
                    estimated_step_seconds=None, step_elapsed_seconds=0., remaining_seconds=None,
                    uniform_remaining_steps=False)
    if name == 'preview_mismatch':
        return dict(label='The preview no longer matches; sampling its first pass again', stage='preview_mismatch')
    if name == 'low_memory_mode':
        return dict(label='Low-memory mode for this GPU', timing_phase='load',
                    low_memory=dict(staging=bool(event.get('staging')), host_outputs=bool(event.get('host_outputs'))))
    if name == 'unified_memory_tight':
        # Mac, before encoding: other applications leave less unified memory
        # than the largest sampling pass needs. The page says it is slower for
        # the whole request.
        return dict(label='Preparing video', timing_phase='load',
                    memory_tight=dict(phase=event.get('phase'), needed_bytes=event.get('needed_bytes'),
                                      allowance_bytes=event.get('allowance_bytes'),
                                      first_pass_steps=event.get('first_pass_steps')))
    if name == 'latent_upscale':
        done, total = event.get('completed_steps', 8), event.get('total', 10)
        return dict(label='Upscaling before the second pass', phase='sampling', stage='latent_upscale',
                    done=done, total=total, display_fraction=done / total, timing_phase='sampling',
                    estimated_step_seconds=None, step_elapsed_seconds=event.get('step_elapsed_seconds', 0.),
                    remaining_seconds=None, uniform_remaining_steps=False)
    if name == 'ram_budget_warning':
        # Kept in resource logs and diagnostics, not in generation progress:
        # crossing a soft estimate while memory is available needs no action.
        return None
    if name == 'compatibility':
        from .compatibility import LEVELS, RECOVERY_SUCCESSES
        level = event.get('level')
        if type(level) is not int or not 1 <= level <= 3:
            return None
        return {'compatibility': dict(level=level,
                                      name_en=LEVELS[level]['en'].split(' · ', 1)[0],
                                      name_zh=LEVELS[level]['zh'].split(' · ', 1)[0],
                                      origin=event.get('origin'),
                                      consecutive_successes=event.get('consecutive_successes', 0),
                                      recovery_successes_required=event.get('recovery_successes_required', RECOVERY_SUCCESSES),
                                      recovery_disabled=event.get('recovery_disabled', False))}
    if name == 'compute_device':
        return {'label': 'Compute device · %s · %s' % (event.get('backend', ''), event.get('name', '')),
                'device': event}
    if name == 'resource_retry':
        retry = event.get('retry') if isinstance(event.get('retry'), dict) else {}
        slept = 'goes_on' in retry and retry.get('slept') is True
        again = retry.get('kind') == 'not_finite'
        return {'phase': 'recovery', 'retry': retry, 'label': 'The last try was interrupted. Retrying.'
                if 'goes_on' in retry and not slept and not again else 'Adjusting memory placement and retrying',
                **({'route_note': SLEPT[retry['goes_on'] is True]} if slept else {'route_note': 'numbers_again'} if again else {})}
    labels = {'encoding_start': 'Encoding prompt', 'encoder_load_start': 'Loading text encoder',
              'encoder_cache_lookup': 'Checking text encoder cache',
              'encoder_cache_hit': 'Reusing text encoder',
              'release_idle_cache': 'Releasing idle models and checking available memory again',
              'encoder_tokenize_start': 'Preparing the prompt and images',
              'encoder_device_load_start': 'Loading text encoder onto GPU',
              'encoder_device_reuse': 'Using text encoder already on GPU',
              'encoder_compute_start': 'Encoding text and images',
              'encoder_oom': 'Releasing encoder weights after insufficient GPU memory',
              'encoder_retry': 'Retrying text encoding with more GPU workspace',
              'conditioning_cache_hit': 'Reusing prompt cache', 'encoder_complete': 'Prompt ready',
              'video_start': 'Loading the video model',
              'decode_resume': 'Reusing completed sampling · retrying video and audio decoding',
              'lora_prepare_start': 'Loading LoRAs',
              'resource_retry': 'Adjusting memory placement and retrying'}
    if name == 'decode_phase':
        return {'label': str(event.get('phase', 'Decoding video and audio')), 'timing_phase': 'decode'}
    if name == 'decode_progress':
        return dict(label='Decoding the video', timing_phase='decode', phase='decode', stage='video',
                    done=event.get('done'), total=event.get('total'), unit='frames',
                    elapsed_seconds=event.get('elapsed_seconds'))
    if name == 'work_progress':
        # Real completed counts inside a long step that otherwise prints nothing.
        group, stage = event.get('group'), event.get('stage')
        done, total, unit = event.get('done'), event.get('total'), event.get('unit')
        if (group not in WORK_LABELS or type(done) is not int or type(total) is not int
                or not 0 <= done <= total or total < 1 or unit not in WORK_UNITS):
            return None
        label = 'Preparing reference media' if stage == 'media_prepare' else WORK_LABELS[group]
        return dict(label=label, timing_phase=group, phase=group, stage=stage,
                    done=done, total=total, unit=unit, elapsed_seconds=event.get('elapsed_seconds'))
    if name == 'media_encode_phase':
        return {'label': str(event.get('phase', 'Encoding input media')), 'timing_phase': 'encoding'}
    if name == 'media_encode_progress':
        done, total = event.get('done'), event.get('total')
        result = dict(label='Encoding image/video references', timing_phase='encoding')
        if type(done) is int and type(total) is int and 0 <= done <= total and total > 0:
            result.update(phase='encoding', stage='media', done=done, total=total, unit='frames',
                          elapsed_seconds=event.get('elapsed_seconds'))
        return result
    if name == 'reference_trimmed':
        return {'label': 'Preparing reference media', 'timing_phase': 'encoding',
                'reference_trimmed': {**{key: event.get(key) for key in ('kind', 'number', 'seconds', 'used_seconds')},
                                      **({'start': event['start']} if event.get('start') else {})}}
    if name == 'prepared_blocks':
        # Old engine logs omitted the total for the pinned 50-block model.
        # Current workers report the actual model length, including the last
        # block when that length is not a multiple of five.
        result = {'label': 'Loading the video model', 'timing_phase': 'load'}
        done, total = event.get('blocks'), event.get('total', 50)
        if type(done) is int and type(total) is int and total > 0 and 0 <= done <= total:
            result.update(done=done, total=total)
        return result
    if name in ('sampling_preset_download', 'reference_assets_download'):
        reference = name == 'reference_assets_download'
        return dict(label='Preparing reference media resources' if reference else 'Preparing sampling preset',
                    timing_phase='load', phase='load', stage='reference_download' if reference else 'preset_download',
                    done=event.get('done_bytes'), total=event.get('total_bytes'),
                    bytes_per_second=event.get('bytes_per_second'), unit='bytes')
    if name == 'model_file_restore':
        return dict(label='Downloading a missing model file', timing_phase='load', phase='load', stage='sources_download',
                    done=event.get('done_bytes'), total=event.get('total_bytes'),
                    bytes_per_second=event.get('bytes_per_second'), unit='bytes')
    if name == 'adaln_sources_download':
        # A step count without published tables, or an FP8 LoRA that changes
        # modulation: the original modulation weights, downloaded once.
        return dict(label='Downloading extra model weights (one-time download)',
                    timing_phase='load', phase='load', stage='sources_download',
                    done=event.get('done_bytes'), total=event.get('total_bytes'),
                    bytes_per_second=event.get('bytes_per_second'), unit='bytes')
    if name == 'loaded':
        return {'label': 'Video model ready', 'timing_phase': 'load'}
    if name == 'decode_resume':
        return {'label': 'Reusing completed sampling · retrying video and audio decoding',
                'timing_phase': 'decode'}
    if name == 'model_load_phase':
        return {'label': str(event.get('phase', 'Loading the video model')), 'timing_phase': 'load',
                **{key: event[key] for key in ('done', 'total') if key in event}}
    if name == 'lora_prepare_start' and event.get('tier') == 'fast2':
        return {'label': 'Loading LoRAs', 'timing_phase': 'load', 'tier': 'fast2'}
    if name == 'lora_prepare':
        return {'label': 'Loading LoRAs', 'timing_phase': 'load',
                **{key: event[key] for key in ('done', 'total', 'fast') if key in event}}
    if name in labels:
        phase = ('encoding' if name.startswith('encoding') or name.startswith('encoder_')
                 or name in ('conditioning_cache_hit', 'release_idle_cache') else
                 'load' if name in ('video_start', 'prepared_blocks', 'lora_prepare_start') else None)
        result = {'label': labels[name]}
        if phase:
            result['timing_phase'] = phase
        return result
    if name == 'freevideo_ui' and event.get('kind') == 'prediction':
        return {'label': event.get('detail') or event.get('label') or 'Resource forecast ready',
                'prediction': event}
    return None


def preview_request(output_directory, relative):
    """The saved request of a finished preview in this output folder, its paths as they are now (moved_works);
    `made_as` is the video's path when it was made."""
    from .moved_works import here, same_work
    if not isinstance(relative, str) or not relative.strip() or on_network(relative):
        raise ValueError('Choose a preview to upscale')
    output_root = Path(output_directory).resolve()
    video = (output_root / relative).resolve()
    try:
        video.relative_to(output_root / 'FreeVideo')
    except ValueError:
        raise ValueError('Choose a FreeVideo preview from this output folder') from None
    path = video.parent / 'comfy-request.json'
    state = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    if (not isinstance(state, dict) or state.get('preview') is not True or state.get('status') != 'complete'
            or not same_work(state.get('output'), video) or not isinstance(state.get('command'), list)
            or 'generate' not in state['command']):
        raise ValueError('This video is not a finished FreeVideo preview')
    if not video.is_file():
        raise ValueError('The preview video is no longer there; generate it again')
    return video, dict(here(state, state['output'], video), output=str(video), made_as=state['output'])


def upscale_command(state, output, video, resources):
    """The preview's own generate arguments, refining it into a new output."""
    tail = state['command'][state['command'].index('generate') + 1:]
    replaced = {'--' + field.replace('_', '-') for field in list(state.get('resources') or {}) + list(resources)}
    arguments, index = [], 0
    while index < len(tail):
        flag = tail[index]
        if flag == '--preview':
            index += 1
            continue
        if flag in replaced or flag == '--out':
            if flag == '--out':
                arguments += ['--out', str(output)]
            index += 2
            continue
        arguments.append(flag)
        index += 1
    for field, reserve in resources.items():
        if reserve is not None:
            arguments += ['--' + field.replace('_', '-'), str(reserve)]
    return arguments + ['--refine-from', str(video)]


def without_upscale(graph, node_id, refine_from):
    import copy
    graph = copy.deepcopy(graph)
    inputs = ((graph.get('prompt') or {}).get(str(node_id)) or {}).get('inputs')
    if isinstance(inputs, dict):
        inputs.update(refine_from='', preview=False)
    for node in (graph.get('workflow') or {}).get('nodes') or []:
        values = node.get('widgets_values')
        if str(node.get('id')) == str(node_id) and isinstance(values, list) and values and values[-1] == refine_from:
            # Preview first and Upscale preview are the node's last two widgets.
            values[-1] = ''
            if len(values) > 1 and type(values[-2]) is bool:
                values[-2] = False
    return graph


def without_work_upscale(graph, node_id, upscale_from):
    """The embedded workflow of an upscaled video names no file of this machine."""
    import copy
    graph = copy.deepcopy(graph)
    inputs = ((graph.get('prompt') or {}).get(str(node_id)) or {}).get('inputs')
    if isinstance(inputs, dict) and 'upscale_from' in inputs:
        inputs['upscale_from'] = ''
    if isinstance(inputs, dict) and 'upscale_to' in inputs:
        inputs['upscale_to'] = ''
    for node in (graph.get('workflow') or {}).get('nodes') or []:
        values = node.get('widgets_values')
        if str(node.get('id')) == str(node_id) and isinstance(values, list) and values:
            # Upscale video and Upscale size are the node's last two widgets (a workflow saved before the size has one).
            if values[-1] == upscale_from:
                values[-1] = ''
            elif len(values) > 1 and values[-2] == upscale_from:
                values[-2:] = ['', '']
    return graph


def argument(arguments, flag, default=None):
    return arguments[arguments.index(flag) + 1] if flag in arguments else default


def work_upscale_media(run, video):
    """The media of a finished video's 1.5x upscale (its own sound, work_upscale.media) and the generate arguments
    that carry it: media.json holds the rows as a request gives them, which the engine reads back and checks
    against the row it computes itself, as on the command line."""
    from .work_upscale import media, request, source
    value = media(None, source(video))
    save(Path(run) / 'media.json', request(value))
    return value, ['--media', str(Path(run) / 'media.json'), '--upscale-from', str(video)]


def upscale_frames(upscale_from, output_directory, *, source=None, environ=None, progress=None, interrupted=None,
                   release_models=None, comfy_metadata=None, kind='4k'):
    """A finished 24 fps video made a new work by frame_upscale, at the 4K size or the quick 1.5x size (kind 'fast'): its
    own description, seed and length, every frame enlarged by the small model, its sound copied as is. A video the person
    brought in ("name [input]") is made larger as it is shown. Returns the new video's path."""
    from .comfy_continuation import optional_text
    from . import frame_upscale
    upscale_from = optional_text(upscale_from)
    own = isinstance(upscale_from, str) and upscale_from.endswith(frame_upscale.UPLOADED)
    if own:
        from . import host
        video, saved = frame_upscale.uploaded(host.folders().get_input_directory(), upscale_from, kind)
    else:
        video, saved = frame_upscale.work_request(output_directory, upscale_from, kind)
    width, height = frame_upscale.target_size(kind, saved['geometry']['width'], saved['geometry']['height'])
    source = Path(source or source_root()).resolve()
    root, machine = installation(source, environ)
    backend = machine.get('device_backend', 'cuda')
    if backend not in ('cuda', 'mps'):
        raise ValueError('Upscaling to 4K needs a graphics card')
    environment = engine_environment(root, source, environ)
    environment.update(FREEVIDEO_HOME=str(root), PYTHONPATH=str(source), PYTHONUNBUFFERED='1',
                       PYTHONUTF8='1', PYTHONIOENCODING='utf-8', NO_COLOR='1')
    for key in ('FREEVIDEO_RUNTIME_LOCK_FD', 'FREEVIDEO_RUNTIME_LOCK_HANDLE'):
        environment.pop(key, None)
    run = Path(output_directory).resolve() / 'FreeVideo' / time.strftime('%Y-%m-%d', time.gmtime()) / uuid.uuid4().hex
    run.mkdir(parents=True, exist_ok=False)
    output = run / 'video.mp4'
    saved_prompt = video.parent / 'prompt.txt'
    (run / 'prompt.txt').write_text(saved_prompt.read_text(encoding='utf-8') if not own and saved_prompt.is_file() else '',
                                    encoding='utf-8')
    canvas = dict(saved['geometry'], width=width, height=height)
    from .wait_log import current as waited
    state = {'status': 'starting', **({'waited': row} if (row := waited()) else {}), 'geometry': canvas, 'seed': saved.get('seed'), 'installation': str(root),
             'output': str(output), 'source': str(source), 'upscaled_work': str(video), 'upscale': kind}
    fallback = pool_fallback()
    if fallback is not None:
        state['multi_gpu_fallback'] = fallback
    if (prompt_id := _request_id()) is not None:
        state['comfy_prompt_id'] = prompt_id
    save(run / 'comfy-request.json', state)
    from .comfy_progress import REPORTS
    report_id = REPORTS.register(output)
    if interrupted_runs.note(state, report_id):
        save(run / 'comfy-request.json', state)
    started = time.monotonic()
    frames = saved['geometry'].get('frames') or 0
    label = 'Upscaling to %d × %d' % (width, height)
    stood = [0.]

    def send(message):
        if not progress:
            return
        # The download is the first twentieth, the frames the rest; the time left follows the frames done.
        done, total = message.get('done'), message.get('total')
        elapsed = time.monotonic() - started
        fraction, remaining = 0., None
        waits = {'card_wait': message['card_wait']} if 'card_wait' in message else {}
        if waits:
            fraction = stood[0]         # where it was: it goes on by itself once other programs leave it room
        elif message.get('downloading') and total:
            fraction = .05 * done / total
        elif message.get('unit') == 'frames' and total:
            fraction = .05 + .95 * done / total
            if done:
                remaining = elapsed / done * (total - done)
        stood[0] = fraction
        progress(dict({key: value for key, value in message.items() if key not in ('downloading', 'card_wait')}, report_id=report_id,
                      label=label if message.get('unit') == 'frames' else message.get('label', label),
                      phase=frame_upscale.STAGE, overall=dict(status='running', estimated=True, fraction=min(fraction, .99),
                      remaining_seconds=remaining, elapsed_seconds=elapsed, **waits)))

    def release():
        # Only when the small model does not fit beside what other requests keep in the GPU.
        if release_models:
            release_models()
        from .encoder_prewarm import IDLE
        from .resident_process import OWNER
        IDLE.stop()
        OWNER.release(frame_upscale.STAGE)
    try:
        send({'label': label, 'done': 0, 'total': frames, 'unit': 'frames'})
        result = frame_upscale.upscale(video, output, root=root, device=backend, python=machine['python'],
                                       environ=environment, progress=send, interrupted=interrupted, release_models=release,
                                       kind=kind, shown=own, card=machine.get('gpu_uuid'))
        if comfy_metadata:
            from .comfy_metadata import embed_comfy_metadata
            state['workflow_in_video'] = embed_comfy_metadata(output, **comfy_metadata)
        seconds = time.monotonic() - started
        canvas = dict(canvas, frames=result['frames'], seconds=result['frames'] / (canvas.get('fps') or 24))
        state.update(status='complete', geometry=canvas, request_seconds=seconds, frame_upscale=result)
        from .upscale_estimate import remember
        remember(root, kind, _estimate_hardware(machine), (saved['geometry']['width'], saved['geometry']['height']),
                 (width, height), result['frames'], seconds)
        # success: the library and the edit view list a creation only with it, as for every generated video.
        save(output.with_suffix('.request.json'), dict(success=True, geometry=canvas, request_seconds=seconds,
             output_frames=result['frames'],
             upscaled_work=str(video), frame_upscale=result,
             video=dict(torch_peak_reserved_bytes=result.get('torch_peak_reserved_bytes'))))
        if progress:
            progress({'label': 'Video + audio saved', 'phase': 'complete', 'done': result['frames'], 'total': result['frames'],
                      'unit': 'frames', 'report_id': report_id,
                      'overall': dict(status='complete', fraction=1., remaining_seconds=0., elapsed_seconds=seconds)})
        return output
    except BaseException as error:
        cancelled = isinstance(error, KeyboardInterrupt) or type(error).__name__ in ('InterruptProcessingException', 'CancelledError')
        state.update(status='cancelled' if cancelled else 'failed', error=repr(error))
        if getattr(error, 'code', None):
            state['error_code'] = error.code
        raise
    finally:
        state['bridge_seconds'] = time.monotonic() - started
        save(run / 'comfy-request.json', state)
        from .support_report import write as write_debug
        write_debug(output, bridge=state)


def _estimate_hardware(machine):
    """The card as upscale_estimate looks it up (stage_estimate's hardware fields, its name as capabilities reads it)."""
    from .upscale_estimate import card_name
    observed = machine.get('hardware') if isinstance(machine.get('hardware'), dict) else {}
    return dict(gpu_name=card_name(machine), os=observed.get('system') or machine.get('system'))


def engine_environment(root, source, environ=None):
    if sys.platform == 'darwin':
        from .macos_bootstrap import environment
    else:
        from .triton_compat import environment
    return dict(environment(root, isolated_environment(root, source, environ)), PYTHONSAFEPATH='1')


def _request_id():
    """The id /prompt gave the video being made here; None for a long video's part or a run of the job store."""
    from .job_record import running
    identity = (running() or {}).get('id')
    return identity if isinstance(identity, str) and 0 < len(identity) <= 128 else None


def pool_fallback():
    """Why FreeVideo generates on one card although the launcher started it for several: the fixed reason, the cards
    the last read found and how many reads were made (engine_pool._single); None otherwise."""
    from . import host
    value = getattr(host.server(load=False), '_freevideo_pool_fallback', None)
    return dict(value) if isinstance(value, dict) else None


def request_level(fast_mode, base_steps, two_pass, refine_steps, step_cache, upscale_factor):
    """The Quality level these settings are, or None for a custom plan."""
    from .tiers import name_for
    return 'fast' if fast_mode is not None else name_for(base_steps, two_pass, refine_steps, step_cache,
                                                        mac=sys.platform == 'darwin', upscale=upscale_factor)


def request_choice(fast_mode, base_steps, two_pass, refine_steps, step_cache, upscale_factor, shown=None):
    """The Quality level a request runs at, with the time the page showed beside Generate, for its report."""
    from .diagnostic_resources import choice
    level = request_level(fast_mode, base_steps, two_pass, refine_steps, step_cache, upscale_factor)
    return choice(dict(shown if isinstance(shown, dict) else {}, level=level or 'custom'))


# The computer slept while the video was made, and it is made on: from its saved steps, or from the beginning.
SLEPT = {True: 'slept_goes_on', False: 'slept_again'}

RUN_FOLDER = re.compile(r'FreeVideo/\d{4}-\d\d-\d\d/[0-9a-f]{32}/video\.mp4')


def stopped_run(output_directory, relative):
    """The folder of a run of the same request that stopped, named by the run_folder it reported, or None when
    there is nothing to continue (never started, removed, or not a run folder right under this output folder)."""
    if not isinstance(relative, str) or not RUN_FOLDER.fullmatch(relative):
        return None
    root = Path(output_directory).resolve()
    run = root / relative.rsplit('/', 1)[0]
    if run.is_symlink() or not run.is_dir() or run.resolve() != run:
        return None
    return run


def _same_request(run, prompt, seed, canvas):
    """The stopped run was made from these words, this seed and this size and length (what the folder recorded
    when it started)."""
    try:
        state = json.loads((run / 'comfy-request.json').read_text(encoding='utf-8'))
        shape = lambda value: {key: value.get(key) for key in ('width', 'height', 'frames')} if isinstance(value, dict) else None
        return (isinstance(state, dict) and state.get('seed') == seed and shape(state.get('geometry')) == shape(canvas)
                and (run / 'prompt.txt').read_text(encoding='utf-8') == prompt)
    except (OSError, ValueError):
        return False


def model_file_not_found(machine, run):
    """Whether the worker of `run` stopped because a file or folder of the prepared video model was not found
    (model_manifest.missing_in). Its error crosses processes as text: the report's message and the tails of its logs.
    Read only after a failed run."""
    cache = machine.get('cache')
    if not cache:
        return False   # an image-only installation
    from . import model_manifest
    from .failure_details import _read
    texts = []
    try:
        report = json.loads(_read(run / 'video.request.json', 512 * 1024) or '{}')
        if isinstance(report, dict):
            texts += [value for value in (report.get('error_message'), report.get('error')) if isinstance(value, str)]
    except ValueError:
        pass
    texts += [_read(run / name, 64 * 1024, tail=True) for name in ('generate.log', 'video.engine.log')]
    return model_manifest.missing_in(cache, '\n'.join(texts))


# When a prepared model was last read whole and found right: the Light run after a Fast one that went wrong does not
# read it again.
_MODEL_WHOLE, MODEL_WHOLE_SECONDS = {}, 3600.


def calculation_not_finite(run):
    """Whether the worker of `run` gave up because its numbers were not finite, on PyTorch's own kernels too
    (adaptive.execute_attempts). Read only after a failed run."""
    from .failure_details import _read
    try:
        report = json.loads(_read(run / 'video.request.json', 4 * 2**20) or '{}')
        last = report['resource_attempts'][-1]
        return last['failure']['kind'] == 'not_finite'
    except (ValueError, KeyError, IndexError, TypeError):
        return False


def read_model_files(machine, *, interrupted, send):
    """The prepared video model read whole, after a run whose calculation went wrong: ('whole', {}), ('damaged',
    {name: catalog row}), or ('not_checked', {}) for an image-only installation, a folder FreeVideo did not download, or
    files that could not be looked at. A stop raises as it is."""
    cache = machine.get('cache')
    if not cache:
        return 'not_checked', {}
    if time.monotonic() - _MODEL_WHOLE.get(str(cache), -math.inf) <= MODEL_WHOLE_SECONDS:
        return 'whole', {}
    from . import model_manifest
    said = [-1]

    def reading(done, total):
        percent = 100 * done // max(1, total)
        if percent != said[0]:
            said[0] = percent
            send(dict(label='Checking the model files', timing_phase='load', phase='load', stage='model_check',
                      done=done, total=total, unit='bytes'))
    try:
        wrong = model_manifest.damaged(cache, progress=reading, interrupted=interrupted)
    except (OSError, ValueError, KeyError, TypeError) as error:
        logging.warning('[FreeVideo] Could not read the model files: %s', error)
        return 'not_checked', {}
    if wrong is None:
        return 'not_checked', {}
    if not wrong:
        _MODEL_WHOLE[str(cache)] = time.monotonic()
    return ('damaged' if wrong else 'whole'), wrong


def repair_model_files(machine, *, root, environ, interrupted, send, before_run=False, damaged=None):
    """Download again the prepared video model's files that are missing or have another size (model_manifest.repair):
    names and sizes only, so a complete model costs a few stats. Called before a generation (before_run), and after a
    run stopped on a missing file of the model (model_file_not_found), when the caller makes the same request once
    more. `damaged`: files read_model_files found, to replace as well. Returns what was done, or None for an image-only installation, a folder FreeVideo did not download, or
    nothing to fetch. A download that cannot be made raises the model-files error; a stop raises as it is. The check
    itself never stops a generation: when it cannot look, the request goes on as before."""
    cache = machine.get('cache')
    if not cache:
        return None   # an image-only installation
    from . import model_manifest
    try:
        missing = model_manifest.incomplete(cache)
        if damaged and missing is not None:
            missing = {**missing, **damaged}
    except (OSError, ValueError, KeyError, TypeError) as error:
        logging.warning('[FreeVideo] Could not check the model files: %s', error)
        return None
    if not missing:
        return None
    logging.warning('[FreeVideo] %s; downloading %d missing or incomplete model files again (for example %s).',
                    'Model files are missing before the generation' if before_run
                    else 'The calculation went wrong' if damaged
                    else 'The run stopped on a missing model file', len(missing), sorted(missing)[0])

    def progress(done, total, speed):
        event = dict(event='model_file_restore', done_bytes=done, total_bytes=total, bytes_per_second=speed)
        send(progress_message(event), event)
    done = model_manifest.repair(cache, progress=progress, interrupted=interrupted, root=root, environ=environ,
                                 missing=missing)
    return dict(done, names=sorted(missing)[:10])


def _finished(output):
    try:
        report = json.loads(output.with_suffix('.request.json').read_text(encoding='utf-8'))
        return report.get('success') is True and output.is_file() and output.stat().st_size > 0
    except (OSError, ValueError, AttributeError):
        return False


# What the node's Upscale size, a text input, may name; empty means an ordinary generation.
UPSCALE_SIZES = ('4k', 'fast')


def generate(prompt, width, height, seconds, seed, output_directory, *,
             source=None, environ=None, metadata=None, progress=None, interrupted=None,
             release_models=None, export_inputs=None, two_pass=True, encoder_prewarm=None,
             force_regenerate=False, base_steps=8, refine_steps=3, comfy_metadata=None,
             prompt_rewrite_report=None, preview=False, refine_from=None, report_extra=None,
             continue_from=None, frames=None, first_frame_reference=False, voice_reference=False, hide_tail=False,
             step_cache=None, upscale_factor=2, allow_empty_prompt=False, upscale_from=None, upscale_to=None,
             fast_mode=None, shown_estimate=None, resume_run=None, region_edit=None, after_fast=None,
             model='', model_lora='', model_sparse=None, attention=None, any_first=False, chosen=None, not_used=None, step_rule=None):
    # chosen: (the quality level the request names, which choice of it that was), not_used: {name, why} of an acceleration that was chosen
    # and is not used (levels.not_used), both for the record of the video (accel_record).
    asked_of = chosen
    from .accel_record import request as acceleration_request
    received = dict(two_pass=two_pass, base_steps=base_steps, refine_steps=refine_steps, upscale_factor=upscale_factor,
                    step_cache=step_cache, fast_mode=fast_mode, attention=attention, model=model, model_lora=model_lora,
                    model_sparse=model_sparse, step_rule=step_rule)
    from .comfy_environment import NOT_DISPATCHED, control_process
    # Not only under the first `continue_from` check: the second pass of a preview takes continue_from from the
    # preview's saved command further down, and the checks after that use this name too.
    from .continuation import validate_route
    if control_process(environ):
        raise RuntimeError(NOT_DISPATCHED)
    if upscale_to not in (None, '', *UPSCALE_SIZES):
        raise ValueError('Upscale size must be 4k or fast')
    if upscale_to:
        # The 4K size and the quick 1.5x size: a small frame-wise model, not a generation (frame_upscale).
        return upscale_frames(upscale_from, output_directory, source=source, environ=environ, progress=progress,
                              interrupted=interrupted, release_models=release_models, comfy_metadata=comfy_metadata,
                              kind=upscale_to)
    from .tiers import STEP_CACHES, attention as attention_pair, step_cache_known
    from .two_pass import SCALES
    attention = attention_pair(attention)
    if upscale_factor not in SCALES:
        raise ValueError('Upscale factor must be one of ' + ', '.join('%g' % value for value in SCALES))
    if step_cache == 'none':
        step_cache = None
    if not step_cache_known(step_cache):
        raise ValueError('Step cache must be none, ' + ', '.join(c for c in STEP_CACHES if c))
    if step_cache not in STEP_CACHES and not refine_from:       # a second pass has none: what its first one was made with does not matter
        from .plugin_pieces import there
        if not there(step_cache):
            raise ValueError('The plugin that brings this acceleration is not turned on, or is another version now')
    if step_rule and not refine_from:
        from .plugin_pieces import there
        if not there(step_rule):
            raise ValueError('The plugin that brings this acceleration is not turned on, or is another version now')
    if type(first_frame_reference) is not bool:
        raise ValueError('First-frame reference must be a boolean')
    if type(voice_reference) is not bool:
        raise ValueError('Voice reference must be a boolean')
    if type(hide_tail) is not bool:
        raise ValueError('Hide tail must be a boolean')
    if continue_from is not None:
        validate_route(two_pass=two_pass, preview=preview, refine_from=refine_from)
    if type(two_pass) is not bool:
        raise ValueError('Two-pass generation must be a boolean')
    if type(force_regenerate) is not bool:
        raise ValueError('Force regeneration must be a boolean')
    if type(preview) is not bool:
        raise ValueError('Preview must be a boolean')
    from .comfy_continuation import optional_text
    refine_from = optional_text(refine_from)
    refine_from = refine_from if isinstance(refine_from, str) and refine_from.strip() else None
    # The quality level these settings are, kept with the request; a custom plan names none. A preview's second pass
    # keeps the one of its preview.
    level = request_level(fast_mode, base_steps, two_pass, refine_steps, step_cache, upscale_factor)
    upscale = model_of = None
    if refine_from:
        # An upscale continues the preview's own request: its prompt, seed,
        # canvas, steps and inputs, not whatever the editor shows now.
        upscale = preview_request(output_directory, refine_from)
        _, previous = upscale
        from .comfy_library import second_pass_of, working_used
        made = second_pass_of(output_directory, *upscale)
        if made is not None:
            # Its second pass is saved, and what it was made from is gone since; the same request again is that video.
            if progress:
                progress({'label': 'Reused previous result', 'phase': 'complete', 'result_cache_hit': True})
            return made
        from .preview import first_pass_kept as kept
        first_pass_kept = kept(upscale[0])
        working_used(upscale[0])
        arguments = previous['command'][previous['command'].index('generate') + 1:]
        level = previous.get('level')
        prompt = (Path(previous['output']).parent / 'prompt.txt').read_text(encoding='utf-8')
        width, height = previous['geometry']['width'], previous['geometry']['height']
        seconds, seed = previous['geometry']['seconds'], previous['seed']
        two_pass, preview = True, False
        # A continued preview's second pass continues the same video the same way.
        continue_from = argument(arguments, '--continue-from')
        continue_from = None if continue_from is None else Path(continue_from)
        frames = int(argument(arguments, '--frames')) if '--frames' in arguments else None
        first_frame_reference = '--first-frame-reference' in arguments
        voice_reference = '--voice-reference' in arguments
        base_steps = int(argument(arguments, '--base-steps', 8))
        refine_steps = int(argument(arguments, '--refine-steps', 3))
        # The second pass enlarges what the preview really sampled. Previews of earlier versions were all sampled for 2x,
        # whatever their level: their command has no factor.
        factor = float(argument(arguments, '--upscale-factor', 2))
        upscale_factor = 2 if factor == 2 else factor
        # The second pass never uses a step cache; the preview's own command keeps its flag.
        step_cache = argument(arguments, '--step-cache')
        # And it is made with the model of its first pass, whatever is chosen now.
        model_of, model_sparse = arguments, previous.get('model_sparse')
        any_first = '--any-first-pass' in arguments
        attention = argument(arguments, '--attention')      # the same video is gone on with
        step_rule = argument(arguments, '--step-rule')
        if step_rule:
            from .plugin_pieces import there
            step_rule = step_rule if there(step_rule) else None     # its plugin went since: the second pass is made without it
        # The preview's own permission for an empty prompt travels with its saved request.
        allow_empty_prompt = allow_empty_prompt or '--allow-empty-prompt' in arguments
    upscale_from = optional_text(upscale_from)
    work = None
    if isinstance(upscale_from, str) and upscale_from.strip():
        # A finished video made larger by one step: its own description, seed and length,
        # its frames as the first pass and its own sound used as is (work_upscale).
        if upscale or preview or continue_from is not None:
            raise ValueError('An upscale of a finished video is a request of its own')
        from .work_upscale import PLAN, size as upscaled_size, work_request
        work = work_request(output_directory, upscale_from)
        saved = work[0].parent / 'prompt.txt'
        prompt = saved.read_text(encoding='utf-8') if saved.is_file() else ''
        allow_empty_prompt = allow_empty_prompt or not prompt.strip()
        width, height = upscaled_size(work[1]['geometry']['width'], work[1]['geometry']['height'])
        seconds, seed = work[1]['geometry']['seconds'], work[1]['seed']
        two_pass, upscale_factor, base_steps, refine_steps, step_cache = (PLAN[k] for k in ('two_pass', 'upscale_factor', 'base_steps', 'refine_steps', 'step_cache'))
        frames, first_frame_reference, voice_reference, hide_tail = None, False, False, False
    staged = bool(preview or upscale or work)
    from .refine_schedule import UPSCALE
    schedule = UPSCALE if work else None
    if fast_mode is not None:
        from . import fast_tier
        two_pass, base_steps, refine_steps = fast_tier.bridge_steps(fast_mode, preview=preview, refine_from=refine_from,
            continue_from=continue_from, upscale_from=upscale_from, step_cache=step_cache, upscale_factor=upscale_factor)
    from .preview import validate_flags
    # An acceleration LoRA may be made for another count than 8, and a level may have one; the record is read further down.
    validate_flags(preview, upscale, two_pass, None if model_lora or any_first else base_steps)
    from .two_pass import level_steps, validate_steps
    validate_steps(base_steps, refine_steps, two_pass)
    canvas = validate_request(prompt, width, height, seconds, seed, continue_from=continue_from, frames=frames,
                              allow_empty_prompt=allow_empty_prompt)
    source = Path(source or source_root()).resolve()
    root, machine = installation(source, environ)
    from . import chosen_model
    if model_of is not None:
        model, model_lora = chosen_model.names(machine, model_of)
    elif fast_mode is not None and chosen_model.is_own(machine):
        raise ValueError('The fastest mode was trained for other weights than these')
    elif not model or model == chosen_model.OWN:                # the fastest mode and an upscale keep to its own weights
        model, model_lora = chosen_model.usual(machine, own=bool(model or fast_mode or work))
    machine, model_arguments = chosen_model.choose(machine, model, model_lora)
    from . import video_needs
    video_needs.check(root, machine)
    made_for, own_points = chosen_model.made_for(model_arguments), chosen_model.own_points(model_arguments)
    any_first = any_first is True and two_pass and not model_arguments and machine.get('device_backend') != 'mps' and level_steps(None, base_steps) is not None
    made_for = level_steps(made_for, base_steps, any_first)
    validate_flags(preview, upscale, two_pass, base_steps, made_for)
    if model_arguments and fast_mode is not None:
        raise ValueError('The fastest mode was trained for other weights than these')
    if '--renoise' in model_arguments:
        step_rule = None            # steps of that LoRA are a rule of their own (step_grid.check_options); the record says it was left out
    # model_sparse False: this request leaves the sparse attention of its model out, though it is installed.
    sparse = None if model_sparse is False else chosen_model.sparse(machine, model)
    continuation = None

    def check_ending():
        from .continuation_tail import check
        from .two_pass import sampling_canvas
        check(continue_from, sampling_canvas(canvas, staged=staged)[0])

    if machine.get('device_backend') == 'mps':
        attention = step_rule = None            # a Mac's engine has one of each, whatever a stack from another computer names
    if step_cache == 'fbcache' and machine.get('device_backend') == 'mps':
        # Only the audio-video EasyCache is ported to Mac: the request samples every step,
        # and its identity is that of the same request without a cache.
        logging.warning('[FreeVideo] The first-block cache is not available on Mac yet; sampling every step.')
        step_cache = None
    if continue_from is not None:
        validate_route(preview=preview, refine_from=refine_from, backend=machine.get('device_backend', 'cuda'))
        from .continuation import MISSING, prepare, restore_snapshot, summary
        from .two_pass import sampling_canvas
        # A continuation takes no media, so its sampled size is known here; the snapshot
        # of the previous segment was written for that canvas, not for the requested size.
        started = sampling_canvas(canvas, staged=staged)[0]
        preview_encoded = False
        if upscale:
            from .preview import continuation_snapshot, source as preview_source
            snapshot, digest, preview_encoded = continuation_snapshot(preview_source(upscale[0]), continue_from)
            continuation = restore_snapshot(snapshot, digest, started)
        else:
            try:
                continuation = prepare(continue_from, started, directory=root / 'continuations')
            except ValueError as error:
                if str(error) != MISSING:
                    raise
                # A video with no stored context (single-pass, an earlier version, a replaced file) is
                # continued from its own ending, which the engine reads and encodes. Only a video whose
                # ending cannot be used stops here, before anything is loaded.
                check_ending()
    # The engine decides the same way from the same record: whether the film's first frame is there to use.
    # An ending encoded from the file has no first frame of the film to give.
    anchored = False
    if continue_from is not None and continuation is not None and first_frame_reference and not preview_encoded:
        from .continuation import chain_first_frame_picture
        try:
            anchored = chain_first_frame_picture(continuation, continue_from) is not None
        except ValueError:
            pass
    environment = engine_environment(root, source, environ)
    environment.update(FREEVIDEO_HOME=str(root), PYTHONPATH=str(source), PYTHONUNBUFFERED='1',
                       PYTHONUTF8='1', PYTHONIOENCODING='utf-8', NO_COLOR='1', FREEVIDEO_UI_EVENTS='1')
    # The GPU monitor counts this process's other children (prompt model, pictures, music) as FreeVideo's own work.
    environment['FREEVIDEO_HOST_PID'] = str(os.getpid())
    for key in ('FREEVIDEO_RUNTIME_LOCK_FD', 'FREEVIDEO_RUNTIME_LOCK_HANDLE'):
        environment.pop(key, None)
    # No placement or capacity override, and attention only where the request names it: managed CLI uses the
    # installation's explicit caps, otherwise its live automatic policy.
    from .resource_settings import read as read_resources
    resources = read_resources(root, backend=machine.get('device_backend', 'cuda'))
    # A run of this same request that stopped is gone on with (stopped_run); a continuation and an upscale start anew. The
    # engine of a Mac takes only a folder of its own: it goes on in a new one from the passes finished there (macos_resume).
    request_identity = None
    text_only = export_inputs is None or getattr(export_inputs, 'text_only', False) is True
    goes_on = not (force_regenerate or preview or upscale or work or continue_from is not None)
    mac = machine.get('device_backend') == 'mps'
    def identified(**media):
        from .output_settings import command_option
        from .result_cache import _file
        try:
            if region_edit is not None:
                # The part to redraw by its content: the edit view cuts it out again for every press.
                media['region'] = dict(region_edit, clip=_file(region_edit['clip'], content=True))
            return stopped_text.identity(source, prompt=prompt, width=width, height=height, seconds=seconds,
                frames=frames, seed=seed, base_steps=base_steps, refine_steps=refine_steps, step_cache=step_cache,
                two_pass=bool(two_pass), fast_mode=fast_mode,
                upscale_factor=upscale_factor, hide_tail=bool(hide_tail), allow_empty_prompt=allow_empty_prompt is True,
                resources=resources, output=command_option(root), python=machine['python'], root=str(root),
                **({'model': [model, model_lora, *model_arguments]} if model else {}),
                **({'attention': attention} if attention else {}), **({'any_first': True} if any_first else {}),
                **({'sparse_attention': sparse} if sparse else {}), **media)
        except (OSError, ValueError, KeyError, TypeError):
            return None
    if goes_on and text_only:
        request_identity = identified()
    run = stopped_run(output_directory, resume_run) if resume_run else None
    if run is not None and (_finished(run / 'video.mp4') or not _same_request(run, prompt, seed, canvas)):
        # A finished work is never written into, nor handed back without the full request check (the saved-result
        # lookup below does that); another request's folder (a new seed, other words or size) is not continued.
        # A new folder then. What the engine continues from is checked again against the whole request.
        run = None
    look_for = macos_resume.find if mac else stopped_text.find
    if mac and run is not None and not macos_resume.kept(run):
        run = None
    if run is None and request_identity:
        # No folder was named: a stopped run of this identical text-only request, if there is one.
        run = look_for(output_directory, request_identity)
    stopped, run = (run, None) if mac else (None, run)
    resuming = run is not None
    stopped_before = None
    if resuming:
        stopped_before = stopped_text.said(run)
        stopped_text.set_aside(run)
    else:
        run = Path(output_directory).resolve() / 'FreeVideo' / time.strftime('%Y-%m-%d', time.gmtime()) / uuid.uuid4().hex
        run.mkdir(parents=True, exist_ok=False)
    output = run / 'video.mp4'
    if prompt_rewrite_report:
        from .prompt_vlm.receipt import attach
        attach(root, prompt_rewrite_report, run)
    (run / 'prompt.txt').write_text(prompt, encoding='utf-8')
    from .page_state import write as page_write
    page_write(run)
    if metadata is not None:
        save(run / 'workflow.json', metadata)
    command = [machine['python'], '-B', '-m', 'freevideo_engine.managed', '--root', str(root),
               'generate', *model_arguments, '--prompt-file', str(run / 'prompt.txt'), '--out', str(output),
               '--width', str(width), '--height', str(height), '--seconds', str(seconds), '--seed', str(seed),
               '--two-pass' if two_pass else '--no-two-pass',
               '--base-steps', str(base_steps), '--refine-steps', str(refine_steps)]
    if any_first:
        command.append('--any-first-pass')
    if resuming:
        command.append('--resume-run')
    elif stopped is not None:
        command += ['--stopped-run', str(stopped)]
    if allow_empty_prompt is True:
        command.append('--allow-empty-prompt')
    if step_cache is not None:
        command += ['--step-cache', step_cache]
    if step_rule and fast_mode is None and work is None:
        command += ['--step-rule', step_rule]
    if attention is not None:
        command += ['--attention', attention]
    if fast_mode is not None:
        # The folder the engine process resolves, as the page's download does (fast_pack.model_folder). Before queueing, so a
        # missing file is named at once.
        fast_tier.files(engine_model_root(source, environment))
        command += ['--fast-mode', fast_mode]
    if two_pass and upscale_factor != 2:
        command += ['--upscale-factor', '%g' % upscale_factor]
    if region_edit is not None:
        command += ['--region-edit', json.dumps(region_edit)]
    if frames is not None:
        position = command.index('--seconds')
        command[position:position + 2] = ['--frames', str(frames)]
    if continue_from is not None:
        command += ['--continue-from', str(continue_from)]
        if first_frame_reference:
            command.append('--first-frame-reference')
        if voice_reference:
            command.append('--voice-reference')
        if continuation is not None and not upscale:
            from .continuation import persist_snapshot, remove_snapshot
            if resuming:
                # The stopped run's copy of the same request's ending; written again, read-only.
                remove_snapshot(run / 'continuation-source.safetensors')
            continuation = persist_snapshot(continuation, run / 'continuation-source.safetensors')
            command += ['--continuation-snapshot', continuation['snapshot'],
                        '--continuation-snapshot-sha256', continuation['snapshot_sha256']]
    if upscale:
        command = command[:command.index('generate') + 1] + upscale_command(upscale[1], output, upscale[0], resources)
    else:
        for field, reserve in resources.items():
            if reserve is not None:
                command += ['--' + field.replace('_', '-'), str(reserve)]
        if preview:
            command.append('--preview')
        elif continue_from is None:
            from .output_settings import command_option
            command += command_option(root)
    if hide_tail and '--hide-tail' not in command:
        command.append('--hide-tail')
    from .wait_log import current as waited
    state = {'status': 'starting', **({'waited': row} if (row := waited()) else {}), 'geometry': canvas, 'seed': seed, 'installation': str(root),
             'command': command, 'output': str(output), 'source': str(source), 'resources': resources}
    if level is not None:
        state['level'] = level
    # For the page (stopped_run.goes_on). Sent again, one that Light made in place of the Fast level, or without the chosen set, first
    # tries that once more, and one that waited while another set was chosen takes the new one: neither is said to go on.
    if goes_on and not after_fast and stopped_text.chosen_as_now(root, (asked_of or (None, ''))[1]):
        try:
            state['made_by'] = stopped_text.made_by(source, root, machine, resources)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    if request_identity:
        state['request_identity'] = request_identity
    if stopped is not None:
        state['resumed_from'] = stopped.name
    fallback = pool_fallback()
    if fallback is not None:
        state['multi_gpu_fallback'] = fallback
    # The id of the request that made this work, so deleting the work also removes the history's record of it.
    if (prompt_id := _request_id()) is not None:
        state['comfy_prompt_id'] = prompt_id
    if after_fast:
        # Why the Fast level or the chosen set did not finish: this run makes the same video with Light, or without the set (fast_fallback).
        state['after_fast'] = after_fast
    if model and model_sparse is False:
        state['model_sparse'] = False       # its command names none either way for a length it is not used at (accel_use._made_with)
    if preview:
        state['preview'] = True
    if upscale:
        state['upscaled_preview'] = str(upscale[0])
    if work:
        state['upscaled_work'] = str(work[0])
    from .diagnostic_resources import encoder_prewarm as prewarm_summary
    state['encoder_prewarm'] = prewarm_summary(encoder_prewarm)
    chosen = request_choice(fast_mode, base_steps, two_pass, refine_steps, step_cache, upscale_factor, shown_estimate)
    if chosen:
        state['choice'] = chosen
    from . import accel_record
    noted = accel_record.begin(root, run, asked_of, previous=upscale[0] if upscale else None,
                               before=previous.get('accel') if upscale else None,
                               request=None if upscale else acceleration_request(**received), not_used=not_used)
    if noted is not None:
        state['accel'] = noted
    save(run / 'comfy-request.json', state)
    started = time.monotonic()
    try:
        whole_progress = WholeVideoProgress.for_request(machine, canvas, output_directory,
            base_steps=base_steps, refine_steps=refine_steps, two_pass=two_pass,
            preview=preview, upscale=bool(upscale) and first_pass_kept, encoder_prewarm=state['encoder_prewarm'],
            step_cache=None if upscale else step_cache, upscale_factor=upscale_factor, fast=fast_mode,
            made_for=made_for, lora=chosen_model.lora_file(model_arguments) or model or None)    # a model as published: its name, which no run is found for
    except Exception:
        # A progress estimate cannot prevent generation, even without its parameters.
        try:
            whole_progress = WholeVideoProgress()
        except Exception:
            whole_progress = _PlainProgress()
    whole_progress = _SafeProgress(whole_progress)
    # The same request as the last one that finished (its size, length, steps and modes): that one's sampling plan and
    # what the resident worker has kept since stand for this one from its first message, so a warm request is not first
    # shown a cold one's time left (acceptance M2); the plan and the decisions read below confirm or correct them.
    early_settings = json.dumps(dict(fast=fast_mode, canvas={key: canvas.get(key) for key in ('width', 'height', 'frames')},
                                     steps=[base_steps, refine_steps, bool(two_pass)], step_cache=step_cache,
                                     scale=upscale_factor, preview=bool(preview), upscale=bool(upscale),
                                     **({'model': model_arguments} if model_arguments else {}),
                                     **({'attention': attention} if attention else {}), **({'any_first': True} if any_first else {})),
                                sort_keys=True, default=str)
    if fast_mode is None and _LAST_ENGINE.get('early') == early_settings:
        whole_progress.configure(plan=_LAST_ENGINE.get('plan'), sampled=_LAST_ENGINE.get('sampled'), kept=_kept_so_far())
    from .comfy_progress import REPORTS
    report_id = REPORTS.register(output)
    if interrupted_runs.note(state, report_id):
        save(run / 'comfy-request.json', state)
    frame_state = [None]
    failure = None
    from .resident_process import OWNER as KEPT
    from .run_still import Card, Told
    process, card = None, Card(machine.get('gpu_uuid'))
    # The engine this run starts, and the worker kept between runs, which is started by this program instead.
    told = Told(lambda: [each.pid for each in (process, KEPT.process) if each is not None], card,
                kept=lambda: goes_on and (macos_resume.kept if mac else stopped_text.anything_kept)(run))
    sampled_to, latest = {}, {}
    def send_progress(message, event=None):
        told.heard(message)
        if message.get('phase') == 'sampling':
            sampled_to.update({key: message[key] for key in ('done', 'total') if type(message.get(key)) is int})
        if progress:
            value = told.on(whole_progress.annotate(dict(message, report_id=report_id), event=event))
            if message.get('phase') in ('sample_finalize', 'decode') or message.get('timing_phase') in ('decode', 'encoding'):
                frame_state[0] = None
            if frame_state[0] is not None:
                value = dict(value, frame_preview=frame_state[0])
            latest.clear()
            latest.update(value)
            progress(value)
    from .result_cache import ResultCache, made_of, request_key, inspect_bounded
    cache = ResultCache(output_directory)
    cache_key = None
    tails = [EventTail(run / name) for name in ('generate.log', 'video.encoding.log', 'video.engine.log', 'video.lora.log')]
    def poll():
        if interrupted:
            interrupted()
        for index, tail in enumerate(tails):
            for event in tail.events():
                if index == 0 and event.get('event') == 'resource_retry':
                    tails[2].reset()
                if event.get('event') in ('frame_preview', 'frame_preview_clear'):
                    frame_state[0] = preview_update(frame_state[0], event)
                    continue
                message = progress_message(event)
                if message:
                    send_progress(message, event)
                else:
                    told.heard()
                    whole_progress.observe(event)
        told.look()
        stood = told.record()
        if stood:
            state['stood_still'] = stood
            try:
                save(run / 'comfy-request.json', state)
            except Exception:   # only for the report: a full disk or a file held by another program ends no run
                pass
        heartbeat = whole_progress.heartbeat()
        if progress and heartbeat:
            progress(told.on(heartbeat))
    model_name = _LAST_ENGINE['making'] = model or 'vdn'         # as accel_record says it
    card_wait = None

    def short_of_card():
        """Where the run stopped for want of the card's memory with the least it can take; None for every other end."""
        try:
            return None if mac else stopped_text.memory_stop(run, estimated=True, **sampled_to)
        except Exception:       # then it ends as it did
            logging.warning('FreeVideo could not tell where the video stopped.', exc_info=True)
            return None

    def room_again(stop):
        """Whether the same run goes on from what it kept: at once, or when other programs have given the card's memory back."""
        nonlocal card_wait, started
        from .card_wait import AGAIN, CANCELLED, Wait
        from .comfy_environment import executor_device
        from .resident_process import OWNER
        if card_wait is None:
            card_wait = Wait(executor_device(environment) or machine.get('gpu_uuid'), 'video')
        # What we keep of models ourselves is no reason to wait; meanwhile the card is free for other work of ours.
        OWNER.release('card_memory')
        OWNER.active = False
        where = {'at': stop['at'], **{key: stop[key] for key in ('step', 'total') if key in stop}}

        def said(seconds):
            if not state.get('waiting_card'):
                state['waiting_card'] = True
                try:
                    save(run / 'comfy-request.json', state)
                except OSError:     # only for the report: a full disk ends no wait
                    pass
            told.heard()
            if progress:
                value = told.on({key: item for key, item in latest.items() if key not in ('pace', 'reset', 'new_request', 'retry', 'route_note')})
                progress(dict(value, overall=dict(value.get('overall') or {}, card_wait=where, remaining_seconds=None)))
        began = time.monotonic()
        try:
            ended = card_wait.again(stop['at'], stop['kept'], need=stopped_text.needed(run),
                                    stopped=lambda: bool(interrupted and interrupted()), said=said)
        finally:
            waited = time.monotonic() - began
            started += waited
            whole_progress.stood(waited)
            state.pop('waiting_card', None)
            state['waited_for_card'] = card_wait.record()
        if ended == CANCELLED:
            raise KeyboardInterrupt
        return ended == AGAIN
    try:
        # The first message also names where this run keeps its work: a run started again after FreeVideo stopped
        # names it as resume_run.
        send_progress({'label': 'Preparing video', 'run_folder': output.relative_to(Path(output_directory).resolve()).as_posix(),
                       **({'resumed': True} if resuming else {})})
        if interrupted:
            interrupted()
        # Before anything reads the model folder (the saved-result key, the sampling tables, the engine): a prepared
        # model's file that went missing is downloaded again and this same request goes on. A run that still stops on
        # a missing model file is repaired once more below, after it failed.
        repaired = repair_model_files(machine, root=root, environ=environment, interrupted=interrupted,
                                      send=send_progress, before_run=True)
        if repaired:
            state['model_files_repaired'] = repaired
            started += repaired['seconds']
            send_progress({'reset': True, 'label': 'Preparing video'})
        extra = {}
        media_base = run
        if upscale:
            # The preview's retained inputs, exactly as its request used them.
            arguments = command[command.index('generate') + 1:]
            from .moved_works import along, here
            media_base = Path(upscale[1]['output']).parent
            if '--media' in arguments:
                kept = json.loads(Path(argument(arguments, '--media')).read_text(encoding='utf-8'))
                extra['media'] = along(here(kept, upscale[1]['made_as'], upscale[0]), upscale[1].get('installation'), root)
                if extra['media'] != kept:
                    # The folder of creations, or the installation with its LoRAs, was moved since: the list the engine
                    # reads names the files where they are.
                    save(run / 'media.json', extra['media'])
                    command[command.index('--media') + 1] = str(run / 'media.json')
                    state['command'] = command
            if '--conditioning' in arguments:
                extra['conditioning'] = argument(arguments, '--conditioning')
        elif work:
            # The video's own sound, used as is: it sets the length and is copied into the result.
            extra['media'], arguments = work_upscale_media(run, work[0])
            command += arguments
            state['command'] = command
        elif export_inputs:
            send_progress({'label': 'Retaining and checking input media', 'timing_phase': 'encoding'})
            extra = export_inputs(run, canvas) or {}
            from .depth_reference import uses_conversion
            if uses_conversion(extra.get('media')):
                from .depth_reference import prepare_media
                def release_depth_models():
                    if release_models:
                        release_models()
                    from .encoder_prewarm import IDLE
                    from .resident_process import OWNER, ENV
                    IDLE.stop()
                    from .steward import STEWARD
                    STEWARD.make_room('upscale')
                    OWNER.release('depth_reference')
                    environment.pop(ENV, None)
                extra = dict(extra, media=prepare_media(extra['media'], root=root, machine=machine,
                    environ=environment, progress=send_progress, interrupted=interrupted,
                    release_models=release_depth_models))
            if extra:
                if extra.get('conditioning'):
                    position = command.index('--prompt-file')
                    command[position:position + 2] = ['--conditioning', str(extra['conditioning'])]
                if extra.get('media'):
                    media_path = run / 'media.json'
                    save(media_path, extra['media'])
                    # The input files this work reads, so deleting the work can remove them with it.
                    from .private_refs import hold
                    hold('video:' + run.name, extra['media'])
                    command += ['--media', str(media_path)]
            state['command'] = command
            # The progress area names reference media only when the request has them.
            media = extra.get('media') or {}
            send_progress({'label': 'Retaining and checking input media', 'timing_phase': 'encoding',
                           'references': any(media.get(key) for key in ('first', 'last', 'middle', 'references'))})
        # A continued part keeps the cast's pictures; the engine then leaves out the film's first frame.
        if continue_from is not None and any(
                row.get('kind') == 'image' for row in (extra.get('media') or {}).get('references', [])):
            anchored = False
        from .continuation import shows
        # Whether the model sees any reference of a continued part: its sampling tables follow that.
        seen = continue_from is not None and shows(extra.get('media'))
        from .media_request import task_for
        from .two_pass import plan, sampling_canvas
        from .generate import hide_tail_geometry
        from .original_audio import prepare_request
        from copy import deepcopy
        original_audio, audio_canvas = prepare_request(deepcopy(extra.get('media') or {}), width, height,
            continuation=continue_from is not None)
        if original_audio is not None:
            canvas = audio_canvas
            state['geometry'] = canvas
            extra['original_audio'] = original_audio
            flag = '--frames' if '--frames' in command else '--seconds'
            position = command.index(flag)
            command[position:position + 2] = (['--frames', str(canvas['frames'])] if 'segment' in original_audio else
                ['--seconds', str((original_audio['end_sample'] - original_audio['start_sample']) / original_audio['sample_rate'])])
            # The sound used as is sets the length and is the part's one sound: the engine adds no hidden
            # tail, no voice reference and no first frame of the film beside it (cast pictures stay).
            first_frame_reference = voice_reference = hide_tail = anchored = False
            for flag in ('--first-frame-reference', '--voice-reference', '--hide-tail'):
                if flag in command:
                    command.remove(flag)
        generated_canvas, hidden = hide_tail_geometry(canvas, None if extra.get('conditioning') else prompt,
                                                      hide_tail, preview=bool(preview or upscale))
        hide_tail_frames = hidden['frames'] if hidden and hidden['used'] else 0
        # The engine samples this canvas; results, cache keys and labels keep the requested size.
        sampled, output_size = sampling_canvas(generated_canvas, staged=staged, media=extra.get('media'),
                                               conditioned=bool(extra.get('conditioning')))
        planned = plan(sampled, two_pass, 'ref2va' if anchored or seen else task_for(extra.get('media', {})),
                       base_steps=base_steps, refine_steps=refine_steps, staged=staged,
                       scale=upscale_factor, schedule=schedule, made_for=made_for, own_points=own_points)
        # By the frames that are sampled: a sound used as is sets the length, and a hidden tail adds to it.
        sparse_used = upscale is None and chosen_model.sparse_for(sparse, sampled['frames'], two_pass)
        if sparse_used:
            command += ['--sparse-attention', sparse['path']]
        if continue_from is not None:
            from .continuation import MISSING, validate_snapshot, summary
            validate_route(task='ref2va' if seen else task_for(extra.get('media', {})), anchor=seen,
                           media=extra.get('media'), original_audio=original_audio is not None)
            if original_audio is not None and continuation is not None:
                # An encoded ending has no stored origin; the engine checks the part against its own.
                from .original_audio_chain import validate_continuation
                validate_continuation(original_audio, continuation)
            if continuation is not None:
                try:
                    continuation = validate_snapshot(continuation, sampled, sampling_plan=planned)
                    state['continuation'] = summary(continuation, hide_tail_frames=hide_tail_frames)
                except ValueError as error:
                    if str(error) != MISSING:
                        raise
                    # Stored for another first-pass size: the engine sets it aside and encodes the ending.
                    check_ending()
                    continuation = None
                    if anchored:
                        # An encoded ending carries no first frame of the film, so nothing anchors this run.
                        anchored = False
                        planned = plan(sampled, two_pass, task_for(extra.get('media', {})),
                                       base_steps=base_steps, refine_steps=refine_steps, staged=staged,
                                       scale=upscale_factor, made_for=made_for, own_points=own_points)
            if continuation is None:
                from .continuation import OVERLAP_FRAMES
                state['continuation'] = dict(overlap_frames=OVERLAP_FRAMES,
                                             new_frames=sampled['frames'] - hide_tail_frames - OVERLAP_FRAMES, encoded=True)
        # A preview is its own result; an upscale is always run from its preview.
        keyed = dict(planned, preview=True) if preview else planned
        if step_cache is not None:
            # A cache changes the arithmetic; without one the identity stays that of earlier versions.
            keyed = dict(keyed, step_cache=step_cache)
        if '--step-rule' in command:
            keyed = dict(keyed, step_rule=step_rule)
        if attention is not None:
            keyed = dict(keyed, attention=attention)        # other last bits, or another picture
        if fast_mode is not None:
            # The same step count without the adapter is another video.
            keyed = dict(keyed, fast_mode=fast_mode, fast_adapter=fast_tier.FILES[fast_tier.ADAPTER][1])
        if model_lora:
            # Its weights are among the installation's files that the key covers; what is put on them is not.
            keyed = dict(keyed, model=model_arguments[2:])
        if sparse_used:
            keyed = dict(keyed, sparse_attention=sparse['settings'])
        if hide_tail_frames:
            keyed = dict(keyed, hide_tail_frames=hide_tail_frames)
        arguments = made_of(command)      # as it stands before the run: what is added on the way only says how it goes on
        identify = lambda check: request_key(prompt, seed, canvas, keyed, extra, machine,
                                             source, environment, inspection=check, arguments=arguments,
                                             **({'region': region_edit} if region_edit is not None else {}))
        state['result_cache'] = dict(enabled=False, hit=False, forced=force_regenerate)
        reused = None
        if not force_regenerate and not upscale and continue_from is None:
            send_progress({'label': 'Checking saved video', 'timing_phase': 'encoding'})
            def inspect_saved(check):
                key = identify(check)
                return key, check.measure('output', lambda: cache.lookup(key, inspection=check))
            inspected, timing = inspect_bounded(inspect_saved, interrupted=interrupted)
            state['result_cache']['inspection'] = timing
            if inspected:
                cache_key, reused = inspected
                state['result_cache']['enabled'] = cache_key is not None
        save(run / 'comfy-request.json', state)
        if interrupted:
            interrupted()
        if reused is not None:
            state.update(status='reused', reused_output=str(reused))
            state['result_cache']['hit'] = True
            send_progress({'label': 'Reused previous result', 'phase': 'complete',
                           'result_cache_hit': True})
            return reused
        if goes_on and not text_only and extra.get('media') and not extra.get('conditioning'):
            # Its media are here now: a stopped run of this same request hands over what it had finished.
            from functools import partial
            from .result_cache import _file, media_identity
            identify_media = lambda check: identified(media=media_identity(extra, partial(_file, inspection=check)))
            request_identity, _ = inspect_bounded(identify_media, interrupted=interrupted)
            if request_identity:
                # A run named to go on in its own folder has its files there already.
                if not resuming and stopped is None:
                    stopped = look_for(output_directory, request_identity)
                    if stopped is not None and (mac or stopped_text.take(stopped, run)):
                        command += ['--stopped-run', str(stopped)] if mac else ['--resume-run']
                        state['resumed_from'] = stopped.name
                state['request_identity'] = request_identity
                save(run / 'comfy-request.json', state)
        from .continuation import ADALN_TASK, ANCHOR_ADALN_TASK
        from .sampling_assets import engine_task, given, prepare as prepare_sampling_assets
        from .video_mask import shown_clean
        def asset_progress(message):
            if progress:
                progress(dict(message, report_id=report_id))
        sampled_with = dict(planned, **chosen_model.shifts(model_arguments), **({'step_cache': step_cache} if step_cache else {}))
        preparation_started = time.monotonic()
        try:
            # Reference audio selects its own tables; match the encoder's choice.
            asset_task = ((ANCHOR_ADALN_TASK if anchored or seen else ADALN_TASK)
                          if continue_from is not None and original_audio is None
                          else ADALN_TASK if shown_clean(region_edit) else engine_task(extra.get('media', {}), media_base))
            # A video that goes on reads the tables of references, and nobody gave it any.
            asked_by = None if continue_from is not None else given(extra.get('media', {}))
            # Tables follow the step count; the cache is carried for exact level recognition.
            # The fastest mode computes its modulation from the adapter and reads no table.
            preparation = dict(status='not_needed', seconds=0.) if fast_mode is not None else prepare_sampling_assets(
                root, machine, sampled_with, asset_task, references=asked_by,
                progress=asset_progress, interrupted=interrupted, environ=environment)
        except BaseException:
            elapsed = time.monotonic() - preparation_started
            state['sampling_cache_install'] = dict(status='failed', seconds=elapsed)
            started += elapsed
            raise
        state['sampling_cache_install'] = preparation
        if preparation['seconds']:
            started += preparation['seconds']
            send_progress({'reset': True, 'label': 'Preparing video'})
        whole_progress.configure(plan=planned, media=extra.get('media', {}),
                                 conditioning=bool(extra.get('conditioning')), sampled=sampled)
        if release_models:
            release_models()
        state['encoder_prewarm'] = prewarm_summary(encoder_prewarm)
        engine_settings = kept_engine_settings(
            fast_mode, (extra.get('media') or {}).get('loras'), preview, upscale, model_arguments, attention,
            sampled=sampled, steps=[base_steps, refine_steps, bool(two_pass)], step_cache=step_cache, scale=upscale_factor)
        resident = machine.get('device_backend') != 'mps' and (source/'freevideo_engine'/'resident_worker.py').is_file()
        if resident:
            from .resident_process import OWNER, ENV
            # Whether the models were kept for this request or released, and why.
            state['resident_since_last'] = OWNER.take_decisions()
            kept = kept_for(resident_after(state['resident_since_last']), engine_settings, model_name)
            whole_progress.configure(kept=kept)
        # One more run only when the first stopped on a prepared model's file or folder that was not found and those
        # files were downloaded again (repair_model_files); a second failure is reported as it is. And as often as it takes where
        # the card had no room for the least it can take (room_again).
        attempt = 1
        while True:
            send_progress({'label': 'Preparing %.3f s video + audio · %d × %d' %
                           (canvas['seconds'], width, height)})
            if resident:
                if environment.get('FREEVIDEO_KEEP_MODELS', 'auto').lower() in ('0', 'off', 'false'):
                    OWNER.close()
                    environment.pop(ENV, None)
                else:
                    waited = time.monotonic()
                    try:
                        environment[ENV] = OWNER.start(root, source, machine['python'], environment, busy=True)
                    finally:
                        # What this request waited for the engine's process, also one that did not start: next to nothing where it was running already.
                        state['engine_process_seconds'] = round(state.get('engine_process_seconds', 0) + time.monotonic() - waited, 2)
                    whole_progress.configure(encoder=encoder_held(environment[ENV]))
            from .steward import STEWARD
            STEWARD.tell(environment)
            # A task of this server that holds the GPU-work lock and gives it back (a picture worker still stopping or
            # started again since, a prompt rewrite under way, a preload asked to stop) is waited for a bounded time,
            # with the task named, instead of failing at once.
            from .locking import wait_for_own_holders
            state['own_lock_wait'] = wait_for_own_holders(
                said=lambda task: send_progress({'label': 'Waiting for another FreeVideo task', 'waiting_task': task}),
                stopped=lambda: bool(interrupted and interrupted()))
            with _device_generation_lease(environment) as held, (run / 'generate.log').open('wb') as log:
                made, stopped_after = MadeWatch(output), None
                process = processes.popen(command, env=dict(environment, **{report_later.ENV: '1'}), cwd=source,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, supervise=True,
                    pass_fds=held)
                state.update(status='running', pid=process.pid)
                save(run / 'comfy-request.json', state)
                while process.poll() is None:
                    poll()
                    stopped_after = made.overdue()
                    if stopped_after is not None:
                        state['ended_after_success_seconds'] = round(stopped_after, 1)
                        logging.warning('[FreeVideo] The video was made, but its process did not exit; it is ended.')
                        try:
                            processes.stop(process)
                        except Exception:
                            logging.warning('[FreeVideo] The process of a finished video could not be ended.', exc_info=True)
                        break
                    try:
                        process.wait(timeout=.25)
                    except subprocess.TimeoutExpired:
                        pass
                poll()
                returncode = 0 if stopped_after is not None else process.returncode
                # Only a failed run is looked at, and only once: the second run's failure is reported as it is.
                went_wrong = bool(returncode) and attempt == 1 and calculation_not_finite(run)
                repairable = went_wrong or bool(returncode) and attempt == 1 and model_file_not_found(machine, run)
                short = short_of_card() if returncode and not repairable else None
                def failed():
                    from .comfy_launcher_api import repair_hint, request_repair
                    from .failure_details import generation_failure, runtime_explanation
                    hint = repair_hint()
                    changed = runtime_explanation(run, hint)
                    if changed:
                        # The launcher shows its Repair card when it next reads the page check.
                        request_repair(changed)
                    from .locking import own_holders
                    return RuntimeError(generation_failure(run, returncode, repair=hint, own_holders=own_holders()))
                if returncode and not repairable and short is None:
                    raise failed()
            if not returncode:
                break
            if short is not None:
                if not room_again(short):
                    raise failed()
                # Pictures, sound and the like may have been made meanwhile: what they keep on the card goes again.
                STEWARD.make_room('video', cancelled=lambda: bool(interrupted and interrupted()))
                stopped_text.set_aside(run)
                for tail in tails:
                    tail.reset()
                if '--resume-run' not in command:
                    command.append('--resume-run')
                state['command'] = command
                save(run / 'comfy-request.json', state)
                whole_first = planned.get('enabled') and short['at'] == 'sample' and short['kept'] >= (planned.get('base_steps') or math.inf)
                send_progress({'phase': 'recovery', 'label': 'Adjusting memory placement and retrying', 'retry': dict(
                    kind='gpu_oom', failed_phase=short['at'], reuse_sampling=short['at'] == 'decode', reuse_first_pass=bool(whole_first))})
                continue
            # Outside the device lease: a download does not hold the GPU from other work.
            wrong = {}
            if went_wrong:
                state['model_files_checked'], wrong = read_model_files(machine, interrupted=interrupted, send=send_progress)
                save(run / 'comfy-request.json', state)
            repaired = repair_model_files(machine, root=root, environ=environment, interrupted=interrupted,
                                          send=send_progress, damaged=wrong)
            if not repaired:
                from .comfy_launcher_api import repair_hint
                from .failure_details import generation_failure
                raise RuntimeError(generation_failure(run, returncode, repair=repair_hint()))
            if state.get('model_files_repaired'):
                # Files were downloaded before this run too: both are kept, each download timed once.
                repaired = dict(repaired, before_run=state['model_files_repaired'])
            state['model_files_repaired'] = repaired
            started += repaired['seconds']
            if fast_mode is None:
                # A model folder that was gone had no manifest to choose this request's sampling tables by: they
                # are fetched now, as before the first run (present ones are only looked at).
                again = prepare_sampling_assets(root, machine, sampled_with, asset_task, references=asked_by, progress=asset_progress,
                                                interrupted=interrupted, environ=environment)
                started += again['seconds']
            # The same run folder goes on (as a stopped run does); the first run's log stays beside it.
            if mac:
                macos_resume.start_over(run)
                if went_wrong and '--stopped-run' in command:       # made with the files that were damaged
                    at = command.index('--stopped-run')
                    del command[at:at + 2]
            elif '--resume-run' not in command:
                command.append('--resume-run')
            state['command'] = command
            os.replace(run / 'generate.log', run / 'generate.before-repair.log')
            for tail in tails:
                tail.reset()
            save(run / 'comfy-request.json', state)
            send_progress({'reset': True, 'label': 'Preparing video'})
            attempt = 2
        _LAST_ENGINE.update(settings=engine_settings, early=early_settings, plan=planned, sampled=sampled, model=model_name)
        try:
            # The next request's first estimate starts from this video's own times.
            from .effort_forecast import refresh_context
            refresh_context(output_directory, machine)
        except Exception:
            logging.debug('[FreeVideo] The progress history could not be read again.', exc_info=True)
        report = json.loads(output.with_suffix('.request.json').read_text(encoding='utf-8'))
        engine = json.loads(output.with_suffix('.engine.json').read_text(encoding='utf-8'))
        if hide_tail_frames and report.get('hide_tail') == dict(requested=True, used=False, reason='too_long'):
            # Admission before encoding can decline the extra frames after the bridge's
            # estimate. Validate the ordinary plan and don't cache it as a hidden-tail result.
            # After encoding the conditioning is tied to the longer canvas, so a later refusal
            # fails like any other request.
            sampled, output_size = sampling_canvas(canvas, staged=staged,
                media=extra.get('media'), conditioned=bool(extra.get('conditioning')))
            hidden, hide_tail_frames = report['hide_tail'], 0
            cache_key = None
        from .two_pass import steps, plan
        completed_steps = steps(report.get('sampling_plan'))
        expected_plan = plan(sampled, two_pass, report.get('profile', {}).get('engine', {}).get('task', 't2va'),
                             base_steps=base_steps, refine_steps=refine_steps, staged=staged,
                             scale=upscale_factor, schedule=schedule, made_for=made_for, own_points=own_points)
        shown = sampled
        if preview:
            # A preview decodes its first pass at the planned smaller canvas.
            completed_steps = expected_plan['base_steps']
            shown = dict(canvas, width=expected_plan['first']['width'], height=expected_plan['first']['height'])
        if (report.get('success') is not True or engine.get('success') is not True
                or not output.is_file() or not output.stat().st_size
                or len(engine.get('step_seconds', [])) != completed_steps
                or engine.get('sampling_plan') != report.get('sampling_plan')
                or report.get('sampling_plan') != expected_plan
                or bool(report.get('preview')) != preview or bool(report.get('upscaled_preview')) != bool(upscale)
                or bool(report.get('upscaled_work')) != bool(work)
                or (hide_tail and report.get('hide_tail') != hidden)
                or any(engine.get('geometry', {}).get(k) != shown[k] for k in ('width', 'height', 'frames'))
                or (report.get('output_size') or None) != output_size):
            from .comfy_launcher_api import repair_hint
            from .failure_details import generation_failure
            raise RuntimeError('FreeVideo did not complete the requested video.\n' + generation_failure(run, repair=repair_hint()))
        if after_fast:
            report_extra = dict(report_extra or {}, after_fast=True)
        if report_extra:
            # Only the newly generated, verified result is annotated. Cache hits
            # return earlier and retain their historical report byte for byte.
            report.update(report_extra)
            save(output.with_suffix('.request.json'), report)
        # The video is made and checked (its metadata is written into it later by replacing the whole file): a restart
        # from here on lists it as made, not as interrupted (interrupted_runs.sweep).
        state['output_saved'] = True
        save(run / 'comfy-request.json', state, durable=True)
        if continue_from is not None:
            receipt = engine.get('continuation') or {}
            if continuation is None and receipt:
                # The ending was encoded by the engine, which is where the real counters come from.
                state['continuation'] = dict(receipt)
            state['continuation']['audio_lead_in_samples'] = receipt.get('audio_lead_in_samples', 0)
            # When the engine could not keep this block's seam record, say why, so a join that
            # later finds no record can name it. Only a short word, never a path or a text.
            stored = engine.get('continuation_store')
            if isinstance(stored, dict) and stored.get('saved') is False:
                why = stored.get('reason') or stored.get('error')
                if isinstance(why, str) and why.isascii() and why.isidentifier() and len(why) <= 64:
                    state['continuation']['record_not_kept'] = why
        if comfy_metadata:
            # Dropping the video on the canvas restores this graph, as with ComfyUI's own video nodes.
            # Written before the result cache records the file's size and hash.
            from .comfy_metadata import embed_comfy_metadata
            timing = {}
            if original_audio is not None:
                from math import lcm
                timing['exact_timescale'] = lcm(original_audio['sample_rate'], 24)
            state['workflow_in_video'] = embed_comfy_metadata(output, **comfy_metadata, **timing)
        # The MP4 is saved and checked; its uncompressed frames and audio, and what it was sampled from, are no longer read.
        from .comfy_library import release_finished, release_later
        if os.environ.get(KEEP_DECODED) == '1':
            state['decoded_release'] = dict(freed_bytes=0, left=[], skipped='kept_for_comparison')
        else:
            state['decoded_release'] = release_finished(run, preview=bool(preview))
        if state['decoded_release']['left']:
            try:
                release_later(output_directory)
            except OSError:
                pass  # The video is complete; a later release only frees space.
        if upscale and os.environ.get(KEEP_DECODED) != '1':
            from .comfy_library import release_second_pass
            try:
                release_second_pass(output_directory, upscale[0], output)
            except Exception:
                logging.warning('FreeVideo could not free what a finished preview no longer needs.', exc_info=True)
        from .disk_traffic import of_request
        state.update(status='complete', request_seconds=report.get('request_seconds'),
                     engine_report=str(output.with_suffix('.engine.json')), **of_request(report))
        if work is not None:
            # The detailed 1.5x step's own time, for the next estimate of the upscale menu (upscale_estimate).
            from .upscale_estimate import remember
            remember(root, 'detailed', _estimate_hardware(machine), (work[1]['geometry']['width'], work[1]['geometry']['height']),
                     (width, height), canvas.get('frames'), report.get('request_seconds'))
        # Do not index a result against inputs/models that changed while it ran.
        # The resident session address is transport state, not compute config.
        if cache_key is not None:
            def store_result(check):
                if identify(check) != cache_key:
                    return False
                return check.measure('output', lambda: cache.remember(cache_key, output, inspection=check))
            stored, timing = inspect_bounded(store_result, interrupted=interrupted)
            state['result_cache'].update(stored=stored is True, store_inspection=timing)
        send_progress({'label': 'Preview saved' if preview else 'Video + audio saved', 'phase': 'complete',
                       'done': completed_steps, 'total': completed_steps})
        try:
            # The validated request report is on disk. This advisory refresh
            # must never change a successful generation's result.
            from .comfy_capabilities import changed
            changed()
        except Exception:
            pass
        return output
    except BaseException as error:
        failure = error
        cancelled = isinstance(error, KeyboardInterrupt) or type(error).__name__ in ('InterruptProcessingException', 'CancelledError')
        state.update(status='cancelled' if cancelled else 'failed', error=repr(error))
        if not cancelled:
            try:
                from .locking import busy_lock_details, failure_frames
                state['traceback'] = failure_frames(error)
                busy = busy_lock_details(error)
                if busy:
                    state['busy_lock'] = busy
            except Exception:
                pass
        if not cancelled and not mac:
            try:
                stop = stopped_text.memory_stop(run, stopped_before or stopped_text.last_stop(output_directory, request_identity, run), **sampled_to)
                if stop is not None:
                    state['memory_stop'] = error.memory_stop = stop
            except Exception:   # only what is said of it
                logging.warning('FreeVideo could not tell where the video stopped.', exc_info=True)
        try:
            if cancelled:
                # Windows may terminate the CLI before its finally block runs.
                # Persist intent before stopping it so history cannot mistake
                # this deliberate cancellation for an unexplained device exit.
                save(run / 'comfy-request.json', state)
        finally:
            try:
                if process is not None:
                    processes.stop(process)
            finally:
                if cancelled:
                    # The resident worker belongs to ComfyUI, not to the managed
                    # request's process tree. Confirm it exits too before offering
                    # another generation; cancellation should release its memory.
                    from .resident_process import OWNER
                    OWNER.release('cancelled')
        try:
            # Nothing will read a stopped request's decoded frames or reference frames; the
            # sampling result and conditioning stay for the failure report.
            from .comfy_library import release_decoded
            state['decoded_release'] = release_decoded(run)
        except Exception:
            pass
        raise
    finally:
        card.close()
        from .resident_process import OWNER
        OWNER.active = False
        _LAST_ENGINE.pop('making', None)
        state['bridge_seconds'] = time.monotonic() - started
        state['bridge_wall_seconds'] = state['bridge_seconds'] + state.get('sampling_cache_install', {}).get('seconds', 0.)
        if state.get('accel') is not None:
            def written(suffix):
                try:
                    return json.loads(output.with_suffix(suffix).read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    return {}
            asked_report = written('.request.json')
            accel_record.finish(state, root, machine, model=model, lora=model_lora, engine=written('.engine.json') or asked_report.get('video'),
                                report=asked_report, error=failure)
        save(run / 'comfy-request.json', state, durable='output_saved' in state)    # as the record it replaces
        (report_later.soon if state.get('status') == 'complete' else report_later.now)(output, state)
        from .comfy_library import trim_soon
        trim_soon(output_directory)

"""The creation panel gets the video model ready ahead of Generate. Only a level and a mode come from the page.

'light' (the panel was opened or touched) reads the text encoder and the video model's files into the OS file cache,
as far as free memory goes. 'full' (a video is likely next: the prompt is being written, the tray was closed back to
the prompt) starts the resident worker, places the text encoder on the card under the installation lease (into memory
only, where it would fill the card), loads the
video model with the last video's settings where it fits (engine_preload) and reads the video model's files ahead.
When the panel or the last video is on the fastest level, it first builds that level's adapter folder on the CPU
(fast_setup), which the first such video otherwise builds before its model loads. 'conservative' only keeps ready what the resident worker already holds.

Never in the way: skipped while a video, a picture or another task runs; a video or a picture that starts stops it,
and the encoder placement yields within the worker's own yield time. While the image worker holds the lease (a
picture model is kept), nothing is taken from it: the files are read ahead, and the video model only when the
encoder is already on the card. The kept worker is released by the same idle hold as after a video."""
import json
import logging
import os
import threading
import time
from pathlib import Path

from .log_tail import tail as log_tail

LEVELS = ('light', 'full')
# What placing the text encoder says where not all of it is on the card (encode_worker, idle_encoder).
NOT_PLACED = ('skipped', 'partial', 'released', 'failed')
MODES = ('eager', 'conservative')
# A video waits for a preload of its own video model under way while the preload moves: the worker's memory, the bytes
# it read or the card memory it holds change by PROGRESS_BYTES, or its log grows. Weights often go from the file cache
# to the card through a mapping, which moves the card memory and the bytes read but hardly the worker's own memory.
# With no such progress for JOIN_STALL_SECONDS the video stops waiting and loads its model as before;
# JOIN_LIMIT_SECONDS bounds the whole wait. The bytes read and the card memory are read every READ_EVERY_SECONDS.
JOIN_STALL_SECONDS = 20.
JOIN_LIMIT_SECONDS = 180.
JOIN_POLL_SECONDS = .5
PROGRESS_BYTES = 16 << 20
READ_EVERY_SECONDS = 1.


def skipped(reason):
    return dict(warm='skipped', reason=reason)


def video_files(machine):
    """The video model's files in the order the first step reads them."""
    try:
        return sorted(item for item in Path(machine['checkpoint']).rglob('*') if item.is_file())
    except (KeyError, OSError, TypeError):
        return []


# Room the decoder's file pages leave free, as the extra staging block during sampling leaves (offload
# HOST_PREFETCH_HEADROOM, which this torch-free page process cannot import; a test keeps the two equal).
DECODER_HEADROOM = 1 * 2**30
# Free memory the fastest mode's adapter build needs in the warm-up: its child peaked at 0.6 GB (12-18), plus the
# read-ahead's 1 GiB, rounded up.
FAST_SETUP_RAM_BYTES = 2 * 2**30
FAST_SETUP_POLL_SECONDS = .25


def decoder_files(machine, settings):
    """The video decoder's weights (``base``/vae), read into the file cache after the video model's files, or [] with
    the reason they are not.

    The first video after a start then reads them from memory when it decodes instead of from the drive (the decode
    is slower than sampling on a slow drive). Only file pages: nothing is placed on the card and nothing kept by the
    planner changes. Not when the last video used the fastest mode, which decodes with its own pixel head, not when
    the last video model was not all on the card, and not when memory has no room for them as the sampling's
    read-ahead counts it (live physical memory, Windows commit and the cgroup, less 1 GiB)."""
    options = (settings or {}).get('engine_options') or {}
    if options.get('fast_tier'):
        return [], 'the fastest mode decodes with its own pixel head'
    try:
        layers = json.loads((Path(machine['base']) / 'transformer' / 'config.json').read_text(encoding='utf-8'))['num_layers']
        from .checkpoint_files import checkpoint_files
        # The files a decode reads: each shard once, from its FP16 copy when present (vae_fp16).
        files = checkpoint_files(Path(machine['base']) / 'vae')
        size = sum(item.stat().st_size for item in files)
    except (KeyError, OSError, TypeError, ValueError):
        return [], 'the decoder files cannot be read'
    if not files:
        return [], 'the decoder files cannot be read'
    # A video model that is not all on the card reads its layers through this same file cache while it samples:
    # the decoder's pages would push them out, so a computer with a small card reads nothing more.
    resident = options.get('resident_blocks')
    if options.get('stream_weights') or type(resident) is not int or resident < layers:
        return [], 'the video model is not all on the card'
    available = free_memory()
    if available is None:
        return [], 'memory cannot be read'
    if available < DECODER_HEADROOM + size:
        return [], 'not enough free memory'
    return files, None


def free_memory():
    """Live physical memory, Windows commit and the cgroup, the smallest of them; None when they cannot be read."""
    from .system import system_memory
    from .encoder_prewarm import available_memory
    try:
        memory = system_memory()
        available = memory.get('physical_available_bytes')
        if available is None:
            available = memory['available_bytes']
        if memory.get('commit_available_bytes') is not None:
            available = min(available, memory['commit_available_bytes'])
        return min(available, available_memory()[0])
    except (OSError, ValueError, TypeError, KeyError):
        return None


def fast_setup(machine, settings, page):
    """(request, None) for the fastest mode's adapter folder still owed beside the prepared model, else (None, reason)
    or (None, None) when it is not wanted or already built.

    The first video at the fastest level builds that folder (the adapter's low-rank factors beside the prepared
    model's blocks) before its model loads, on the CPU, and again after an update that changed its code. The full
    warm-up builds it first when the panel is on the fastest level or the last video was: the same child process and
    request as the video's (generate), with no card. Not on a Mac, whose videos run in another process host, and not
    without room for the child (about 0.6 GB measured) beside the read-ahead's 1 GiB."""
    import sys
    options = (settings or {}).get('engine_options') or {}
    if not ((page is not None and page.get('fast')) or options.get('fast_tier')) or sys.platform == 'darwin':
        return None, None
    from . import fast_tier
    from .paths import installed_model_root
    cache = machine.get('cache')
    if not cache:
        return None, 'the prepared model cannot be read'
    try:
        paths = fast_tier.files(installed_model_root())
    except (OSError, ValueError):
        return None, 'the fastest mode files are not installed'
    if not fast_tier.setup_owed(cache):
        return None, None
    available = free_memory()
    if available is None or available < FAST_SETUP_RAM_BYTES:
        return None, 'not enough free memory'
    spec = dict(adapter=str(paths[fast_tier.ADAPTER]), adapter_sha256=fast_tier.FILES[fast_tier.ADAPTER][1])
    return dict(mode='online', cache=str(cache), adapters=[fast_tier.adapter_row(spec)]), None


def encoder_file(machine):
    try:
        path = Path(machine['encoder_model_root']) / 'text_encoders' / machine['encoder']
    except (KeyError, TypeError):
        return []
    return [path] if path.is_file() else []


def video_used_last():
    """Whether the last operation was a video, or nothing has been used yet (usage_habit)."""
    from . import usage_habit
    ops = usage_habit.ops()
    return not ops or ops[-1] == 'video'


def request_geometry(width, height, seconds, *, two_pass, base_steps, refine_steps, scale=2, frames=None, made_for=None, own_points=False):
    """The geometry a plain text-to-video request builds its video model with, as the video's own process works it
    out (sampling_canvas, then two_pass.plan) and engine_preload keeps it; None when it cannot be worked out. Asked as
    a video starts, it never fails that video: anything it cannot work out only means the video does not wait.
    ``frames`` is the node's Total frames: when given, the length is that count, as the bridge builds the canvas
    (comfy_bridge.validate_request); the creation panel and the Agent API send it with every video."""
    try:
        from .geometry import geometry
        from .two_pass import plan, sampling_canvas
        canvas = sampling_canvas(geometry(width, height, frames=frames, seconds=None if frames else seconds),
                                 conditioned=False)[0]
        sampling = plan(canvas, bool(two_pass), 't2va', base_steps=base_steps, refine_steps=refine_steps,
                        staged=False, scale=scale, made_for=made_for, own_points=own_points)
        return dict(canvas, sampling_plan=sampling) if sampling['enabled'] or sampling['version'] == 2 else canvas
    except Exception as error:
        from .failure_details import raised_at
        # Where it was raised, not its message or stack: those carry the installation's path.
        logging.warning('[FreeVideo] The video settings for the preload under way could not be worked out: %s at %s',
                        type(error).__name__, raised_at(error))
        return None


def page_settings(value):
    """The creation panel's size, length and level sent with a full warm-up, checked; None when absent. No prompt, seed
    or picture: width and height in pixels, seconds, and whether the level samples twice or is the fastest one."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError('invalid_request')
    from .geometry import LONGEST_SIDE
    width, height, seconds = value.get('width'), value.get('height'), value.get('seconds')
    two_pass, fast = value.get('two_pass', False), value.get('fast', False)
    if (any(type(n) is not int or not 64 <= n <= LONGEST_SIDE for n in (width, height))
            or type(seconds) not in (int, float) or not 0 < seconds <= 3600
            or type(two_pass) is not bool or type(fast) is not bool):
        raise ValueError('invalid_request')
    return dict(width=width, height=height, seconds=seconds, two_pass=two_pass, fast=fast)


def for_page(settings, page):
    """The kept settings of the last video with the creation panel's size and length in place of its own, so that the
    preload builds the model the next Generate asks for. The level's part (steps, sampling plan, options) stays the
    last video's, and is kept only when the panel's level is of the same kind (fastest, two-pass or one pass);
    otherwise, or when the geometry cannot be worked out, the kept settings are used unchanged, as before."""
    if settings is None or page is None:
        return settings
    kept = settings.get('geometry') or {}
    plan = kept.get('sampling_plan') if isinstance(kept.get('sampling_plan'), dict) else None
    kept_fast = bool((settings.get('engine_options') or {}).get('fast_tier'))
    kept_two = bool(plan and plan.get('enabled'))
    if page['fast'] != kept_fast or (not page['fast'] and page['two_pass'] != kept_two):
        logging.info('[FreeVideo] Video model preload keeps the last video settings: the panel uses another level')
        return settings
    if kept_two:
        geometry = request_geometry(page['width'], page['height'], page['seconds'], two_pass=True,
                                    base_steps=plan.get('base_steps', 8), refine_steps=plan.get('refine_steps', 3),
                                    scale=plan.get('scale', 2) if isinstance(plan.get('scale'), int) else 2,
                                    made_for=plan.get('made_for'), own_points=plan.get('own_points', False))
    else:
        geometry = request_geometry(page['width'], page['height'], page['seconds'], two_pass=False,
                                    base_steps=8, refine_steps=3)
        if geometry is not None:
            geometry.pop('sampling_plan', None)
            if plan is not None:
                geometry['sampling_plan'] = dict(plan, first=dict(width=geometry['width'], height=geometry['height'],
                                                                  frames=geometry['frames']))
    if geometry is None:
        return settings
    # What the level adds to the geometry (the fastest level's own step count) stays.
    for name, value in kept.items():
        if name not in geometry:
            geometry[name] = value
    return dict(settings, geometry=geometry)


def worker_reads(pid):
    """(bytes the worker process read from storage, bytes it read through read calls, from the file cache too); None
    for what cannot be read. Linux: /proc/<pid>/io read_bytes and rchar; Windows: the process's I/O counters."""
    try:
        if os.name == 'nt':
            from .win32 import process_memory
            row = process_memory(pid) or {}
            return row.get('read_bytes') if row.get('io_complete') else None, None
        fields = dict(line.split(':', 1) for line in Path('/proc/%d/io' % pid).read_text(encoding='utf-8').splitlines())
        return int(fields['read_bytes']), int(fields['rchar'])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError):
        return None, None


def worker_card_bytes(gpu):
    """The card memory this process tree (the resident worker) holds, or, where the driver does not list it per
    process, the card's used memory; None when unreadable."""
    from .resident_process import gpu_memory, gpu_own
    own = gpu_own(gpu)
    if own is not None:
        return own
    memory = gpu_memory(gpu)
    return memory[0] if memory else None


def preloaded_engine(video_model):
    """The worker's decisions for a preload that left the video model on the card (engine_preload.place: loaded now, or
    already there with these settings), in the form a video's own admission takes (resident_process.held_summary); None
    for anything else, which says nothing of what the worker holds. Only the video model is named: its other parts are
    not known here. The creation page's progress reads them to know, from the start, that the video model need not load
    (comfy_bridge.resident_after)."""
    if isinstance(video_model, dict) and video_model.get('state') in ('loaded', 'kept'):
        return [dict(action='reuse', role='engine')]
    return None


def not_preloaded(settings, reason):
    """One line when a warm-up stops before the video model's preload began although the last video's settings are
    kept; without them there was nothing to preload."""
    if settings is not None:
        logging.info('[FreeVideo] Video model not preloaded: %s', reason)


class VideoWarmer:
    def __init__(self, installation, *, busy):
        self.installation = installation
        self.busy = busy
        self.mutex = threading.Lock()
        self.thread = None
        self.halt = threading.Event()
        self.level = None
        # The geometry the full warm-up under way preloads (for_page of the kept settings), and the requests' order:
        # ``switching`` makes the check, stop and start of a warm-up one step, ``serial`` lets only the newest start.
        self.target = None
        self.switching = threading.Lock()
        self.counting = threading.Lock()
        self.serial = 0
        # Who asked for the warm-up under way: 'page' (the creation panel), or the engine itself: 'startup' (loading what
        # was used last, server_mode) or 'rewarm' (loading it again once pressure ended, rewarm.py). The page's cancel
        # stops only its own.
        self.origin = None
        self.last = None
        # True while the warm-up holds the installation lease (lease_held).
        self.leased = False
        # The geometry of the video model preload under way, when it last moved, and the event a video sets that
        # waits for it.
        self.preloading = None
        self.progress_at = None
        self.joined = threading.Event()

    def alive(self):
        return self.thread is not None and self.thread.is_alive()

    def warm(self, value, *, origin='page'):
        if (not isinstance(value, dict) or value.get('level', 'light') not in LEVELS
                or value.get('mode', 'eager') not in MODES):
            raise ValueError('invalid_request')
        level, mode = value.get('level', 'light'), value.get('mode', 'eager')
        page = page_settings(value.get('settings')) if level == 'full' else None
        from .resident_process import OWNER
        from . import setup_under_way
        try:
            # Nor for an installation that is about to replace the packages the worker loads, or does already.
            if self.busy() or setup_under_way.asked() is not None:
                return skipped('busy')
        except Exception:
            return skipped('busy')
        held = OWNER.process is not None and OWNER.process.poll() is None
        from .idle_release import let_go
        if (mode == 'conservative' or let_go()) and not held:
            return skipped('not_loaded')
        try:
            root, machine = self.installation()
        except (OSError, ValueError, RuntimeError):
            return skipped('pack_missing')
        if not video_files(machine):
            return skipped('pack_missing')
        from .video_models import BUILT_IN, chosen
        from .video_part import PART
        if PART.alive() or chosen(root) != BUILT_IN:
            return skipped('other_model')           # the next video is another model's, or one of those keeps its own
        # The geometry this full warm-up would preload: a full under way for the same one goes on (the page's full
        # joins the engine's own load at start, which stays the engine's), another one is stopped and started again.
        from . import engine_preload
        target = (for_page(engine_preload.recall(), page) or {}).get('geometry') if level == 'full' else None
        # Requests arrive on several threads (the route runs each in its own): only the newest starts a warm-up, and
        # the check, the stop and the start are one step, so no warm-up is left running that nothing can stop.
        with self.counting:
            self.serial += 1
            mine = self.serial
        with self.switching:
            if mine != self.serial:
                return dict(warm='superseded')
            with self.mutex:
                if self.alive() and (level == 'light' or (self.level == 'full' and target == self.target)):
                    return dict(warm='loading', level=self.level)
            self.stop()
            with self.mutex:
                self.halt = threading.Event()
                self.joined = threading.Event()
                self.level, self.origin, self.target = level, origin, target
                self.thread = threading.Thread(target=self.run, args=(level, root, machine, self.halt, page),
                                               name='freevideo-video-warm', daemon=True)
                self.thread.start()
        return dict(warm='loading', level=level)

    def run(self, level, root, machine, halt, page=None):
        try:
            self.last = (self.prepare(root, machine, halt, page) if level == 'full'
                         else self.read_ahead(root, machine, encoder=True))
        except Exception as error:
            from .failure_details import raised_at
            logging.warning('[FreeVideo] Video warm-up failed: %s at %s', type(error).__name__, raised_at(error))
            self.last = dict(state='failed', reason=type(error).__name__)

    def read_ahead(self, root, machine, *, encoder, decoder=False, settings=None):
        from .encoder_prewarm import IDLE, found_in_memory
        files = [item for item in encoder_file(machine) if found_in_memory(item)] if encoder else []
        encoder = bool(files)
        files += video_files(machine)
        extra, skipped = decoder_files(machine, settings) if decoder else ([], None)
        # After the video model's files: where memory is short the read stops with them (partial reads).
        files += extra
        started = IDLE.schedule(files, Path(root) / 'video-warm.json', busy=self.busy, purpose='startup', delay=0)
        result = dict(state='reading' if started else 'skipped', encoder_read=encoder and started)
        if decoder:
            result['decoder_read'] = bool(extra) and started
            if skipped:
                result['decoder_skipped'] = skipped
                logging.info('[FreeVideo] The video decoder is not read ahead: %s', skipped)
        return result

    def prepare(self, root, machine, halt, page=None):
        """Encoder on the card in the resident worker, under the lease; then the video model read ahead.

        With the last video's settings kept and a video used last, the video model is preloaded before the encoder
        is placed: on a computer whose worker starts slowly, a video asked for soon after the start found the
        warm-up still placing the encoder, and the video model was never preloaded. The encoder then takes the room
        that is left, as it does beside a video model kept after a video."""
        from . import comfy_bridge, engine_preload, resident_process
        from .resident_process import placed_encoder_bytes
        from .locking import runtime_lock
        owner = resident_process.OWNER
        settings = for_page(engine_preload.recall(), page)
        try:
            lease = runtime_lock(Path(root) / 'engine.lock', inherit=False)
            descriptor = lease.__enter__()
            self.leased = True
        except (BlockingIOError, OSError):
            # The image worker keeps a picture model: nothing is taken from it.
            endpoint = owner.endpoint if owner.process is not None and owner.process.poll() is None else None
            on_card = endpoint is not None and placed_encoder_bytes(str(endpoint)) > 0
            not_preloaded(settings, 'the picture model keeps the card')
            return dict(self.read_ahead(root, machine, encoder=not on_card), state='lease_busy', encoder_kept=on_card)
        try:
            if halt.is_set() or self.busy():
                not_preloaded(settings, 'another task started before the warm-up')
                return dict(state='cancelled')
            source = comfy_bridge.source_root()
            environment = comfy_bridge.engine_environment(root, source)
            environment.update(FREEVIDEO_HOME=str(root), PYTHONPATH=str(source))
            if machine.get('cache'):
                # Before the video model is preloaded: its key covers the folder's manifest, which the next video would
                # otherwise note anew and then load the model again.
                try:
                    from .online_lora_folders import renew, tidy
                    for row in tidy(machine['cache']):
                        logging.info('[FreeVideo] A LoRA folder went: %s', row)
                    renew(Path(machine['cache']).parent)
                except Exception:
                    logging.warning('[FreeVideo] The LoRA folders could not be read ahead', exc_info=True)
            try:
                request, fast_skipped = fast_setup(machine, settings, page)
            except Exception:
                logging.warning('[FreeVideo] The fastest mode was not prepared ahead', exc_info=True)
                request, fast_skipped = None, 'failed'
            fast = dict(fast_setup=fast_skipped) if fast_skipped else {}
            if request is not None:
                built = self.build_fast(root, machine, environment, halt, request)
                fast = dict(fast_setup=built['state'])
                if built['state'] == 'cancelled':
                    not_preloaded(settings, 'another task started while the fastest mode was being prepared')
                    return dict(state='cancelled', **fast)
                # The build removes the folder of the code before it, which the last video's settings may name.
                old = (settings or {}).get('cache')
                kept_fast = settings is not None and (settings.get('engine_options') or {}).get('fast_tier')
                if (built['state'] == 'built' and kept_fast and isinstance(old, str)
                        and Path(old).name.startswith('vdn-online-lora-') and Path(old) != Path(built['cache'])):
                    settings = dict(settings, cache=built['cache'])
            try:
                endpoint = owner.start(root, source, machine['python'], environment, stop=halt)
            except resident_process.StartStopped:
                not_preloaded(settings, 'another task started while the worker was starting')
                return dict(state='cancelled', **fast)
            on_card = placed_encoder_bytes(endpoint) > 0
            video_model = None
            if settings is not None and not on_card and video_used_last():
                video_model, joined = self.preload(endpoint, environment, descriptor, halt, settings,
                                                   gpu=machine.get('gpu_uuid'))
                if joined:
                    self.joined_with(owner, video_model)
                    return dict(state='joined', video_model=video_model, video_model_first=True, **fast)
                if halt.is_set():
                    return dict(state='cancelled', video_model=video_model, video_model_first=True, **fast)
            if on_card:
                placed = dict(state='kept', reason='The encoder is already on the card')
            else:
                from .policy import ResourceBudgetError
                try:
                    placed = self.place(endpoint, machine, environment, descriptor, halt)
                except ResourceBudgetError:
                    if preloaded_engine(video_model) is None:
                        raise
                    # A small card, full with the video model: the encoder comes with the video, and what is left to do here goes on.
                    placed = dict(state='skipped', reason='no_room_beside_the_video_model')
            if video_model is not None:
                placed = dict(placed, video_model=video_model, video_model_first=True)
            elif halt.is_set():
                not_preloaded(settings, 'another task started while the encoder was being placed')
            else:
                video_model, joined = self.preload(endpoint, environment, descriptor, halt, settings,
                                                   gpu=machine.get('gpu_uuid'))
                if joined:
                    self.joined_with(owner, video_model)
                    return dict(placed, state='joined', video_model=video_model, **fast)
                placed = dict(placed, video_model=video_model)
        finally:
            self.leased = False
            lease.__exit__(None, None, None)
        if halt.is_set():
            return dict(placed, state='cancelled', **fast)
        # The worker is kept as after a video: released when idle, under pressure or for another task.
        held = preloaded_engine(video_model)
        # A video model that was there already, from the last video, is not one loaded ahead.
        ahead = True if video_model and video_model.get('state') == 'loaded' else None
        owner.finished(warm=True, ahead=ahead, gpu=machine.get('gpu_uuid'), **({'decisions': held} if held else {}))
        self.wait_for_file_read(halt)
        if halt.is_set():
            return dict(placed, state='cancelled', **fast)
        # An encoder that is not on the card is read into memory: the first video then takes it from there. Only now, when the
        # engine has started and the card is loaded: the two at once are the heaviest moment of a start.
        read = self.read_ahead(root, machine, encoder=placed.get('state') in NOT_PLACED, decoder=True, settings=settings)
        return dict(placed, video_files=read['state'], decoder_read=read.get('decoder_read', False), **fast,
                    **({'decoder_skipped': read['decoder_skipped']} if read.get('decoder_skipped') else {}))

    def build_fast(self, root, machine, environment, halt, request):
        """Build the fastest mode's adapter folder in the child a video uses for it (fast_tier), on the CPU; stopped
        at once when a task starts. {'state': 'built', 'cache', 'seconds'}, 'cancelled' or 'failed'; never raises."""
        import subprocess
        from . import processes
        root = Path(root)
        request_path, result = root / 'video-warm-fast-request.json', root / 'video-warm-fast-result.json'
        started = time.monotonic()
        try:
            result.unlink(missing_ok=True)
            request_path.write_text(json.dumps(dict(request, result=str(result))), encoding='utf-8')
            env = dict(environment, CUDA_VISIBLE_DEVICES='', PYTHONUNBUFFERED='1')
            with open(root / 'video-warm-fast.log', 'ab') as log:
                process = processes.popen([machine['python'], '-m', 'freevideo_engine.fast_tier', '--request',
                                           str(request_path)], env=env, stdout=log, stderr=subprocess.STDOUT,
                                          start_new_session=True)
        except Exception as error:
            logging.warning('[FreeVideo] The fastest mode was not prepared ahead: %s', error)
            return dict(state='failed', reason=str(error))
        logging.info('[FreeVideo] Preparing the fastest mode ahead of its first video')
        while process.poll() is None:
            if halt.is_set() or self.busy():
                processes.stop(process)
                logging.info('[FreeVideo] Preparing the fastest mode stopped: another task started')
                return dict(state='cancelled')
            halt.wait(FAST_SETUP_POLL_SECONDS)
        if process.returncode:
            logging.warning('[FreeVideo] The fastest mode was not prepared ahead: exit %s (video-warm-fast.log)',
                            process.returncode)
            return dict(state='failed', code=process.returncode)
        try:
            cache = json.loads(result.read_text(encoding='utf-8'))['cache']
        except (OSError, ValueError, KeyError, TypeError) as error:
            return dict(state='failed', reason=str(error))
        seconds = round(time.monotonic() - started, 1)
        logging.info('[FreeVideo] The fastest mode was prepared ahead in %.1f s', seconds)
        return dict(state='built', cache=cache, seconds=seconds)

    @staticmethod
    def joined_with(owner, video_model):
        """A video waited for this preload and now takes the worker: what it finds there, as a kept worker's decision
        says it (the video takes the decisions before its engine starts); nothing when the preload left no model."""
        from .resident_process import held_summary
        held = preloaded_engine(video_model)
        if held is not None:
            owner.record(action='kept', reason='joined', **held_summary(held))

    @staticmethod
    def wait_for_file_read(halt):
        """A file read that is still running (the start's read of the encoder file) ends before the video files are
        read: scheduling another read stops the one under way, and a placement that ended sooner would cut it short.
        A video or a picture that starts stops that read itself (IDLE.stop), so the wait ends with it."""
        from .encoder_prewarm import IDLE
        thread = IDLE.thread
        while thread is not None and thread.is_alive() and not halt.is_set():
            thread.join(timeout=.25)

    @staticmethod
    def place(endpoint, machine, environment, descriptor, halt):
        from . import resident_process, server_mode
        from .hardware import detect
        from .idle_encoder import place_now
        from .kernel_capabilities import available_backends
        from .policy import choose
        hardware = detect()
        # Plans from the saved kernel checks and never runs them: a check cannot be stopped for a video, and this
        # process (ComfyUI's own Python) is not the one the video runs in, so its checks never match the video's and
        # would run again at every start. The video runs its checks in its own process.
        policy = choose(hardware, available_backends=available_backends(hardware, probe_missing=False),
                        allow_capacity_trial=True)
        environment = dict(environment)
        environment.pop(resident_process.ENV, None)
        return place_now(endpoint, dict(encoder=machine.get('encoder'), comfy_root=machine.get('comfy_root'),
                                        model_paths=machine.get('model_paths')),
                         descriptor=descriptor, environment=environment, directory=Path(endpoint).parent,
                         gpu_budget_bytes=policy.gpu_budget_bytes, ram_budget_bytes=policy.ram_budget_bytes,
                         allocator=policy.allocator_config, limits=dict(system=hardware.system), stop=halt, ahead=not server_mode.enabled())

    def preload(self, endpoint, environment, descriptor, halt, settings, gpu=None):
        """place_engine, marked as under way so that a video with the same geometry waits for it (stop(join=...)).
        Returns (result, joined): joined when such a video waits, and the warm-up then gives it the lease at once."""
        with self.mutex:
            joined = self.joined
            self.preloading = (settings or {}).get('geometry')
            self.progress_at = time.monotonic()
        log = Path(endpoint).parent / 'engine-preload-worker.log'
        # The figures at the last progress (worker memory, its guard metric, bytes read from storage, bytes read, card
        # memory; then the log size), and the last slow reading (bytes read and card memory) with its time.
        marks, slow = [None], dict(at=None, values=(None, None, None))

        def progress(sample, pid=None):
            from .system import inference_memory_sample
            try:
                size = log.stat().st_size
            except OSError:
                size = 0
            try:
                memory = (sample.get('rss_bytes'), inference_memory_sample(sample))
            except Exception:
                memory = (None, None)  # An unreadable sample is no progress; the others still count.
            now = time.monotonic()
            if slow['at'] is None or now - slow['at'] >= READ_EVERY_SECONDS:
                read = worker_reads(pid) if pid is not None else (None, None)
                try:
                    card = worker_card_bytes(gpu)
                except Exception:
                    card = None
                slow.update(at=now, values=(*read, card))
            current = (*memory, *slow['values'], size)
            previous = marks[0]
            moved = previous is None or current[-1] > previous[-1] or any(
                type(new) is int and type(old) is int and abs(new - old) >= PROGRESS_BYTES
                for new, old in zip(current[:-1], previous[:-1]))
            if moved:
                marks[0] = current
                with self.mutex:
                    self.progress_at = now
        try:
            result = self.place_engine(endpoint, environment, descriptor, halt, settings, progress=progress)
        finally:
            with self.mutex:
                self.preloading = None
                waited = joined.is_set()
        return result, waited

    @staticmethod
    def place_engine(endpoint, environment, descriptor, halt, value=None, progress=None):
        """The video model with the last video's settings (``value``, from engine_preload.recall) into the resident
        worker, under the caller's lease. ``progress`` is called with each memory sample of the worker and its process id
        (watch)."""
        from . import engine_preload, resident_process
        from .idle_encoder import PreloadCancelled, watch
        from .monitoring import save
        from .ram import ProcessMemory
        if value is None:
            value = engine_preload.recall()
        if value is None:
            return dict(state='skipped', reason='no_settings')
        environment = dict(environment, **{resident_process.ENV: str(endpoint)})
        try:
            held = resident_process.status(environment)
        except Exception:
            held = None
        allocator = value.get('allocator') or ''
        current = held.get('allocator_config') if isinstance(held, dict) else None
        if current is not None and current != allocator:
            # Another allocator restarts the worker and loses what it holds: the video loads its model as before.
            result = dict(state='skipped', reason='allocator_changed')
            logging.info('[FreeVideo] Video model not preloaded: the last video used other allocator settings')
            return result
        environment.update(PYTORCH_ALLOC_CONF=allocator, PYTORCH_CUDA_ALLOC_CONF=allocator)
        directory = Path(endpoint).parent
        result_path, cancelled = directory / 'engine-preload.json', directory / 'engine-preload.cancel'
        request_path = directory / 'engine-preload-worker.json'
        for item in (result_path, cancelled):
            item.unlink(missing_ok=True)
        save(request_path, engine_preload.worker_request(value, metrics=result_path, cancel=cancelled))
        result, memory, workers = dict(state='skipped'), ProcessMemory(), []
        try:
            result.update(watch(endpoint, request_path, environment, descriptor, result_path, cancelled,
                                int(value.get('ram_budget_bytes') or 1 << 62), result, memory, held=workers,
                                stop=halt, module='freevideo_engine.worker', capability=engine_preload.CAPABILITY,
                                progress=progress))
        except PreloadCancelled as error:
            if workers:
                try:
                    workers[0].stop_request(grace=.5)
                except BaseException:
                    pass
            result.update(state='cancelled', reason=str(error))
        except Exception as error:
            result.update(state='cancelled' if halt.is_set() else 'failed', error_type=type(error).__name__,
                          reason=log_tail(str(error), 300))
        result.pop('success', None)
        geometry = value.get('geometry') or {}
        logging.info('[FreeVideo] Video model preload with the last video settings (%sx%s, %s s): %s%s',
                     geometry.get('width'), geometry.get('height'), geometry.get('requested_seconds'),
                     result.get('state'), (' (%s)' % result['reason']) if result.get('reason') else
                     (' in %.1f s' % result['seconds']) if result.get('seconds') is not None else '')
        return result

    def cancel(self):
        """The page left the panel: the warm-up it asked for and its own file read stop; a kept worker stays to its idle
        hold. A load the engine started itself (at start, or again after pressure) goes on to its end, and its worker
        then stays like any other (a page closed or reloaded while it loads would otherwise leave the card empty); a
        video or a picture still stops it at once (stop)."""
        from .encoder_prewarm import IDLE
        with self.mutex:
            engine = self.alive() and self.origin != 'page'
        if engine:
            return dict(warm='kept', reason=self.origin)
        self.stop()
        if IDLE.report is not None and Path(IDLE.report).name == 'video-warm.json':
            IDLE.stop()
        return dict(warm='cancelled')

    def stop(self, timeout=8., join=None, cancelled=None, on_wait=None):
        """A video or a picture starts, or the page left: the warm-up stops; the file read stops with IDLE.stop().

        ``join`` is the geometry of a video that starts (request_geometry). While the video model is being preloaded
        with that same geometry, the video waits for the preload instead of stopping it, and then uses the loaded model
        (the worker still compares every setting: a hit or a miss). The wait ends when ``cancelled()`` says the video
        was cancelled, when the preload made no progress for JOIN_STALL_SECONDS, or after JOIN_LIMIT_SECONDS; the
        warm-up is then stopped as before."""
        from .idle_encoder import KEPT_YIELD_SECONDS
        current = threading.current_thread()
        with self.mutex:
            thread, halt = self.thread, self.halt
            waiting = (join is not None and self.preloading is not None and self.preloading == join
                       and thread is not None and thread is not current and thread.is_alive())
            if waiting:
                self.joined.set()
        if waiting:
            logging.info('[FreeVideo] The video waits for the video model preload under way with the same settings')
            if on_wait is not None:
                try:
                    on_wait()   # the page shows the model loading while this video waits (generation.run)
                except Exception:
                    logging.warning('[FreeVideo] Could not show that the video waits for the video model', exc_info=True)
            began = time.monotonic()
            reason = None
            while thread.is_alive():
                thread.join(JOIN_POLL_SECONDS)
                if not thread.is_alive():
                    break
                if cancelled is not None and cancelled():
                    reason = 'the video was cancelled'
                    break
                with self.mutex:
                    still = time.monotonic() - (self.progress_at or began)
                if still >= JOIN_STALL_SECONDS:
                    reason = 'the preload made no progress for %.0f s' % JOIN_STALL_SECONDS
                    break
                if time.monotonic() - began >= JOIN_LIMIT_SECONDS:
                    reason = 'the preload took longer than %.0f s' % JOIN_LIMIT_SECONDS
                    break
            if reason is None:
                logging.info('[FreeVideo] The video joined the video model preload after %.1f s',
                             time.monotonic() - began)
                return dict(warm='joined')
            logging.info('[FreeVideo] The video stopped waiting for the video model preload: %s', reason)
            with self.mutex:
                self.joined.clear()
        halt.set()
        if thread is not None and thread is not threading.current_thread():
            # The placement's watch() decides its yield time (longer while the worker keeps video models); this
            # only bounds a warm-up that hangs.
            limit = max(timeout, KEPT_YIELD_SECONDS + 2.)
            thread.join(timeout=limit)
            if thread.is_alive():
                # The request then waits for the GPU lease on its own; this line names who kept it.
                logging.warning('[FreeVideo] Video warm-up did not stop within %.0f s; it still holds the GPU.', limit)
        return dict(warm='cancelled')


WARMER = None


def lease_held():
    """True while this engine's video warm-up holds the installation lease: a starting video stops it next
    (background_compile.BackgroundCompile.stop)."""
    return WARMER is not None and WARMER.leased


def warmer(installation=None, busy=None):
    """The one warmer of this engine, made on first use."""
    global WARMER
    if WARMER is None and installation is not None:
        WARMER = VideoWarmer(installation, busy=busy)
    return WARMER


def stop(join=None, cancelled=None, on_wait=None):
    """Stop the warm-up for a task that starts; a video passes its geometry as ``join``, and ``on_wait``, called once
    when it starts to wait for the preload under way (see VideoWarmer.stop)."""
    if WARMER is not None:
        return WARMER.stop(join=join, cancelled=cancelled, on_wait=on_wait)
    return dict(warm='cancelled')

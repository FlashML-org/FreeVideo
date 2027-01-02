"""One rewrite or ask job per process: model, CUDA context and private commit die together."""
import contextlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import traceback
from .. import picture_size
from ..picture_open import open_picture

PRESTART_ENV = 'FREEVIDEO_PROMPT_PRESTART_WORKER'
PRESTART_TIMEOUT_ENV = 'FREEVIDEO_PROMPT_PRESTART_TIMEOUT_SECONDS'


def process_memory(pid=None):
    """Import footprint only; Windows residency and commit are distinct."""
    import psutil
    pid = os.getpid() if pid is None else pid
    if os.name == 'nt':
        from ..win32 import process_memory as counters
        row = counters(pid)
        return dict(rss_bytes=row['rss_bytes'], private_bytes=row['private_commit_bytes'],
                    private_working_set_bytes=row['private_working_set_bytes'],
                    private_commit_bytes=row['private_commit_bytes'], metric='windows_private')
    process = psutil.Process(pid)
    rss = process.memory_info().rss
    try:
        private = process.memory_full_info().uss
        metric = 'uss'
    except (psutil.Error, OSError, AttributeError):
        private, metric = rss, 'rss_fallback'
    return dict(rss_bytes=rss, private_bytes=private, metric=metric)


def request_memory(stats):
    """Credit this waiting worker, rather than its stale launch-time headroom."""
    import psutil
    own = process_memory()
    physical = psutil.virtual_memory().available
    stats.update(request_memory_metric=own['metric'], request_memory_physical_available_bytes=physical,
                 request_memory_rss_bytes=own['rss_bytes'], request_memory_private_bytes=own['private_bytes'])
    if os.name == 'nt':
        from ..win32 import memory_status
        commit = memory_status()['commit_available_bytes']
        physical_credit = physical + own['private_working_set_bytes']
        commit_credit = commit + own['private_commit_bytes']
        stats.update(request_memory_commit_available_bytes=commit,
                     request_memory_private_working_set_bytes=own['private_working_set_bytes'],
                     request_memory_private_commit_bytes=own['private_commit_bytes'],
                     request_memory_physical_with_worker_bytes=physical_credit,
                     request_memory_commit_with_worker_bytes=commit_credit)
        available = min(physical_credit, commit_credit)
    else:
        available = physical + own['private_bytes']
    stats['request_memory_with_worker_bytes'] = available
    return available


def import_dependencies():
    # Resolve lazy Transformers classes here, without loading config or weights.
    os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1')
    import torch
    import transformers
    from transformers import AutoProcessor, Qwen3VLForConditionalGeneration
    return torch, transformers


def wait_request(timeout):
    """A pipe read in a daemon thread works on Windows as well as POSIX.

    On timeout the process exits, dropping the blocked reader and its pipe.
    EOF with no request is an ordinary idle exit.
    """
    import queue
    import threading
    received = queue.Queue()
    def read():
        try:
            chunks, remaining = [], 1024 * 1024
            while remaining:
                chunk = os.read(sys.stdin.fileno(), min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            received.put(b''.join(chunks))
        except Exception as error:
            received.put(error)
    threading.Thread(target=read, daemon=True).start()
    try:
        value = received.get(timeout=timeout)
    except queue.Empty:
        return None
    if isinstance(value, Exception):
        raise value
    return value or None


def available_memory():
    import psutil
    available = psutil.virtual_memory().available
    if os.name == 'nt':
        from ..win32 import memory_status
        available = min(available, memory_status()['commit_available_bytes'])
    return available


class Cancelled(BaseException):
    """Raised by a stop signal between Python operations, never inside a GPU call."""


def stop_on_signal():
    """Stop like a finished run: no hard exit while weights or tokens are on their way to the GPU."""
    import signal
    names = [signal.SIGTERM, signal.SIGINT] + ([signal.SIGBREAK] if os.name == 'nt' else [])
    def stop(*_):
        for name in names:
            signal.signal(name, signal.SIG_IGN)
        raise Cancelled()
    for name in names:
        signal.signal(name, stop)


def settle():
    torch = sys.modules.get('torch')
    if torch is not None and torch.cuda.is_initialized():
        try:
            torch.cuda.synchronize()
        except (RuntimeError, OSError):
            pass


def emit(**value):
    print(json.dumps(value, ensure_ascii=True), flush=True)


def gpu_snapshot(stats):
    torch = sys.modules.get('torch')
    if torch is not None and torch.cuda.is_initialized():
        try:
            from .. import room
            free, total = room.says(torch=torch)
            memory = torch.cuda.memory_stats()
            stats.update(gpu_peak_allocated_bytes=torch.cuda.max_memory_allocated(),
                         gpu_peak_reserved_bytes=torch.cuda.max_memory_reserved(),
                         gpu_free_bytes=free, gpu_total_bytes=total,
                         gpu_allocator_ooms=memory.get('num_ooms'),
                         gpu_alloc_retries=memory.get('num_alloc_retries'))
            # Where the card's memory is at this moment: the allocator's pool, the tensors in it, and the
            # rest (CUDA context, kernel modules, other programs), which the allocator cannot give back.
            reserved, allocated = memory.get('reserved_bytes.all.current'), memory.get('allocated_bytes.all.current')
            if type(reserved) is int and type(allocated) is int:
                stats.update(gpu_reserved_bytes=reserved, gpu_allocated_bytes=allocated,
                             gpu_outside_allocator_bytes=max(0, total - free - reserved))
            # Which attention kernels PyTorch may pick at this moment (1 = allowed). With flash and cuDNN
            # unavailable the math kernel is the fallback, which needs far more memory for long inputs.
            switches = []
            for name in ('flash', 'mem_efficient', 'math', 'cudnn'):
                check = getattr(getattr(getattr(torch, 'backends', None), 'cuda', None), name + '_sdp_enabled', None)
                if check is not None:
                    switches.append('%s=%d' % (name, bool(check())))
            if switches:
                stats['sdp_switches'] = ','.join(switches)
        except (RuntimeError, OSError):
            stats['gpu_sample_unavailable'] = True


def tried_bytes(error):
    """The size in the allocator's "Tried to allocate 3.60 GiB" as a number of bytes; None without it."""
    found = re.search(r'tried to allocate ([0-9]{1,12}(?:\.[0-9]{1,6})?) (b|kib|mib|gib)\b', str(error).lower())
    if found:
        return int(float(found.group(1)) * {'b': 1, 'kib': 2**10, 'mib': 2**20, 'gib': 2**30}[found.group(2)])
    return None


def failure(error, mode='rewrite'):
    """Keep stack locations and typed causes, never arbitrary exception text.

    Tokenizers may quote only a fragment of either draft: replacing the full
    prompt in an exception is not sufficient to make that exception private.
    """
    allowed = {'split_failed', 'ram_space', 'image_size', 'context_length', 'invalid_output', 'out_of_memory'}
    message = str(error)
    fallback = 'ask_failed' if mode == 'ask' else 'rewrite_failed'
    code = message if message in allowed else 'out_of_memory' if 'out of memory' in message.lower() else fallback
    # Who ran out: the allocator ("Tried to allocate ...", after it gave back its cache) or a CUDA call
    # outside it ("CUDA error: out of memory", e.g. loading a kernel). One of two fixed words, never the text.
    source = None if code != 'out_of_memory' or message == 'out_of_memory' else \
        'allocator' if 'tried to allocate' in message.lower() else 'cuda_runtime'
    frames = [dict(module=Path(f.filename).name, function=f.name, line=f.lineno)
              for f in traceback.extract_tb(error.__traceback__)]
    result = dict(error=code, exception=type(error).__name__, error_details=frames)
    if source:
        result['oom_source'] = source
    from .rules import ContextLength, InvalidOutput
    if isinstance(error, InvalidOutput):
        result['output_rejection'] = error.details
    if isinstance(error, ContextLength):
        result['context'] = error.details
    return result


def begin(stats):
    """Imports and the available-RAM readings shared by every mode; returns checkpoint()."""
    started = time.monotonic()
    if 'available_memory_at_start_bytes' not in stats:
        stats['available_memory_at_start_bytes'] = available_memory()
    import hashlib
    stats['code_sha256'] = {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                            for name in ('core.py', 'worker.py', 'rules.py', 'skills.py')}
    emit(phase='loading', diagnostics=dict(stats))
    torch, transformers = import_dependencies()
    if 'prewarm_import_seconds' not in stats:
        stats['import_seconds'] = time.monotonic() - started
    stats.update(torch_version=torch.__version__,
                 transformers_version=transformers.__version__, cuda_version=torch.version.cuda,
                 platform=sys.platform, python_version=sys.version.split()[0])
    def checkpoint(stage, phase='loading', **extra):
        stats['stage'] = stage
        stats['worker_seconds'] = time.monotonic() - started
        gpu_snapshot(stats)
        emit(phase=phase, diagnostics=dict(stats), **extra)
    stats['available_memory_before_load_bytes'] = available_memory()
    torch.set_num_threads(min(8, os.cpu_count() or 1))
    return torch, checkpoint


def open_image(path, ratio=False):
    """The picture as the model sees it; with ratio, also its shape as W:H in lowest terms after EXIF
    orientation and before the reduction."""
    from PIL import Image, ImageOps
    try:
        source = open_picture(path)
    except Image.DecompressionBombError:        # more than picture_open.MOST_PIXELS
        raise ValueError('image_size') from None
    with source:
        width, height = source.size if source.getexif().get(0x0112, 1) not in (5, 6, 7, 8) else source.size[::-1]
        shape = '%d:%d' % (width // math.gcd(width, height), height // math.gcd(width, height))
        if width * height > 50_000_000:         # a photo this large is read smaller where its kind allows it: far less memory
            source.draft('RGB', (1536, 1536))
        ImageOps.exif_transpose(source, in_place=True)      # no second whole picture beside the first: 0.8 GB at 200 megapixels
        image = picture_size.shrink(source if source.mode == 'RGB' else source.convert('RGB'), 768)
        if image is source:
            image = source.copy()       # the file's own is closed below
    return (image, shape) if ratio else image


def tokenize(processor, messages, max_pixels=512 * 32 * 32):
    return processor.apply_chat_template(messages, tokenize=True, add_generation_prompt=True,
        return_dict=True, return_tensors='pt', processor_kwargs={'images_kwargs': {'max_pixels': max_pixels}})


# Available RAM each placement needs. A GPU-resident load reads one layer at a
# time into a small buffer; its figure covers the whole worker and is checked
# against the reading taken when the worker starts (on Windows the imports and
# CUDA context alone take about 2.5 GB of commit). Other placements map and
# merge the whole model in RAM; theirs is checked after the imports.
RESIDENT_RAM = 4 * 2**30
STREAMED_RAM = 6 * 2**30   # download-card figure for 6 GB cards: resident part plus the streamed layers' host copy
MAPPED_RAM = 11 * 2**30


# GPU space beside the weights and the KV cache: prefill activations, a
# widened int8 weight, the per-layer merge while loading and allocator slack.
WORKING_VRAM = 3 * 2**28
OUTPUT_TOKENS = 1800
# GPU memory a worker holds outside the allocator's pool (CUDA context, kernel modules, library
# handles): 660-700 MiB in every measured run, whatever the request. A card whose free memory
# the plan filled to the last byte had nothing left for it and failed after the allocator
# reported no out-of-memory.
NON_ALLOCATOR_VRAM = 3 * 2**28


def kv_positions(input_tokens, answer_tokens=None):
    """Cache positions reserved for a request: the input and its rewrite, then a
    correction retry that resends both with a short instruction and writes another.
    A retry that would need more is skipped when the model is held on the GPU.
    With answer_tokens, only one answer of that length is reserved (no retry)."""
    if answer_tokens is not None:
        return input_tokens + answer_tokens + 256
    return input_tokens + 2 * OUTPUT_TOKENS + 256


def input_limit(stats, most=6500):
    """The longest input of a rewrite; the writing styles in it are on top of what the words and pictures have."""
    return most + stats.get('skill_tokens', 0)


def count_skills(processor, value, stats):
    """Note what the writing styles take of the input."""
    from . import skills
    text = skills.framed(value.get('skills'))
    if text:
        stats['skill_tokens'] = len(processor.tokenizer(text, add_special_tokens=False).input_ids)


def without_skills(value, stats, why):
    """The same request without its writing styles, and in stats why they are not used (skills.told)."""
    stats.pop('skill_tokens', None)
    stats['skills_unused'] = why
    return {key: item for key, item in value.items() if key != 'skills'}


def worse(plan, bare, skills):
    """Whether the styles cost a request more than words: the room to correct an answer, the picture part on the card, or the layers all
    being there. `bare` is the placement without their `skills` tokens; a few more layers in the computer's memory where some are anyway do not count."""
    return bool(bare and (plan['positions'] - skills < bare['positions'] or plan['vision_on_host'] and not bare['vision_on_host']
                          or plan['keep'] is not None and bare['keep'] is None))


def placed(folder, torch, value, stats, checkpoint, prepare):
    """(model, device, what `prepare(value)` made of the request). The writing styles never cost a request its place: where the
    model fits, or fits as well (worse), only without them, or is tried against the figures, the request is written without them."""
    if value.get('skills') and (stats.get('try_card') or stats.get('try_ram')):
        value = without_skills(value, stats, 'memory')
    made = prepare(value)
    try:
        return (*load_model(folder, torch, stats, checkpoint), made)
    except ValueError as error:
        if str(error) not in ('out_of_memory', 'ram_space', 'skill_space') or 'skill_tokens' not in stats:
            raise
    for name in ('placement_refused', 'gpu_free_needed_bytes', 'gpu_free_needed_text_only_bytes', 'gpu_free_needed_with_images_bytes'):
        stats.pop(name, None)       # of the request with them
    made = prepare(without_skills(value, stats, 'memory'))
    return (*load_model(folder, torch, stats, checkpoint), made)


def reserved_tokens(stats):
    """Prompt length to reserve KV space for; a batch of questions runs one at a time."""
    tokens = stats.get('input_tokens', 6500)
    if isinstance(tokens, list):
        tokens = max((t for t in tokens if t <= 6500), default=6500)
    return tokens


def kv_bytes(stored, input_tokens, answer_tokens=None):
    keys = [row for name, row in stored.items() if name.endswith('self_attn.k_proj.weight')]
    per_token = 2 * len(keys) * (keys[0]['shape'][0] if keys else 0) * 2  # K and V, bf16
    return per_token * kv_positions(input_tokens, answer_tokens)


# Apple GPU for the prompt model on a Mac. Its memory is the computer's own, so every byte is counted once, against
# two limits: what Metal advises for one process, and what the computer has free now. The weights are read a layer at
# a time straight to the Metal device, without the tower when a request has no pictures; int8 rows only when bf16 does
# not fit. Any failure on the Apple GPU runs the request again on the CPU (see run()) where the memory allows it.
APPLE_GPU_SPARE = 2**31   # of Metal's advised limit: left to the video model, the desktop and the allocator beyond the plan
APPLE_RAM_SPARE = 2**30   # of the free memory: left to the system and the programs that are open
TRIED_RAM_FLOOR = 2**29  # What a run made with less than its figure leaves free while it reads the model (service.RAM_FLOOR).
APPLE_RAM = 9 * 2**30     # what the download card states: int8 rows with pictures and the longest input, the process itself and the spare; worked out, not measured


def apple_gpu(torch, stats):
    """Metal's advised limit in bytes when this Mac may run the prompt model on its GPU, else None; the reason goes to the report."""
    if sys.platform != 'darwin':
        return None
    if stats.get('cpu_only') or os.environ.get('FREEVIDEO_PROMPT_VLM_DEVICE', '').strip().lower() == 'cpu':
        stats['apple_gpu_skipped'] = 'cpu_only'
        return None
    try:
        if torch.backends.mps.is_available():
            return int(torch.mps.recommended_max_memory())
    except (AttributeError, RuntimeError, TypeError, ValueError):
        pass
    stats['apple_gpu_skipped'] = 'unavailable'
    return None


def apple_plan(torch, stats, weights, shapes, available):
    """How this Mac's GPU holds the model: dict(precision, needed, floor, skip_vision), or None for the CPU.

    `available` was read after the imports, so the process itself is already out of it. Raises ram_space when Metal
    could hold the model and only free memory is short, unless the CPU, which reads the whole model, has enough."""
    from . import int8
    limit = apple_gpu(torch, stats)
    if limit is None:
        return None
    skip_vision = not stats.get('image_count')
    if skip_vision:
        weights -= sum(row['bytes'] for name, row in shapes.items() if name.startswith('model.visual.'))
    # One answer is reserved. A correction asked for again needs a few hundred MB more, which the spare covers.
    working = kv_bytes(shapes, reserved_tokens(stats), stats.get('answer_tokens', OUTPUT_TOKENS)) + WORKING_VRAM + \
        stats.get('video_vram_bytes', 0)
    sizes = dict(bf16=weights + working, int8=weights - int8.saved_bytes(shapes) + working)
    stats.update(apple_gpu_limit_bytes=limit, apple_gpu_needed_bytes=sizes['bf16'] + APPLE_GPU_SPARE,
                 apple_gpu_int8_needed_bytes=sizes['int8'] + APPLE_GPU_SPARE)
    held = [name for name, size in sizes.items() if size + APPLE_GPU_SPARE <= limit]
    for name in held:
        if sizes[name] + APPLE_RAM_SPARE <= available:
            return dict(precision=name, needed=sizes[name] + APPLE_RAM_SPARE, floor=working + APPLE_RAM_SPARE // 2, skip_vision=skip_vision)
    stats['apple_gpu_skipped'] = 'free_memory' if held else 'memory'
    if held and available < MAPPED_RAM and stats.get('try_ram'):
        # Everything of ours was let go and it is still less than the figure: the smallest way is tried, and stopped only when
        # the computer's memory really runs out.
        stats.pop('apple_gpu_skipped')
        return dict(precision=held[-1], needed=sizes[held[-1]] + APPLE_RAM_SPARE, floor=TRIED_RAM_FLOOR, skip_vision=skip_vision)
    if held and available < MAPPED_RAM:
        stats.update(ram_required_bytes=sizes[held[-1]] + APPLE_RAM_SPARE, ram_available_bytes=available)
        raise ValueError('ram_space')
    return None


def retry_allowed(tokens, stats, answer_tokens=OUTPUT_TOKENS):
    """A correction retry must fit the context limit and, on the GPU, the reserved cache."""
    if tokens + answer_tokens > stats.get('kv_positions', tokens + answer_tokens):
        stats['dialogue_retry_skipped'] = 'gpu_space'
        return False
    return tokens <= input_limit(stats)


def placement(weights, int8_saving, kv, allocator_budget):
    """'bf16' or 'int8' when weights, KV and working space fit the GPU, else None
    (map in RAM and run the layers that do not fit from there).

    Cards that cannot hold bf16 weights (8-10 GB) would otherwise run part of
    every token from system RAM, about 1 token/s on Windows.
    """
    room = allocator_budget - kv - WORKING_VRAM
    return 'bf16' if weights <= room else 'int8' if weights - int8_saving <= room else None


def gpu_plan(weights, stored, free, input_tokens, answer_tokens, text_only, extra=0, vision_gpu_only=False):
    """The GPU placement for `free` allocator bytes, or None when none fits.

    Best first: bf16 or int8 resident, then int8 with the later layers streamed
    from host memory. A text-only request does not load the vision tower, so it
    is planned without it, and when nothing else fits it reserves the cache for
    one answer (no correction retry). A request with images runs the vision
    tower on the CPU only when nothing fits otherwise, and keeps the retry: a
    rewrite that misses a picture reference fails without it."""
    from . import int8
    vision = sum(row['bytes'] for name, row in stored.items() if name.startswith('model.visual.'))
    saving = int8.saved_bytes(stored)
    def fit(answer, on_host):
        kv = kv_bytes(stored, input_tokens, answer) + extra
        size = weights - vision if on_host else weights
        plan = dict(kv=kv, positions=kv_positions(input_tokens, answer), vision_on_host=on_host,
                    vision_bytes=vision if on_host else 0, keep=None, host_bytes=0)
        precision = placement(size, saving, kv, free)
        if precision:
            return dict(plan, precision=precision)
        streamed = int8.resident_layers(size, stored, free - kv - WORKING_VRAM)
        if streamed:
            return dict(plan, precision='int8', keep=streamed[0], host_bytes=streamed[1])
        return None
    if kv_positions(input_tokens, answer_tokens) >= kv_positions(input_tokens):
        answer_tokens = None
    if text_only:
        # The tower is never read: it takes neither GPU nor host memory.
        options = ((None, True), (answer_tokens, True))
    elif vision_gpu_only:
        # Many frames through the tower on the CPU would take minutes: lower the frames instead (reverse prompt).
        options = ((None, False),)
    else:
        options = ((None, False), (None, True))
    for answer, on_host in dict.fromkeys(options):
        plan = fit(answer, on_host)
        if plan:
            return plan
    return None


def gpu_needed(weights, stored, free, input_tokens, answer_tokens, text_only, extra=0, vision_gpu_only=False):
    """The fewest allocator bytes, to 32 MiB, for which gpu_plan finds a placement."""
    step = 32 * 2**20
    low, high = free // step, -(-(weights + 2 * kv_bytes(stored, input_tokens) + extra + WORKING_VRAM) // step)
    while low + 1 < high:
        middle = (low + high) // 2
        if gpu_plan(weights, stored, middle * step, input_tokens, answer_tokens, text_only, extra, vision_gpu_only):
            high = middle
        else:
            low = middle
    return high * step


def load_model(folder, torch, stats, checkpoint):
    """Weights, FreeToken operators and GPU placement; returns (model, device)."""
    from . import core, int8
    from .load import stored
    checkpoint('placement')
    placing = time.monotonic()
    shapes = stored(folder)
    weights = sum(row['bytes'] for row in shapes.values())
    resident = None
    keep = None
    host_bytes = 0
    weight_budget = 0
    vision_bytes = 0
    skip_vision = False
    if torch.cuda.is_available():
        from .. import room as account
        # On Windows this process's part of the card: what other programs hold is left out of it already.
        reading = account.share(keep=0)
        reading = account.left() if reading is None else reading
        stats.update(gpu_name=torch.cuda.get_device_name(), gpu_free_before_load_bytes=reading,
                     gpu_total_bytes=torch.cuda.get_device_properties(torch.cuda.current_device()).total_memory,
                     gpu_compute_capability=list(torch.cuda.get_device_capability()),
                     gpu_capability='%d.%d' % torch.cuda.get_device_capability())
        limit = account.hold(keep=256 * 2**20)
        enforced = limit is not None
        free = min(reading, limit) if enforced else reading
        tokens = reserved_tokens(stats)
        answer = stats.get('answer_tokens', OUTPUT_TOKENS)
        video = (stats.get('video_vram_bytes', 0), bool(stats.get('video_frames')))
        def place(budget):
            return gpu_plan(weights, shapes, budget, tokens, answer, not stats.get('image_count'), *video)
        # Plan against what is left after the CUDA context and kernels, which the allocator's
        # limit does not cover; the Windows limit already leaves the 256 MiB growth reserve.
        extra = min(max(0, int(stats.get('extra_vram_reserve_bytes') or 0)), 4 * 2**30)
        margin = NON_ALLOCATOR_VRAM - (256 * 2**20 if enforced else 0) + extra
        plan = place(free)
        spare = place(free - margin) if free > margin else None
        while spare is None and extra > 2**30:          # so much is not to be had: as much as there is a plan for
            extra, margin = extra - 2**30, margin - 2**30
            spare = place(free - margin) if free > margin else None
        # Only a placement that keeps every layer on the GPU is planned with the margin, and only while
        # the margin does not push the layers out to host memory (about 1 token/s); cards that already
        # stream layers keep their plan. After a run that ran out of memory the margin is kept regardless.
        if spare and (extra or plan and plan['keep'] is None and spare['keep'] is None):
            plan, free_plan = spare, free - margin
            stats['gpu_non_allocator_reserve_bytes'] = margin + (256 * 2**20 if enforced else 0)
            if enforced and margin > 0:
                account.hold(keep=NON_ALLOCATOR_VRAM + extra)
        else:
            free_plan = free
            stats['gpu_non_allocator_reserve_bytes'] = 0
        free = free_plan
        if not plan and stats.get('try_card'):
            # The figures say no, and everything of ours has left the card: the smallest placement is tried all the
            # same. A card that is really too full says so itself (on Windows through the allocator's limit).
            needed = gpu_needed(weights, shapes, free, tokens, answer, not stats.get('image_count'), *video)
            plan = place(needed)
            stats.update(placement_tried='gpu_free_below_floor', gpu_free_needed_bytes=needed)
        skills = stats.get('skill_tokens', 0)
        if plan and skills and worse(plan, gpu_plan(weights, shapes, free, tokens - skills, answer, not stats.get('image_count'), *video), skills):
            raise ValueError('skill_space')
        # When the layers do not all fit, keep activation/KV space and the
        # desktop outside the budget for the layers that stay on the GPU.
        weight_budget = min(9 * 2**30, max(0, free - 2 * 2**30))
        positions = plan['positions'] if plan else kv_positions(tokens)
        stats.update(gpu_allocator_budget_bytes=free, gpu_weight_budget_bytes=weight_budget,
                     gpu_kv_reserve_bytes=plan['kv'] if plan else kv_bytes(shapes, tokens))
        if plan:
            resident, keep, host_bytes = plan['precision'], plan['keep'], plan['host_bytes']
            # A request without pictures never runs the tower, so it is not read at all: no GPU
            # memory and no host copy. One with pictures that does not fit keeps it in host memory.
            skip_vision = plan['vision_on_host'] and not stats.get('image_count')
            vision_bytes = 0 if skip_vision else plan['vision_bytes']
            stats.update(vision_device='unloaded' if skip_vision else 'cpu' if plan['vision_on_host'] else 'gpu',
                         kv_reserve='one_answer' if positions < kv_positions(tokens) else 'with_retry')
        stats.update(streamed_layers=len(int8.layer_bytes(shapes)) - keep if keep is not None else 0,
                     streamed_host_bytes=host_bytes)
        if not resident and weight_budget <= 2 * 2**30:
            # Not even the streaming tier fits: the model would run on the CPU at
            # about 0.2 tokens/s and hit the request deadline, so say so at once.
            # The service waits for this much to become free before trying again.
            answer = stats.get('answer_tokens', OUTPUT_TOKENS)
            stats['gpu_free_needed_bytes'] = gpu_needed(weights, shapes, free, tokens, answer, not stats.get('image_count'), *video)
            # The report names the figure for a text-only request and for one with images; this
            # request's own kind may fit at the free memory shown, so these start from zero.
            stats.update(placement_refused='gpu_free_below_floor',
                         gpu_free_needed_text_only_bytes=gpu_needed(weights, shapes, 0, tokens, answer, True),
                         gpu_free_needed_with_images_bytes=gpu_needed(weights, shapes, 0, tokens, answer, False, *video))
            raise ValueError('out_of_memory')
    available = stats['available_memory_at_start_bytes' if resident else 'available_memory_before_load_bytes']
    apple = None if torch.cuda.is_available() else apple_plan(torch, stats, weights, shapes, available)
    stats['ram_required_bytes'] = (RESIDENT_RAM + host_bytes + vision_bytes) if resident else apple['needed'] if apple else MAPPED_RAM
    stats['ram_available_bytes'] = available
    if available < stats['ram_required_bytes'] and not stats.get('try_ram'):
        raise ValueError('ram_space')
    from ..device_index import active_index
    card = active_index(torch)
    checkpoint('load_weights')
    loading = time.monotonic()
    if resident:
        from .load import resident as load_resident
        model = load_resident(folder, torch, 'cuda:%d' % card, resident, keep, vision_on_host=bool(vision_bytes),
                               skip_vision=skip_vision)
        mapping, device = {'': card}, 'cuda:%d' % card
        stats.update(weights=resident, kv_positions=positions)
    elif apple:
        from .load import resident as load_resident
        def room():
            # Another program may have taken memory since the plan. Stop here: going on would swap, for minutes, with everything else.
            now = available_memory()
            if now < apple['floor']:
                stats['ram_available_bytes'] = now
                raise ValueError('ram_space')
        mapping, device = {'': 'mps'}, 'mps'
        stats.update(weights=apple['precision'], execution_device=device, vision_device='unloaded' if apple['skip_vision'] else 'gpu')
        model = load_resident(folder, torch, device, apple['precision'], skip_vision=apple['skip_vision'], before_layer=room)
        # Grouped-query attention with an expanded key/value cache is served by every Metal SDPA kernel.
        core.use_expanded_kv_heads()
        stats['attention_kv_heads'] = 'expanded'
    else:
        import psutil
        from transformers import Qwen3VLForConditionalGeneration
        model = Qwen3VLForConditionalGeneration.from_pretrained(folder, dtype=torch.bfloat16,
            device_map='cpu', local_files_only=True, trust_remote_code=False, attn_implementation='sdpa').eval()
        core.prepare(model)
        mapping, device = {'': 'cpu'}, 'cpu'
        if weight_budget > 2 * 2**30:
            from accelerate import dispatch_model, infer_auto_device_map
            mapping = infer_auto_device_map(model, max_memory={card: weight_budget,
                'cpu': weights if stats.get('try_ram') else
                    min(psutil.virtual_memory().total - 2 * 2**30, weights + available_memory() - 2 * 2**30)},
                no_split_module_classes=['Qwen3VLTextDecoderLayer', 'Qwen3VLVisionBlock'], dtype=torch.bfloat16)
            if 'disk' in mapping.values():
                raise ValueError('ram_space')
            model = dispatch_model(model, mapping)
            device = 'cuda:%d' % card if any(v == card for v in mapping.values()) else 'cpu'
    if torch.cuda.is_available():
        # Windows builds have no flash attention: keep the prefill off the math kernel (see core.expand_kv_heads).
        expanded = core.expand_kv_heads(torch, 'cuda:%d' % card)
        if expanded:
            core.use_expanded_kv_heads()
        stats['attention_kv_heads'] = 'expanded' if expanded else 'grouped'
    stats.update(load_seconds=time.monotonic() - loading, placement_seconds=time.monotonic() - placing,
                 accelerations=['merged_gate_up', 'per_image_sdpa', 'chunked_vision_mlp', 'merged_qkv'],
                 backend='freetoken-portable-ops+transformers',
                 cpu_offload=any(v == 'cpu' for v in mapping.values()) and any(v == card for v in mapping.values()),
                 execution_device=device, device_map=mapping)
    return model, device


# How far a rewrite asked for again may leave the first one: a little cooler than the model's own .7, which once put a
# spoken line on the screen in thirty.
VARIED = dict(do_sample=True, temperature=.5, top_p=.8, top_k=20)


def generate(torch, model, inputs, max_new_tokens, started, on_token, stop=None, variation=None):
    """Greedy decoding, or with `variation` another wording, the same for the same number; on_token(timing) sees first-output and decode speed, and stop(ids) may end it early."""
    from transformers import StoppingCriteria, StoppingCriteriaList
    from .. import room as account
    prompt = inputs.input_ids.shape[-1]
    timing = {}
    class Progress(StoppingCriteria):
        first = None
        def __call__(self, input_ids, scores, **kwargs):
            now = time.monotonic()
            tokens = int(input_ids.shape[-1] - prompt)
            if self.first is None:
                if inputs.input_ids.is_cuda:
                    torch.cuda.synchronize()
                    now = time.monotonic()
                elif inputs.input_ids.device.type == 'mps':
                    torch.mps.synchronize()
                    now = time.monotonic()
                self.first = now
                timing['first_output_seconds'] = now - started
                timing['first_output_epoch'] = time.time()
            timing.update(output_tokens=tokens, decode_seconds=now - self.first,
                          decode_tokens_per_second=(tokens - 1) / (now - self.first) if now > self.first else None)
            on_token(timing)
            try:
                account.beat('prompt', tokens, 'token')
            except account.pace.Stopped as error:       # the service makes it once more, with more left over
                raise torch.cuda.OutOfMemoryError('CUDA out of memory: %s' % error) from error
            return bool(stop is not None and tokens % 16 == 0 and stop(input_ids[0, prompt:]))
    if variation is not None:
        torch.manual_seed(variation)
    with torch.inference_mode(), account.pace.guard() if inputs.input_ids.is_cuda else contextlib.nullcontext():
        output = model.generate(**inputs, max_new_tokens=max_new_tokens, use_cache=True,
                                **(dict(do_sample=False) if variation is None else VARIED),
                                stopping_criteria=StoppingCriteriaList([Progress()]))
    return output[0, prompt:], timing


def run(folder, value, *, stats=None):
    stats = {} if stats is None else stats
    failed = None
    try:
        return run_mode(folder, value, stats)
    except Exception as error:
        # Only a run that was on the Apple GPU is repeated, and only when the cause may be the device:
        # a request that is too large or has no usable input fails the same way on the CPU.
        if stats.get('execution_device') != 'mps' or str(error) in ('ram_space', 'image_size', 'context_length'):
            raise
        failed, first = type(error).__name__, error.with_traceback(None)
        first.__context__ = first.__cause__ = None      # they hold the failed attempt's frames, and those its model
    # Outside the except block, so the failed attempt's model and cache are released before the CPU run.
    import gc
    gc.collect()
    torch = sys.modules.get('torch')
    if torch is not None:
        try:
            torch.mps.empty_cache()
        except (AttributeError, RuntimeError):
            pass
    keep = {name: stats[name] for name in ('available_memory_at_start_bytes', 'prewarm_import_seconds', 'import_seconds',
                                           'extra_vram_reserve_bytes', 'try_ram') if name in stats}
    stats.clear()
    stats.update(keep, cpu_only=True, execution_fallback='apple_gpu', execution_fallback_exception=failed)
    try:
        return run_mode(folder, value, stats)
    except ValueError as error:
        if str(error) != 'ram_space':
            raise
    # The CPU holds the whole model and had no room for it. What went wrong is what the Apple GPU said, not this.
    raise first


def run_mode(folder, value, stats):
    if value.get('mode') == 'ask':
        return ask(folder, value, stats)
    if value.get('mode') == 'split':
        return split(folder, value, stats)
    if value.get('mode') == 'image':
        return image(folder, value, stats)
    if value.get('mode') == 'reverse':
        return reverse(folder, value, stats)
    return rewrite(folder, value, stats)


def image(folder, value, stats):
    """One rewritten picture prompt, with the reference pictures in view; text leaves only via stdout."""
    from .rules import (IMAGE_INPUT_TOKENS, IMAGE_OUTPUT_TOKENS, ContextLength, InvalidOutput, ended_caption, facts_retry, image_caption_added,
                        image_instruction, image_picture_text, image_style, image_tokens, image_user_text, lost_facts, notes_left)
    limit = IMAGE_OUTPUT_TOKENS
    stats.update(stage='imports', pid=os.getpid(), image_count=len(value['media']), mode='image', answer_tokens=limit,
                 image_style=image_style(value), dtype='bfloat16', attention='sdpa', kv_cache='dynamic',
                 backend='transformers', accelerations=[], persistent_model=False)
    torch, checkpoint = begin(stats)
    from transformers import AutoProcessor
    checkpoint('preprocess')
    preparing = time.monotonic()
    processor = AutoProcessor.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
    content = []
    for row in value['media']:
        picture, ratio = open_image(row['path'], ratio=True)
        content.extend([{'type': 'text', 'text': image_picture_text(value, row, ratio)},
                        {'type': 'image', 'image': picture}])
    content.append({'type': 'text', 'text': image_user_text(value)})
    def prepare(value):
        count_skills(processor, value, stats)
        messages = [{'role': 'system', 'content': image_instruction(value)}, {'role': 'user', 'content': content}]
        inputs = tokenize(processor, messages, image_tokens(len(value['media'])) * 32 * 32)
        if inputs.input_ids.shape[-1] > input_limit(stats, IMAGE_INPUT_TOKENS):
            raise ContextLength(inputs.input_ids.shape[-1] - stats.get('skill_tokens', 0), IMAGE_INPUT_TOKENS, len(value['media']))
        stats.update(input_tokens=int(inputs.input_ids.shape[-1]), preprocess_seconds=time.monotonic() - preparing)
        return messages, inputs
    model, device, (messages, inputs) = placed(folder, torch, value, stats, checkpoint, prepare)
    loaded = time.monotonic()
    checkpoint('prefill', 'rewriting')
    shown = [0.]
    def on_token(timing):
        stats.update(output_tokens=timing['output_tokens'], decode_seconds=timing['decode_seconds'],
                     decode_tokens_per_second=timing['decode_tokens_per_second'])
        stats['time_to_first_output_seconds'] = timing['first_output_seconds']
        stats.setdefault('first_output_epoch', timing['first_output_epoch'])
        if time.monotonic() - shown[0] > .5:
            checkpoint('decode', 'rewriting')
            shown[0] = time.monotonic()
    def draft(asked, variation):
        ids, _ = generate(torch, model, asked.to(device), limit, loaded, on_token, **({} if variation is None else dict(variation=variation)))
        stats.update(rewrite_seconds=time.monotonic() - loaded, output_tokens=len(ids))
        checkpoint('validate', 'rewriting')
        text = processor.decode(ids, skip_special_tokens=True)
        cut = ended_caption(text) if len(ids) >= limit else None
        if cut is not None:
            text, stats['caption_cut'] = cut, True
        elif len(ids) >= limit:
            # The reply filled the output allowance: an output check, not a prompt that is too long.
            error = InvalidOutput('output_token_limit', text, value)
            stats.setdefault('output_rejections', []).append(error.details)
            raise error
        try:
            caption, added = image_caption_added(text, value)
            if added:
                stats['references_added'] = added
            else:
                stats.pop('references_added', None)
        except ValueError as error:
            if hasattr(error, 'details'):
                stats.setdefault('output_rejections', []).append(error.details)
            raise
        return caption, text
    def write(variation):
        caption, text = draft(inputs, variation)
        facts = lost_facts(caption, value['text']) if image_style(value) != 'qwen-zh' else []
        if facts:
            again = tokenize(processor, messages + [{'role': 'assistant', 'content': [{'type': 'text', 'text': text}]},
                                                    {'role': 'user', 'content': [{'type': 'text', 'text': facts_retry(facts)}]}],
                             image_tokens(len(value['media'])) * 32 * 32)
            if retry_allowed(again.input_ids.shape[-1], stats):
                stats['facts_retry'] = [row['kind'] for row in facts]
                try:
                    second, _ = draft(again, None)
                    if len(lost_facts(second, value['text'])) < len(facts) and not notes_left(caption, second):
                        caption = second
                except InvalidOutput:
                    pass        # the first one stands
        return caption if image_style(value) == 'qwen-zh' else own_words(caption, value, stats)
    def again(value):
        nonlocal messages, inputs
        messages, inputs = prepare(value)
    caption = styled(write, again, value, stats, device)
    stats['stage'] = 'complete'
    emit(phase='complete', text=caption, diagnostics=dict(stats))


# Peak graphics memory grew by about 0.04 GiB per 640 px frame (Qwen3-VL-4B, measured with 8 to 32 frames).
VIDEO_FRAME_VRAM = 48 * 2**20
VIDEO_SIDES = (640, 480, 384)


def video_inputs(processor, frames, side, question):
    """Frames shown with their times: Qwen3-VL turns each pair of frames into one group and prefixes its time."""
    import numpy as np
    from transformers.video_utils import VideoMetadata
    pictures = []
    for row in frames:
        with open_picture(row['path']) as source:
            picture = source.convert('RGB')
        picture = picture_size.shrink(picture, side)
        pictures.append(np.asarray(picture))
    clip = np.stack(pictures)
    times = [row['seconds'] for row in frames]
    scale = 100  # indices at 100 per second reproduce the sampled times
    metadata = VideoMetadata(total_num_frames=int(times[-1] * scale) + 1, fps=float(scale), duration=float(times[-1]),
                             frames_indices=[round(t * scale) for t in times], width=clip.shape[2], height=clip.shape[1])
    messages = [{'role': 'user', 'content': [{'type': 'video'}, {'type': 'text', 'text': question}]}]
    text = processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
    return processor(text=[text], videos=[clip], video_metadata=[metadata], do_sample_frames=False, return_tensors='pt')


def pick_frames(frames, build, budget):
    """(frames, side, inputs) for the largest request that fits the token budget: fewer frames first (down to 8, always
    spread over the whole clip), then smaller ones. None when even the smallest does not fit."""
    for side in VIDEO_SIDES:
        count = len(frames)
        while True:
            picked = [frames[round(i * (len(frames) - 1) / max(1, count - 1))] for i in range(count)]
            inputs = build(picked, side)
            if inputs.input_ids.shape[-1] <= budget:
                return picked, side, inputs
            if count <= 8:
                break
            count = max(8, count - 4)
    return None


def reverse(folder, value, stats):
    """Describe a video from its frames, ask where the camera moves, and give both back with the caller's spoken lines."""
    from .rules import (REVERSE_CAMERA_TOKENS, REVERSE_INPUT_TOKENS, REVERSE_OUTPUT_TOKENS, reverse_camera,
                        reverse_describe, reverse_text)
    stats.update(stage='imports', pid=os.getpid(), mode='reverse', frame_files=len(value['frame_files']),
                 answer_tokens=REVERSE_OUTPUT_TOKENS, dtype='bfloat16', attention='sdpa', kv_cache='dynamic',
                 backend='transformers', accelerations=[], persistent_model=False)
    torch, checkpoint = begin(stats)
    from transformers import AutoProcessor
    checkpoint('preprocess')
    preparing = time.monotonic()
    processor = AutoProcessor.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
    # Frames and size are chosen before the model is placed, from the request's token budget: first fewer frames
    # (down to 8), then smaller ones. The tower stays on the GPU for a video.
    chosen = pick_frames(value['frame_files'], lambda rows, side: video_inputs(processor, rows, side, reverse_describe(value)),
                         REVERSE_INPUT_TOKENS)
    if chosen is None:
        raise ValueError('context_length')
    picked, side, inputs = chosen
    stats.update(input_tokens=int(inputs.input_ids.shape[-1]), video_frames=len(picked), video_side=side,
                 video_vram_bytes=len(picked) * VIDEO_FRAME_VRAM, image_count=len(picked),
                 preprocess_seconds=time.monotonic() - preparing)
    model, device = load_model(folder, torch, stats, checkpoint)
    loaded = time.monotonic()
    checkpoint('prefill', 'describing')
    shown = [0.]
    def on_token(timing):
        stats.update(output_tokens=timing['output_tokens'], decode_seconds=timing['decode_seconds'],
                     decode_tokens_per_second=timing['decode_tokens_per_second'])
        stats['time_to_first_output_seconds'] = timing['first_output_seconds']
        stats.setdefault('first_output_epoch', timing['first_output_epoch'])
        if time.monotonic() - shown[0] > .5:
            checkpoint('decode', 'describing')
            shown[0] = time.monotonic()
    ids, _ = generate(torch, model, inputs.to(device), REVERSE_OUTPUT_TOKENS, loaded, on_token)
    description = processor.decode(ids, skip_special_tokens=True).strip()
    stats.update(describe_seconds=time.monotonic() - loaded, output_tokens=len(ids))
    checkpoint('decode', 'camera')
    started = time.monotonic()
    camera_inputs = video_inputs(processor, picked, side, reverse_camera(value))
    ids, _ = generate(torch, model, camera_inputs.to(device), REVERSE_CAMERA_TOKENS, started, lambda timing: None)
    camera = processor.decode(ids, skip_special_tokens=True).strip()
    stats.update(camera_seconds=time.monotonic() - started, stage='complete')
    emit(phase='complete', text=reverse_text(description, camera, value['lines']), diagnostics=dict(stats))


def validate_rewrite(text, value, stats, retried=False):
    from .rules import InvalidOutput, validate_output
    try:
        return validate_output(text, value)
    except InvalidOutput as error:
        error.details['retried'] = retried
        stats.setdefault('output_rejections', []).append(error.details)
        raise


def own_words(text, value, stats):
    """The rewrite, or the user's own text when even the corrected one names something else than they did. What only a card's
    definition names (the lemon printed on a can) is in its picture: a rewrite without it is kept."""
    from .names import one_longmao, simple
    from .rules import InvalidOutput, described, lost_facts, story
    text = one_longmao(described(value['text']), text)
    asked = simple(story(value['text']))
    if not any(row['kind'] == 'subject' and row['word'] in asked for row in lost_facts(text, value['text'])):
        return text
    stats.setdefault('output_rejections', []).append(dict(InvalidOutput('subject_lost', text, value).details, retried=bool(stats.get('facts_retry'))))
    stats['subject_kept_original'] = True
    return value['text']


def varied(write, value, stats):
    """write(value's variation); one that came out unusable is written as the first time, so asking again never ends in a
    failure that the first time had not."""
    from .rules import InvalidOutput
    if value.get('variation') is not None:
        try:
            return write(value['variation'])
        except InvalidOutput:
            forget_retries(stats)
    return write(None)


def slow(stats, device):
    """Whether every word written takes long: with layers in the computer's memory, or on the processor."""
    return bool(stats.get('streamed_layers')) or str(device) == 'cpu'


OWN_WORDS = ('timing_kept_original', 'subject_kept_original')      # the user's own text stands for the rewrite
STYLE_FAULTS = ('lines_moved', 'words_lost', 'words_added')        # what a writing style did to the user's words


def styled(write, again, value, stats, device):
    """What `write` makes of a request, the styles' own part in it kept apart: where nothing usable comes of them, or only the user's
    own words, or where what the user wrote was lost, moved or added to, `again(request)` prepares the same request without them and
    it is written once more. A slow computer has no time for a correction with them as well: `write` gives up on them instead."""
    from .rules import InvalidOutput
    if 'skill_tokens' not in stats:
        return varied(write, value, stats)
    kept = None
    try:
        text = write(value.get('variation')) if slow(stats, device) else varied(write, value, stats)
    except InvalidOutput:
        pass
    else:
        kept = [name for name in (*OWN_WORDS, *STYLE_FAULTS) if stats.get(name)]
        if not kept:
            return text
    forget_retries(stats)
    again(without_skills(value, stats, 'output'))
    try:
        return write(None)
    except InvalidOutput:
        if kept is None or 'words_added' in kept:
            raise       # nothing usable, or words that are not the user's
        forget_retries(stats)
        stats.pop('skills_unused')      # what was made with them is used after all
        stats.update(dict.fromkeys(kept, True))
        return text


def forget_retries(stats):
    """What was noted of a rewrite that is not used."""
    for name in ('dialogue_retry', 'media_retry', 'picture_retry', 'timestamp_retry', 'left_words_retry', 'facts_retry', 'subject_kept_original',
                 'timing_kept_original', *STYLE_FAULTS, 'timestamp_rescaled', 'references_added', 'caption_cut'):
        stats.pop(name, None)


def fitted(processor, messages, value, stats):
    """(inputs, tokenize options) of a rewrite's messages within the input limit."""
    from .rules import ContextLength
    inputs = tokenize(processor, messages)
    # Each picture takes up to 512 tokens; a request past the limit gives each fewer before it is refused.
    shrunk = {}
    for per_image in (256, 128, 64):
        if inputs.input_ids.shape[-1] <= input_limit(stats) or not value['media']:
            break
        shrunk = dict(max_pixels=per_image * 32 * 32)
        inputs = tokenize(processor, messages, **shrunk)
    if value['media']:
        stats['image_tokens_per_image'] = shrunk.get('max_pixels', 512 * 32 * 32) // (32 * 32)
    if inputs.input_ids.shape[-1] > input_limit(stats):
        raise ContextLength(inputs.input_ids.shape[-1] - stats.get('skill_tokens', 0), 6500, len(value['media']))
    return inputs, shrunk


MAGI2_TOKENS = 3000


def rewrite_magi2(folder, value, stats):
    """The rewrite for the MAGI-2 video model: one JSON answer (magi2.py), asked for once more when it is unusable."""
    from . import magi2
    from .rules import InvalidOutput, label
    value = {name: item for name, item in value.items() if name != 'skills'}      # the writing styles are H3's
    stats.update(stage='imports', pid=os.getpid(), image_count=len(value['media']),
                 mode=value['mode'], answer_tokens=MAGI2_TOKENS, dtype='bfloat16', attention='sdpa', kv_cache='dynamic',
                 backend='transformers', accelerations=[],
                 persistent_model=False)
    torch, checkpoint = begin(stats)
    from transformers import AutoProcessor
    checkpoint('preprocess')
    preparing = time.monotonic()
    processor = AutoProcessor.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
    pictures = []
    for row in magi2.seen(value['media']):
        pictures.extend([{'type': 'text', 'text': f'{label(row)} ({row["role"]})'},
                         {'type': 'image', 'image': open_image(row['path'])}])
    def prepare(value):
        messages = [{'role': 'system', 'content': magi2.instruction(value)},
                    {'role': 'user', 'content': pictures + [{'type': 'text', 'text': value['text']}]}]
        inputs, shrunk = fitted(processor, messages, value, stats)
        stats.update(input_tokens=int(inputs.input_ids.shape[-1]), preprocess_seconds=time.monotonic() - preparing)
        return messages, inputs, shrunk
    model, device, (messages, inputs, shrunk) = placed(folder, torch, value, stats, checkpoint, prepare)
    loaded = time.monotonic()
    checkpoint('prefill', 'rewriting')
    shown = [0.]
    def on_token(timing):
        stats.update(output_tokens=timing['output_tokens'], decode_seconds=timing['decode_seconds'],
                     decode_tokens_per_second=timing['decode_tokens_per_second'])
        stats['time_to_first_output_seconds'] = timing['first_output_seconds']
        stats.setdefault('first_output_epoch', timing['first_output_epoch'])
        if time.monotonic() - shown[0] > .5:
            checkpoint('decode', 'rewriting')
            shown[0] = time.monotonic()
    def write(inputs, limit=MAGI2_TOKENS, **options):
        ids, _ = generate(torch, model, inputs.to(device), limit, loaded, on_token, **options)
        stats.update(rewrite_seconds=time.monotonic() - loaded, output_tokens=len(ids))
        checkpoint('validate', 'rewriting')
        return processor.decode(ids, skip_special_tokens=True)
    def refused(error, retried):
        error.details['retried'] = retried
        stats.setdefault('output_rejections', []).append(error.details)
    variation = value.get('variation')
    answer = write(inputs, **({} if variation is None else dict(variation=variation)))
    try:
        data = magi2.parse(answer, value, full=True)
    except InvalidOutput as error:
        refused(error, False)
        correction = (f'Your answer could not be used: {error.details["condition"]}. '
                      'Return the whole JSON object again, corrected.')
        retry = messages + [{'role': 'assistant', 'content': answer}, {'role': 'user', 'content': correction}]
        retry_inputs = tokenize(processor, retry, **shrunk)
        tokens = retry_inputs.input_ids.shape[-1]
        # A shorter answer limit may still hold the whole object; under 1500 tokens it would not.
        limit = max(1500, min(MAGI2_TOKENS, stats.get('kv_positions', 10 ** 9) - tokens))
        if not retry_allowed(tokens, stats, limit):
            raise
        stats['format_retry'] = True
        try:
            data = magi2.parse(write(retry_inputs, limit), value)       # a scene may have no subject: a sunrise
        except InvalidOutput as again:
            refused(again, True)
            raise
    stats['stage'] = 'complete'
    emit(phase='complete', text=magi2.render(data), shown=magi2.display(data), diagnostics=dict(stats))


def rewrite(folder, value, stats):
    if value.get('words') == 'magi2':
        return rewrite_magi2(folder, value, stats)
    stats.update(stage='imports', pid=os.getpid(), image_count=len(value['media']),
                 mode=value['mode'], dtype='bfloat16', attention='sdpa', kv_cache='dynamic',
                 backend='transformers', accelerations=[],
                 persistent_model=False)
    torch, checkpoint = begin(stats)
    from transformers import AutoProcessor
    from .rules import DIALOGUE_RETRY, TIMESTAMP_RETRY, TIMING_RETRY, ContextLength, InvalidOutput, LEFT_WORDS_RETRY, add_references, added_words, facts_retry, fit_time_points, instruction, label, language, left_words, lost_facts, lost_marks, lost_words, lost_writing, missing_lines, moved_lines, notes_left, user_text, without_backdrop, words_corrected
    checkpoint('preprocess')
    preparing = time.monotonic()
    processor = AutoProcessor.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
    pictures = []
    for row in value['media']:
        pictures.extend([{'type': 'text', 'text': f'{label(row)} ({row["role"]})'},
                         {'type': 'image', 'image': open_image(row['path'])}])
    def prepare(value):
        count_skills(processor, value, stats)
        messages = [{'role': 'system', 'content': instruction(value)},
                    {'role': 'user', 'content': pictures + [{'type': 'text', 'text': user_text(value)}]}]
        inputs, shrunk = fitted(processor, messages, value, stats)
        stats.update(input_tokens=int(inputs.input_ids.shape[-1]), preprocess_seconds=time.monotonic() - preparing)
        return messages, inputs, shrunk
    model, device, (messages, inputs, shrunk) = placed(folder, torch, value, stats, checkpoint, prepare)
    inputs = inputs.to(device)
    loaded = time.monotonic()
    checkpoint('prefill', 'rewriting')
    shown = [0.]
    def on_token(timing):
        stats.update(output_tokens=timing['output_tokens'], decode_seconds=timing['decode_seconds'],
                     decode_tokens_per_second=timing['decode_tokens_per_second'])
        stats['time_to_first_output_seconds'] = timing['first_output_seconds']
        stats.setdefault('first_output_epoch', timing['first_output_epoch'])
        if time.monotonic() - shown[0] > .5:
            checkpoint('decode', 'rewriting')
            shown[0] = time.monotonic()
    def write(variation):
        ids, _ = generate(torch, model, inputs, 1800, loaded, on_token, **({} if variation is None else dict(variation=variation)))
        stats.update(rewrite_seconds=time.monotonic() - loaded, output_tokens=len(ids))
        checkpoint('validate', 'rewriting')
        text = processor.decode(ids, skip_special_tokens=True)
        if len(ids) >= 1800:
            # The draft filled the output allowance: an output check, not a prompt that is too long.
            error = InvalidOutput('output_token_limit', text, value)
            stats.setdefault('output_rejections', []).append(error.details)
            raise error
        def mended(second):
            now = len(lost_facts(second, value['text']))
            if facts and notes_left(text, second):
                return False
            return (words_corrected(text, second, value['text']) and now <= len(facts)
                    or now < len(facts) and len(left_words(second, value['text'])) <= len(left) and not lost_writing(text, second, value['text']))
        missing, marks = missing_lines(text, value['text']), lost_marks(text, value['text'])
        rewritten, rejected, chosen = None, None, text
        references, late, last = [], False, text
        try:
            rewritten = validate_rewrite(text, value, stats)
        except InvalidOutput as error:
            rejected = error
            if error.details['condition'] == 'missing_picture_reference':
                references = error.details['missing_references']
            late = error.details['condition'] == 'timestamp_not_before_duration'
            if late:
                # Time points are checked first; ask for any media reference the draft also left out.
                references = error.details['missing_references']
        left, facts = left_words(text, value['text']), lost_facts(text, value['text'])
        if 'skill_tokens' in stats and slow(stats, device) and (rejected or marks or lost_words(text, value['text']) or added_words(text, value['text'])):
            # Without the styles this is mended more surely than by asking once more with them, and there is no time for both (styled).
            raise rejected or InvalidOutput('style_words', text, value)
        if missing or marks or references or late or left or facts:
            # Every correction shares one turn and the existing context/cache allowance.
            correction = ''
            if references:
                labels = ', '.join(references)
                correction = (f'Your rewrite omitted these required media references: {labels}. '
                              'Preserve all existing content and add each missing reference where it belongs. '
                              'Return the complete prompt in the same required section format.\n')
            if late:
                correction += TIMESTAMP_RETRY % ((value['seconds'],) * 3)
            if missing:
                correction += DIALOGUE_RETRY + '\n'.join('- [%s] %s' % (language(line, value['text']), line)
                                                        for line in missing) + '\n'
            if marks:
                correction += TIMING_RETRY + ', '.join(marks) + '\n'
            if left:
                correction += LEFT_WORDS_RETRY % ', '.join(left) + '\n'
            if facts:
                correction += facts_retry(facts) + '\n'
            retry = messages + [{'role': 'assistant', 'content': text}, {'role': 'user', 'content': correction}]
            retry_inputs = tokenize(processor, retry, **shrunk)
            if retry_allowed(retry_inputs.input_ids.shape[-1], stats):
                again, _ = generate(torch, model, retry_inputs.to(device), 1800, time.monotonic(), lambda timing: None)
                second = processor.decode(again, skip_special_tokens=True)
                # A cut-off correction is never used, not even to scale: fall back to the first draft.
                last = second if len(again) < 1800 else text
                stats.update(retry_output_tokens=len(again), rewrite_seconds=time.monotonic() - loaded)
                if missing or marks:
                    stats['dialogue_retry'] = True
                if late:
                    stats['timestamp_retry'] = True
                if left:
                    stats['left_words_retry'] = True
                if facts:
                    stats['facts_retry'] = [row['kind'] for row in facts]
                if references:
                    stats['media_retry'] = True
                    if any(each.startswith('<Picture ') for each in references):
                        stats['picture_retry'] = True  # Retain the existing image diagnostic.
                try:
                    candidate = validate_rewrite(second, value, stats, retried=True)
                    if (references or late) and len(again) >= 1800:
                        error = InvalidOutput('output_token_limit', second, value)
                        error.details['retried'] = True
                        stats['output_rejections'].append(error.details)
                        raise error
                    lost = len(missing_lines(second, value['text'])) + len(lost_marks(second, value['text']))
                    before = len(missing) + len(marks)
                    if len(again) < 1800 and (references or late or lost < before or lost == before and mended(second)):
                        rewritten, chosen = candidate, second
                except InvalidOutput as error:
                    if references and not late:
                        rejected = error  # Reported if the labels cannot be added below either.
            elif late or references:
                skipped = stats.get('dialogue_retry_skipped', 'context_length')
                if late:
                    stats['timestamp_retry_skipped'] = skipped
                if references:
                    stats['media_retry_skipped'] = skipped
                    if any(each.startswith('<Picture ') for each in references):
                        stats['picture_retry_skipped'] = skipped
        if rewritten is None and late:
            # Still late after the correction (or no room for one): scale the time points, change nothing else.
            for each in dict.fromkeys((last, text)):
                try:
                    rewritten = validate_rewrite(fit_time_points(each, value['seconds']), value, stats,
                                                 retried=bool(stats.get('timestamp_retry')))
                except InvalidOutput:
                    continue
                stats['timestamp_rescaled'], chosen = True, each
                break
        if rewritten is None and references and not late:
            # Still without a media label after the correction (or no room for one, or a correction that came back broken
            # or cut off): the label goes into a short sentence at the end of the scene instead of failing the rewrite.
            for each in dict.fromkeys((last, text)):
                added, labels = add_references(each, value)
                if not labels:
                    continue
                try:
                    rewritten = validate_rewrite(added, value, stats, retried=bool(stats.get('media_retry')))
                except InvalidOutput:
                    continue
                stats['references_added'], chosen = labels, each
                break
        if rewritten is None:
            rejected.details = dict(rejected.details, retried=bool(stats.get('media_retry') or stats.get('dialogue_retry') or stats.get('timestamp_retry')))
            raise rejected
        if lost_marks(rewritten, value['text']):
            # Fixed times that survive neither pass (#1530): the person's own text, already in timed notation, is kept as the
            # result rather than failing, and the page says why (diagnostics timing_kept_original).
            stats.setdefault('output_rejections', []).append(dict(InvalidOutput('timing_lost', rewritten, value).details, retried=True))
            stats['timing_kept_original'] = True
            rewritten = value['text']
        else:
            rewritten = without_backdrop(rewritten, value)
            if 'skill_tokens' in stats:
                # Said to nobody: a writing style that brings one of these is left out (styled). What the model itself wrote is looked
                # at: a line it left out has been put at the end by now.
                stats.update({name: True for name, wrong in (('lines_moved', moved_lines), ('words_lost', lost_words), ('words_added', added_words))
                              if wrong(chosen, value['text'])})
        return own_words(rewritten, value, stats)
    def again(value):
        nonlocal messages, inputs, shrunk
        messages, inputs, shrunk = prepare(value)
        inputs = inputs.to(device)
    rewritten = styled(write, again, value, stats, device)
    stats['stage'] = 'complete'
    emit(phase='complete', text=rewritten, diagnostics=dict(stats))


def split(folder, value, stats):
    """One description per part of a long video; text leaves only via stdout."""
    from .rules import split_instruction, split_retry, split_user_text, validate_split
    count = len(value['seconds'])
    limit = min(2 * OUTPUT_TOKENS - 200, 600 + 300 * count)  # Within the cache reserved for a rewrite and its retry.
    stats.update(stage='imports', pid=os.getpid(), mode='split', part_count=count, answer_tokens=limit, dtype='bfloat16',
                 attention='sdpa', kv_cache='dynamic', backend='transformers', accelerations=[],
                 persistent_model=False)
    torch, checkpoint = begin(stats)
    from transformers import AutoProcessor
    checkpoint('preprocess')
    preparing = time.monotonic()
    processor = AutoProcessor.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
    messages = [{'role': 'system', 'content': split_instruction(value)},
                {'role': 'user', 'content': [{'type': 'text', 'text': split_user_text(value)}]}]
    inputs = tokenize(processor, messages)
    if inputs.input_ids.shape[-1] > 6500:
        raise ValueError('context_length')
    stats.update(input_tokens=int(inputs.input_ids.shape[-1]), preprocess_seconds=time.monotonic() - preparing)
    model, device = load_model(folder, torch, stats, checkpoint)
    loaded = time.monotonic()
    checkpoint('prefill', 'splitting')
    shown = [0.]
    def on_token(timing):
        stats.update(output_tokens=timing['output_tokens'], decode_seconds=timing['decode_seconds'])
        if time.monotonic() - shown[0] > .5:
            checkpoint('decode', 'splitting')
            shown[0] = time.monotonic()
    def ended(ids):
        # A model that starts the answer over after the last part would repeat it until the limit.
        text = processor.decode(ids, skip_special_tokens=True)
        last = re.search(r'(?m)^Part %d:' % count, text)
        again = last and re.search(r'(?m)^(?:Part \d+:|Shared:)', text[last.end():])
        return text[:last.end() + again.start()].rstrip() if again else None
    def answer(ids):
        text = ended(ids)
        return [text] if text is not None else [processor.decode(ids, skip_special_tokens=True)] if len(ids) < limit else []
    ids, _ = generate(torch, model, inputs.to(device), limit, loaded, on_token, ended)
    answers = answer(ids)
    stats.update(split_seconds=time.monotonic() - loaded, output_tokens=len(ids))
    parts, notes = None, {}
    try:
        parts = validate_split(answers[0], value, strict=True, notes=notes)
    except (ValueError, IndexError) as error:
        # One more try with the rules restated after what was wrong (the same request gives the same answer under
        # greedy decoding); resending the wrong answer would not fit the cache.
        reason = (getattr(error, 'details', None) or {}).get('condition')
        refused = [reason or 'no_answer']       # by name only, never the words
        retry = [messages[0], {'role': 'user', 'content': [{'type': 'text', 'text': (
            split_user_text(value) + '\n\n' + split_retry(value, reason, notes.pop('dropped', None)))}]}]
        retry_inputs = tokenize(processor, retry)
        if retry_inputs.input_ids.shape[-1] + limit <= stats.get('kv_positions', 10 ** 9):
            ids, _ = generate(torch, model, retry_inputs.to(device), limit, time.monotonic(), lambda timing: None, ended)
            stats.update(split_retry=True, split_retry_reason=reason, retry_output_tokens=len(ids),
                         split_seconds=time.monotonic() - loaded)
            answers[:0] = answer(ids)
        for strict in (True, False):
            for answer in answers:
                try:
                    parts = parts or validate_split(answer, value, strict=strict, notes=notes)
                except ValueError as again:
                    refused.append((getattr(again, 'details', None) or {}).get('condition') or type(again).__name__)
        stats['split_refused'] = refused[:6]
        if parts is None:
            raise ValueError('split_failed')
    stats['stage'] = 'complete'
    # spread: the story was told in fewer parts than the video has and spread over them (the page says so).
    emit(phase='complete', parts=parts, spread=bool(notes.get('spread')), diagnostics=dict(stats))


def ask(folder, value, stats):
    """Answer each question with one loaded model; answers leave only via stdout."""
    from .rules import ask_instruction, image_tokens, parse_json, ASK_JSON_RETRY
    questions = value['questions']
    stats.update(stage='imports', pid=os.getpid(), mode='ask', question_count=len(questions),
                 image_count=sum(len(q['images']) for q in questions), format=value['format'],
                 max_tokens=value['max_tokens'], answer_tokens=value['max_tokens'], custom_system=bool(value.get('system')),
                 dtype='bfloat16', attention='sdpa', kv_cache='dynamic', backend='transformers',
                 accelerations=[], persistent_model=False)
    torch, checkpoint = begin(stats)
    from transformers import AutoProcessor
    checkpoint('preprocess')
    preparing = time.monotonic()
    processor = AutoProcessor.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
    system = ask_instruction(value)
    images = {}
    prepared = []
    for question in questions:
        content = []
        for index, row in enumerate(question['images'], 1):
            if row['path'] not in images:
                images[row['path']] = open_image(row['path'])
            label = f' ({row["label"]})' if row.get('label') else ''
            content.extend([{'type': 'text', 'text': f'<Image {index}>{label}'},
                            {'type': 'image', 'image': images[row['path']]}])
        content.append({'type': 'text', 'text': question['text']})
        messages = [{'role': 'system', 'content': system}, {'role': 'user', 'content': content}]
        pixels = image_tokens(len(question['images'])) * 32 * 32
        inputs = tokenize(processor, messages, pixels)
        prepared.append((messages, pixels, inputs if inputs.input_ids.shape[-1] <= 6500 else None,
                         int(inputs.input_ids.shape[-1])))
    stats.update(input_tokens=[row[3] for row in prepared], preprocess_seconds=time.monotonic() - preparing)
    answers = [None] * len(questions)
    timings = [dict(input_tokens=row[3]) for row in prepared]
    for index, row in enumerate(prepared):
        if row[2] is None:
            answers[index] = dict(error='context_length', text='', tokens=0, seconds=0.)
            timings[index].update(error='context_length')
    if all(answer is not None for answer in answers):
        raise ValueError('context_length')
    model, device = load_model(folder, torch, stats, checkpoint)
    loaded = time.monotonic()
    stats['answer_timings'] = timings
    checkpoint('prefill', 'answering', answered=0, questions=len(questions))
    for index, (messages, pixels, inputs, _) in enumerate(prepared):
        if inputs is None:
            continue
        started = time.monotonic()
        shown = [0.]
        def on_token(timing):
            timings[index].update(timing)
            if time.monotonic() - shown[0] > .5:
                checkpoint('decode', 'answering', answered=index, questions=len(questions))
                shown[0] = time.monotonic()
        ids, _ = generate(torch, model, inputs.to(device), value['max_tokens'], started, on_token)
        text = processor.decode(ids, skip_special_tokens=True).strip()
        answer = dict(text=text, tokens=len(ids))
        if len(ids) >= value['max_tokens']:
            answer['truncated'] = True
        if value['format'] == 'json':
            try:
                answer['text'], answer['json'] = parse_json(text)
            except ValueError:
                # One correction turn with the same images; the model sees its reply.
                retry = messages + [{'role': 'assistant', 'content': text},
                                    {'role': 'user', 'content': ASK_JSON_RETRY}]
                answer['retried'] = True
                retry_inputs = tokenize(processor, retry, pixels)
                if retry_inputs.input_ids.shape[-1] > 6500 or (stats.get('kv_reserve') == 'one_answer' and
                        retry_inputs.input_ids.shape[-1] + value['max_tokens'] > stats['kv_positions']):
                    answer['error'] = 'invalid_json'
                else:
                    ids, _ = generate(torch, model, retry_inputs.to(device), value['max_tokens'],
                                      time.monotonic(), lambda timing: None)
                    text = processor.decode(ids, skip_special_tokens=True).strip()
                    answer.update(text=text, tokens=answer['tokens'] + len(ids))
                    if len(ids) >= value['max_tokens']:
                        answer['truncated'] = True
                    try:
                        answer['text'], answer['json'] = parse_json(text)
                    except ValueError:
                        answer['error'] = 'invalid_json'
        answer['seconds'] = time.monotonic() - started
        answers[index] = answer
        timings[index].update(seconds=answer['seconds'], output_tokens=answer['tokens'],
                              truncated=bool(answer.get('truncated')), retried=bool(answer.get('retried')),
                              **({'error': answer['error']} if 'error' in answer else {}))
        checkpoint('decode', 'answering', answered=index + 1, questions=len(questions))
    stats.update(answer_seconds=time.monotonic() - loaded, stage='complete')
    emit(phase='complete', answers=answers, diagnostics=dict(stats))


def main():
    stats = {}
    value = {}
    prestarting = os.environ.get(PRESTART_ENV) == '1'
    requested = False
    stop_on_signal()
    try:
        if prestarting:
            started = time.monotonic()
            torch, _ = import_dependencies()
            # This is the only CUDA query allowed before a request; it neither
            # opens the driver nor initializes a context.
            if torch.cuda.is_initialized():
                raise RuntimeError('Prestart imports initialized CUDA')
            imported = time.monotonic() - started
            ready_epoch = time.time()
            emit(phase='ready', import_seconds=imported, pid=os.getpid(), cuda_initialized=False)
            data = wait_request(max(0., float(os.environ.get(PRESTART_TIMEOUT_ENV, '300'))))
            if data is None:
                return 0
            value = json.loads(data)
            requested = True
            metadata = value.pop('_prewarm', {})
            waited = max(0., ready_epoch - metadata.get('sent_epoch', ready_epoch))
            stats.update(prewarm_import_seconds=imported, import_seconds=waited)
            stats['available_memory_at_start_bytes'] = request_memory(stats)
        else:
            value = json.loads(sys.stdin.buffer.read(1024 * 1024))
        if isinstance(value, dict):
            # Set by the service for the run that follows one that ran out of graphics memory.
            extra = value.pop('_extra_vram_reserve_bytes', 0)
            if type(extra) is int and extra > 0:
                stats['extra_vram_reserve_bytes'] = extra
            # Set by the service for a run the figures refused, once everything of ours was let go: it is tried.
            for name in ('try_card', 'try_ram'):
                if value.pop('_' + name, False) is True:
                    stats[name] = True
            # Set by the service once a run on the Apple GPU had to be repeated on the CPU.
            if value.pop('_cpu_only', False) is True:
                stats['cpu_only'] = True
        run(Path(sys.argv[1]), value, stats=stats)
    except Cancelled:
        settle()
        emit(phase='cancelled')
        return 0
    except Exception as error:
        if not prestarting or requested:
            gpu_snapshot(stats)
        mode = value.get('mode') if isinstance(value, dict) else None
        tried = tried_bytes(error)
        if tried is not None:
            stats['oom_tried_bytes'] = tried
        emit(phase='failed', diagnostics=stats, **failure(error, mode))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

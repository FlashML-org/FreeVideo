"""Request-aware model residency inside the isolated interactive GPU worker."""
import gc
import hashlib
import json
from pathlib import Path
import sys
import time
from .checkpoint_files import checkpoint_files

import torch
from . import usage_habit
from .torch_compat import empty_host_cache, host_cache_release_supported
from .device_index import device_properties
from .room import free as free_now

GiB = 1 << 30
# Allocator overhead beside a measured decode peak: 5% reserved but unallocated at the limit
# plus a split block of one clip tile, on a 960x544 decode that failed with 4% room left.
DECODE_SLACK_BYTES = 256 << 20
DECODE_SLACK_FRACTION = 0.1
# Card memory of the FP16 decoder at 1344x768 beside its resident blocks: 4.94 GB at the most with 27 of them.
STREAMED_DECODE_BYTES = 1_320_000_000
# Where a preview's sampling peak is kept, apart from its complete request's.
PREVIEW_STAGE = 'engine_preview'
HABIT_WINDOW = 4
PSS_REUSE_SECONDS = 5.      # see ModelBank.ram_fits
# Options of one pass's tiling and pipelining. A kept engine is reused across their values and
# every request applies its own (pass_configuration.COMPUTE_KEYS holds the same names and more:
# the host-memory ones stay in the reuse key).
ENGINE_PASS_OPTIONS = ('head_chunk', 'window_batch', 'ff_chunk', 'projection_chunk', 'prefetch')
# Chunks whose wrappers exist only when they were on at load.
ENGINE_CHUNK_SWITCHES = ('head_chunk', 'ff_chunk', 'projection_chunk')
# Pass options that also change the arithmetic of the refined text a kept engine remembers.
ENGINE_ARITHMETIC_OPTIONS = ('head_chunk', 'projection_chunk', 'attention')
# Set anew on a kept engine for each request (Engine.set_sampling).
ENGINE_SAMPLING_OPTIONS = ('steps', 'step_cache', 'shifts', 'task', 'adaln_task', 'renoise', 'step_points', 'step_rule')
# What a video's size, length and references say about it (geometry.geometry, and the rows its references take).
CANVAS_NAMES = ('width', 'height', 'requested_frames', 'requested_seconds', 'frames', 'seconds', 'latent_frames',
                'video_tokens', 'reference_video_tokens', 'reference_audio_tokens', 'reference_text_tokens')
# The one of them that only the prompt decides.
PROMPT_LENGTH = 'reference_text_tokens'
# Resident blocks that a kept engine may lack against the plan and still be reused.
RESIDENT_BLOCK_SHORTFALL = 2
# Models given back by the bank itself, kept for the worker's status (decisions are cleared with each request).
EVICTIONS_KEPT = 20
# Host memory of a prompt's encoding: a cold load through mapped pages (measured 7.7 GiB), and the least that is left for one
# whose weights are read around the file cache (measured about 1 GiB).
ENCODER_HOST_BYTES, ENCODER_HOST_LEAST = 8*GiB, 3*GiB
# Card memory that stays free beside an encoder that streams next to the video model.
ENCODER_BESIDE_SPARE = GiB


def retention_order(history):
    """Cache roles to evict first; two thirds of recent transitions wins.

    History contains at most four successful requests' digests, never inputs.
    Image changes win ties with prompt changes, then same-prompt reruns. With
    fewer than two successes (or no dominant habit), use the old engine-first
    order. Active stages still use make_room's existing admission rules.
    """
    return eviction_order(usage_habit.dominant(usage_habit.transitions(history)))


def eviction_order(habit):
    """Eviction order for a habit kind from usage_habit.dominant (None: default). The fastest mode's pixel head
    weights (dwd_head.ROLE) go first: they are host memory only and the quickest to read again."""
    return ('pixel_head', *_eviction_order(habit))


def _eviction_order(habit):
    if habit == 'images':
        keep = ('input_video_vae', 'encoder', 'conditioning', 'engine',
                'input_audio_vae', 'video_vae', 'audio_vae')
    elif habit == 'prompt':
        keep = ('encoder', 'conditioning', 'engine', 'input_video_vae',
                'input_audio_vae', 'video_vae', 'audio_vae')
    elif habit == 'rerun':
        keep = ('conditioning', 'engine', 'video_vae', 'audio_vae',
                'input_video_vae', 'input_audio_vae', 'encoder')
    else:
        return ('engine', 'encoder', 'audio_vae', 'video_vae',
                'input_audio_vae', 'input_video_vae', 'conditioning')
    return tuple(reversed(keep))


def _input_digest(value):
    """Hash CPU conditioning without retaining inputs or copying mapped payloads."""
    digest = hashlib.sha256()
    def visit(item):
        if isinstance(item, torch.Tensor):
            tensor = item.detach().cpu().contiguous()
            digest.update(str((str(tensor.dtype), list(tensor.shape))).encode())
            digest.update(memoryview(tensor.reshape(-1).view(torch.uint8).numpy()))
        elif isinstance(item, dict):
            for name in sorted(item):
                visit(name)
                visit(item[name])
        elif isinstance(item, (tuple, list)):
            for child in item:
                visit(child)
        else:
            digest.update(json.dumps(item, sort_keys=True).encode())
        digest.update(b'\0')
    visit(value)
    return digest.hexdigest()


class ConditioningMemo(torch.nn.Module):
    """The engine's bounded CPU refined-text results, independently evictable."""
    def __init__(self, memo):
        super().__init__()
        self.memo = memo

    def to(self, device):
        if device != 'meta':
            raise ValueError('Conditioning memo stays on the CPU')
        self.memo.clear()
        return self


def key(value):
    from .adaln_assets import digest
    return digest(value)


def file_identity(path):
    from .storage import fingerprint
    path = Path(path).resolve()
    return dict(path=str(path), stamp=fingerprint(path))


def manifest_identity(path):
    """A prepared model folder by its manifest's path and contents, not its times.

    Every use of an online LoRA folder (the fastest mode, LoRAs placed online) stamps the time of its manifest to
    record the use (online_lora_folders.touch). A key with that time changed before each such video, so the kept
    video model was dropped and loaded again every time. A manifest rewritten with other contents still changes the
    key."""
    from .long_paths import io_path
    path = Path(path).resolve()
    return dict(path=str(path), sha256=hashlib.sha256(io_path(path).read_bytes()).hexdigest())


def model_identity(path):
    """manifest_identity of the model itself: LoRAs placed online are not part of it, a kept model takes others
    (Engine.rebind)."""
    from .long_paths import io_path
    path = Path(path).resolve()
    held = manifest_identity(path)
    manifest = json.loads(io_path(path).read_text(encoding='utf-8'))
    if isinstance(manifest, dict) and manifest.get('online_lora'):
        source = manifest['lora_identity'].get('source_manifest_sha256') if isinstance(manifest.get('lora_identity'), dict) else None
        return dict(folder=str(path.parent.parent), sha256=source) if source else held
    return dict(folder=str(path.parent.parent), sha256=held['sha256'])


def gpu_bytes(model):
    if hasattr(model, 'transformer'):
        model = model.transformer
    elif hasattr(model, 'module') and hasattr(model, 'place'):
        model = model.module  # text_encoder.Encoder
    if model is None:
        return 0
    storages = {}
    for tensor in list(model.parameters()) + list(model.buffers()):
        if tensor.device.type == 'cuda':
            try:
                storage = tensor.untyped_storage()
                storages[storage.data_ptr()] = storage.nbytes()
            except (NotImplementedError, RuntimeError):
                # Native quantized tensor wrappers expose their packed tensors.
                for value in vars(tensor).values():
                    if isinstance(value, torch.Tensor) and value.device.type == 'cuda':
                        storage = value.untyped_storage()
                        storages[storage.data_ptr()] = storage.nbytes()
    return sum(storages.values())


def pinned_cpu_storages(model, *, committed=False):
    """Owned, physically backed weights which eviction can actually release.

    Mapped/pageable weights are excluded: Linux already credits clean file
    cache, and Windows commit is not resident RAM. Count storage once even
    when several tensor views (or model entries) share a pinned plane.
    ``committed`` also leaves out registered read-only checkpoint maps: they
    are resident while pinned, but file-backed, so releasing them returns no
    commit.
    """
    if hasattr(model, 'transformer'):
        model = model.transformer
    elif hasattr(model, 'module') and hasattr(model, 'place'):
        model = model.module  # text_encoder.Encoder
    if model is None:
        return {}
    from .encoder_checkpoint import owns_readonly_tensor
    storages = {}
    for tensor in list(model.parameters()) + list(model.buffers()):
        if tensor.device.type != 'cpu':
            continue
        try:
            if tensor.is_pinned() and not (committed and owns_readonly_tensor(tensor)):
                storage = tensor.untyped_storage()
                storages[storage.data_ptr()] = storage.nbytes()
        except (NotImplementedError, RuntimeError):
            # Unknown wrapper ownership earns no speculative RAM allowance.
            continue
    return storages


def host_bytes(model):
    """Host bytes releasing ``model`` would give back: its CPU-side tensors, counted once per storage, plus a
    parked engine's copy. None when they cannot be read (an object without parameters), so the caller treats the
    model as one that may hold host memory."""
    total = parked_bytes(model)
    if hasattr(model, 'transformer'):
        model = model.transformer
    elif hasattr(model, 'module') and hasattr(model, 'place'):
        model = model.module  # text_encoder.Encoder
    if model is None:
        return total
    if not callable(getattr(model, 'parameters', None)) or not callable(getattr(model, 'buffers', None)):
        return None
    storages = {}
    for tensor in list(model.parameters()) + list(model.buffers()):
        if tensor.device.type != 'cpu':
            continue
        try:
            storage = tensor.untyped_storage()
            storages[storage.data_ptr()] = storage.nbytes()
        except (NotImplementedError, RuntimeError):
            return None
    return total + sum(storages.values())


def gpu_only(model):
    """Whether ``model`` sits wholly on the card: releasing it frees card memory and no host memory."""
    try:
        return gpu_bytes(model) > 0 and host_bytes(model) == 0
    except (AttributeError, RuntimeError, TypeError):
        return False


def is_parked(model):
    """Whether an engine handed its GPU weights to host memory with park()."""
    return type(getattr(model, 'parked', None)) is list


def parked_bytes(model):
    """Host bytes of weights an engine moved off the GPU with park()."""
    if not is_parked(model):
        return 0
    records = model.parked
    total = 0
    for module, kind, name in records:
        tensor = getattr(module, kind).get(name)
        if tensor is not None:
            total += tensor.numel() * tensor.element_size()
    return total


def release_encoder(encoder, manager=None):
    """Discard the encoder without a device-to-host copy.

    ``place('cpu')`` re-points every parameter at its read-only source tensor and frees the device copies;
    once the bank drops its references the mapped pages die with them. Returns True when it did so."""
    place = getattr(encoder, 'place', None)
    if not callable(place):
        return False
    place('cpu')
    encoder.trim()
    return True


def reads_around_cache():
    """Whether the text encoder's weights can come from the drive without the file cache (encoder_upload). Not on Windows:
    not measured there."""
    from .encoder_upload import wanted
    from .system import windows
    return not windows() and wanted()


def sampling_workspace(options, canvas):
    """(bytes, source, rows): what sampling this size takes on the card beside the video model's weights, before a measurement."""
    from .policy import activation_bytes, windows_gpu_output_workspace
    from .system import windows
    rows = canvas.get('video_tokens', 72576) + canvas.get('reference_video_tokens', 0) + canvas.get('reference_audio_tokens', 0)
    if canvas.get('early_reference') is not None:
        from .two_pass import placement_tokens
        rows = placement_tokens(canvas)
    head = max(4, options.get('head_chunk', 8) or 16)
    workspace = max(5*GiB, 10*GiB*rows/107856, activation_bytes(head, rows))
    source = 'policy_token_head_workspace'
    if windows() and not options.get('attention_cpu_outputs', False):
        # The Windows envelope includes allocator slack and the FF stash.
        # Smaller compatibility chunks do not remove that stash; wider
        # groups still pay their measured incremental activation cost.
        workspace = max(workspace, windows_gpu_output_workspace(rows,
            prefetch=options.get('prefetch', False)) +
            max(0, activation_bytes(head, rows) - activation_bytes(8, rows)))
        source = 'windows_gpu_output_workspace'
    return workspace, source, rows


ASIDE = 10000           # more objects than Python itself puts aside: then the loaded ones are (tidy)


class ModelBank:
    process_memory = None       # the ram.ProcessMemory ram_fits asks
    room_asked = None           # what its last answer was made of

    def __init__(self):
        self.entries = {}
        self.peaks = {}
        self.gpu_budget = None
        self.gpu_reserve = 0
        self.ram_budget = None
        # An automatic plan's RAM budget is an estimate (see system.ram_budget_is_estimate).
        self.ram_budget_is_estimate = False
        self.decisions = []
        self.evictions = []
        self.eviction_count = 0
        # The video model a warm-up loaded with the last video's settings (engine_preload), until a video takes it
        # or it goes; and what each preload became (hit or miss), as the evictions.
        self.preloaded = None
        self.preloads = []
        self.engine_card_bytes = None
        self.preload_count = 0
        from .streamed_weights import ConvertedStore
        # Converted decoder layers streamed from the checkpoint; rebuilt on demand.
        self.converted_store = ConvertedStore()
        self.history = []
        # Transition kinds kept across restarts (see usage_habit); history
        # holds only this process's digests.
        stored = usage_habit.load()
        self.recent = stored['recent'] if stored else []
        # Set by a request that can read the whole device: bytes no process
        # holds, and the growth reserve that request keeps out of them. The
        # planning budget already excludes that reserve; the device reading
        # does not.
        self.device_free = None
        self.device_reserve = 0
        # While the text encoder is placed on Windows: a callable giving the GPU bytes the commit headroom backs
        # (what this process holds included), or None. Other stages plan with their own budgets.
        self.commit_cap = None
        # The text encoder's weights read around the file cache while it computes: whether that works here (None: not tried
        # yet), and the host memory the last encoding added (encoder_encoded).
        self.encoder_reads_beside = None
        self.encoder_grew = None

    def configure(self, gpu_budget, ram_budget=None, *, gpu_reserve=0, ram_budget_is_estimate=None):
        self.gpu_budget = int(gpu_budget)
        self.gpu_reserve = int(gpu_reserve)
        self.ram_budget = ram_budget
        if ram_budget_is_estimate is not None:
            self.ram_budget_is_estimate = bool(ram_budget_is_estimate)
        self.decisions = []
        self.engine_card_bytes = None

    def take(self, role, identity):
        entry = self.entries.get(role)
        if entry and entry['identity'] != identity:
            self.drop(role, 'Model, LoRA, geometry or execution settings changed')
            entry = None
        if entry and callable(back := getattr(type(entry['model']), 'as_planned', None)) and not back(entry['model']):
            self.drop(role, 'Blocks left the card for other programs, and there is no room for them yet')
            entry = None
        if entry:
            entry['used'] = time.monotonic()
            self.decisions.append(dict(action='reuse', role=role, gpu_bytes=gpu_bytes(entry['model'])))
            return entry['model']

    def put(self, role, identity, model):
        self.entries[role] = dict(identity=identity, model=model, used=time.monotonic())

    def observe_peak(self, role, identity, peak):
        item = (role, identity)
        self.peaks.pop(item, None)
        self.peaks[item] = max(0, int(peak))
        while len(self.peaks) > 128:
            del self.peaks[next(iter(self.peaks))]

    def drop(self, role, reason):
        entry = self.entries.pop(role, None)
        if entry is None:
            return
        gc.unfreeze()   # what tidy() set aside: this model is among it
        model = entry['model']
        before = torch.cuda.memory_allocated()
        encoder_discarded = False
        if role == 'encoder':
            encoder_discarded = release_encoder(model)
        elif role == 'engine':
            cached = self.entries.get('conditioning')
            if cached and getattr(model, 'refined_text_memo', None) is cached['model'].memo:
                # Engine.close clears its dictionary; detach the independently
                # owned results so an engine miss need only reload weights.
                model.refined_text_memo = {}
            model.close()
        else:
            model.to('meta')
        del model, entry
        gc.collect()
        torch.cuda.empty_cache()
        host_cache_released = empty_host_cache(torch)
        self.decisions.append(dict(action='evict', role=role, reason=reason,
                                   encoder_discarded_without_cpu_copy=encoder_discarded,
                                   host_cache_released=host_cache_released,
                                   released_gpu_bytes=max(0, before - torch.cuda.memory_allocated())))
        self.eviction_count += 1
        self.evictions = (self.evictions + [dict(seq=self.eviction_count, role=role, reason=reason, at=time.time(),
                                                 released_gpu_bytes=self.decisions[-1]['released_gpu_bytes'])]
                          )[-EVICTIONS_KEPT:]
        if role == 'engine' and self.preloaded is not None:
            self.preload_outcome('dropped', reason=reason)

    def preload_outcome(self, outcome, **detail):
        """What the preloaded video model became: 'hit', 'miss' (with what differed) or 'dropped' before any video."""
        row = dict(seq=self.preload_count + 1, outcome=outcome, at=time.time(),
                   waited_seconds=round(time.time() - self.preloaded['at'], 1), **detail)
        self.preload_count += 1
        self.preloaded = None
        self.preloads = (self.preloads + [row])[-EVICTIONS_KEPT:]
        self.decisions.append(dict(action='preload_' + outcome, role='engine', **detail))
        print(json.dumps(dict(event='video_model_preload', **row)), flush=True)

    def park(self, role, reason, ram_need=2*GiB):
        """Release only an idle engine's GPU weights and keep its host side.

        Only when live RAM also covers the parked copy beside the next stage's
        own need; otherwise the caller releases the whole model as before.
        """
        entry = self.entries.get(role)
        model = entry['model'] if entry else None
        if role != 'engine' or not callable(getattr(model, 'park', None)) or is_parked(model):
            return False
        held = gpu_bytes(model)
        def declined(why):
            self.decisions.append(dict(action='keep_declined', role=role, reason=why, gpu_bytes=held))
            return False
        if not self.ram_fits(ram_need + held):
            return declined('Host memory does not cover the parked weights beside the next stage')
        started = time.perf_counter()
        before = torch.cuda.memory_allocated()
        gc.unfreeze()
        moved = model.park()
        if moved is None:
            return declined('Weights share storage; a per-tensor copy would duplicate it')
        torch.cuda.empty_cache()
        released = max(0, before - torch.cuda.memory_allocated())
        if released < .9 * moved:
            # Something outside the registered tensors still holds these
            # weights, so parking would keep two copies. The caller releases
            # the model as before; copying back first could itself not fit.
            return declined('GPU weights are still referenced elsewhere')
        self.decisions.append(dict(action='park', role=role, reason=reason, parked_bytes=moved,
                                   released_gpu_bytes=released, seconds=time.perf_counter() - started))
        return True

    def keep_on_card(self, role, stage):
        self.decisions.append(dict(action='keep', role=role, gpu_bytes=gpu_bytes(self.entries[role]['model']),
                                   reason='Host memory is short for the %s, but this model holds only card memory'
                                   % stage))

    def clear(self, reason='Request failed or session configuration changed'):
        self.converted_store.clear()
        for role in list(self.entries):
            self.drop(role, reason)
        gc.unfreeze()
        gc.collect()
        if torch.cuda.is_initialized():
            torch.cuda.empty_cache()

    def available(self):
        free = free_now()
        allocated = torch.cuda.memory_allocated()
        room = min(free + torch.cuda.memory_reserved() - allocated - self.gpu_reserve, self.gpu_budget - allocated)
        cap = self.commit_cap() if self.commit_cap is not None else None
        if cap is not None:
            room = min(room, cap - allocated)
        return max(0, room)

    def ram_fits(self, need=2*GiB, *, bounded=False):
        """Whether live RAM takes `need` more bytes beside what this process holds.

        `bounded` marks a stage that stages at most `need` in flight and
        releases it at once. Against an automatic plan's estimated budget it
        is judged by the live headroom alone: a plan that pinned its weights up
        to that estimate leaves no room under it for any stage, and releasing
        the whole pinned engine to make that room costs a full reload. An
        explicit budget (a capacity test) stays strict. It gives its bytes back
        before the next step pins or reads anything, so half a GiB beside them
        is enough: a plan that reads blocks from the drive leaves about one.
        """
        from .ram import ProcessMemory
        from .system import inference_memory_sample, inference_headroom
        import os
        beside = GiB // 2 if bounded and self.ram_budget_is_estimate else 2*GiB
        # A dozen of these are asked in one video, and with the models mapped each walk over the mappings takes a tenth of
        # a second. What is available is always read now; what this process holds may be the last walk plus its growth,
        # which is no less than the truth: enough for a yes. A no is only said after a walk of its own.
        if type(self.process_memory) is not ProcessMemory:
            self.process_memory = ProcessMemory(pss_reuse_seconds=PSS_REUSE_SECONDS)
        for memory in (self.process_memory, None):
            sample = (memory or ProcessMemory()).sample(os.getpid())
            used = inference_memory_sample(sample)
            self.host_headroom = inference_headroom(sample)
            self.room_asked = dict(needed_bytes=need, beside_bytes=beside, available_bytes=self.host_headroom,
                                   used_bytes=used, budget_bytes=self.ram_budget)
            fits = (used is not None and self.host_headroom >= need + beside and
                    (self.ram_budget is None or (bounded and self.ram_budget_is_estimate) or
                     used + need <= self.ram_budget))
            if fits or not sample.get('pss_estimated') or self.host_headroom < need + beside:
                break
        return fits

    def encoder_host_bytes(self):
        """Host memory the next prompt's encoding takes beside what this process holds.

        ENCODER_HOST_BYTES where its weights come through mapped pages. Read around the file cache they pass through three
        locked buffers: a GiB more than the last encoding added in this process, and never less than ENCODER_HOST_LEAST.
        """
        if self.encoder_reads_beside is False or not reads_around_cache():
            return ENCODER_HOST_BYTES
        return min(ENCODER_HOST_BYTES, max(ENCODER_HOST_LEAST, int(self.encoder_grew or 0) + GiB))

    def encoder_encoded(self, grew, streamed, kept_in_memory=False):
        """What an encoding showed: the host bytes it added, and what it read beside its work (Encoder.streamed, or None).
        `kept_in_memory`: the system can hold the whole file, so nothing had to be read so."""
        if type(grew) is int and grew >= 0:
            self.encoder_grew = grew
        if streamed is not None:
            self.encoder_reads_beside = streamed.get('failed') is None
        elif not kept_in_memory:
            self.encoder_reads_beside = False

    def encoder_may_stream(self):
        """Whether encoder_beside_engine() is a question here at all: before the prompt's length is known."""
        return self.engine_on_gpu() and self.encoder_reads_beside is not False and reads_around_cache()

    def encoder_beside_engine(self, need, full, held=0, *, again=False):
        """Whether the encoder leaves the card to the video model and streams its weights through the pass.

        `need`: what the pass takes on the card then; `full`: the encoder whole on the card with its work; `held`: its weights
        there now. Only where another model would have to go for the whole encoder: loading that again is more than the pass
        loses, for the encoder's file is read for this prompt either way, and sampling takes the encoder's place on the card
        after it. An encoder that is there whole reads nothing: then the others go for its pass where that is enough, the video
        model never. Where the pass has no room beside the others, they go for it here, the one used last longest.
        `again`: this request encodes more than once and memory does not keep the file, so that each pass would read all of it
        from the drive: then the encoder goes to the card whole, read once.
        """
        if not self.encoder_may_stream():
            return False
        room = self.available() + held
        others = sum(gpu_bytes(entry['model']) for role, entry in self.entries.items() if role not in ('engine', 'encoder'))
        whole = held >= full - need > 0         # its weights are on the card, all of them
        if room + (others if whole or again else 0) >= full and self.ram_fits(ENCODER_HOST_BYTES):
            self._others_go(full - held, 'The text encoder is on the card whole; the video model stays beside it')
            return False
        if again:
            return False
        wanted = need + ENCODER_BESIDE_SPARE
        if room + others < wanted or not self.ram_fits(self.encoder_host_bytes()):
            return False
        self._others_go(wanted - held, 'The text encoder works beside the video model; cached weights are reclaimable')
        return self.available() + held >= wanted

    def _others_go(self, room, reason):
        """Drop what is neither the video model nor the encoder until `room` is free, the one used last longest."""
        for role in sorted(self.entries, key=lambda item: self.entries[item]['used']):
            if self.available() >= room:
                break
            if role not in ('engine', 'encoder') and gpu_bytes(self.entries[role]['model']):
                self.drop(role, reason)

    def next_request_host_bytes(self):
        """The host memory settle() leaves for the next request beside the models it keeps. Where encoding needs little, at
        least what the idle worker must leave free, or it would give everything back seconds later (resident_process)."""
        need = self.encoder_host_bytes()
        if need >= ENCODER_HOST_BYTES:
            return need
        from .resident_process import host_margin
        return min(ENCODER_HOST_BYTES, max(need, host_margin()))

    def settle(self, pinned=0):
        """Keep as many independent components as the next cold start permits.

        The RAM guard counts the whole session, so retained engine weights
        plus the next encoder's start (next_request_host_bytes) must stay inside the
        budget, and so must the host weights a fresh plan would pin beyond those
        the engine already holds: measured, a retained copy left no room to
        pin and sampling took 95 s instead of 38 s. Evict lower-priority
        components first, checking live RAM again after each release. This does
        not change an engine's layer layout.
        """
        # A retained engine's pinned weights are reused by the next request
        # rather than pinned again, so they count once, in the session's use.
        held = sum(pinned_cpu_storages(self.entries['engine']['model']).values()) if 'engine' in self.entries else 0
        start = self.next_request_host_bytes()
        need = start + max(0, int(pinned) - held)
        if not self.ram_fits(need):
            self.converted_store.clear()
        order = eviction_order(self.habit())
        for role in (*order, *(role for role in self.entries if role not in order)):
            if self.ram_fits(need):
                break
            if role in self.entries:
                if gpu_only(self.entries[role]['model']):
                    # On the card only: releasing it gives the host nothing back.
                    self.keep_on_card(role, 'next request')
                    continue
                asked = self.room_asked     # read with the model still here: what is available after it left says nothing
                self.drop(role, 'Retained weights leave no host room for the next request')
                if asked is not None:
                    self.decisions[-1]['evidence'] = dict(asked, source='next_request_start')
                if role == 'engine':
                    need = start + int(pinned)

    def set_aside(self):
        """The same for a video whose models were loaded just now, before its first step: about fifteen collections are still to come, of its
        first step and between its stages. What loading left behind goes first, so that nothing of it is kept until the video is done."""
        if gc.get_freeze_count() < ASIDE:
            gc.collect()
            gc.freeze()

    def tidy(self):
        """Give the system back what settling and the finished video no longer use. It decides nothing and nothing of the
        video waits for it, so the worker does it after its answer (resident_process.serve).

        What is alive now, half a million objects of the loaded models and programs, stays alive until a model goes. A video
        collects several times to give card memory back between its stages, and each pass over all of them took a tenth of a
        second and more: they are set aside here and looked through again at the next call, or when a model goes."""
        gc.unfreeze()
        gc.collect()
        try:
            import ctypes
            ctypes.CDLL('libc.so.6').malloc_trim(0)
        except (OSError, AttributeError):
            pass
        gc.freeze()

    def succeeded(self, request):
        """Observe video successes only, locally; encoding/preloads are not jobs.

        Read the existing conditioning with mmap after generation has returned,
        so failures and cancellations do not train the policy. An unreadable
        or legacy external input leaves the previous habit unchanged.
        """
        path = Path(request['conditioning'])
        value = torch.load(path, map_location='cpu', weights_only=True, mmap=True)
        prompt = value.get('prompt')
        if prompt is None:
            prompt = value['prompt_embeds'][value['text_token_tags'] == 1]
        images = dict(anchors=value.get('keyframe_anchors'), latents=value.get('condition_latents'),
                      references=[{k: row[k] for k in ('kind', 'latent') if k in row}
                                  for row in value.get('references', []) if row['kind'] != 'audio'])
        row = dict(prompt=_input_digest(prompt), images=_input_digest(images),
                   run=key(dict(seed=request.get('seed'), options=request.get('engine_options'),
                                geometry=request.get('geometry'), sampling=request.get('sampling_plan'))))
        kinds = usage_habit.transition(self.history[-1], row) if self.history else None
        self.history = (self.history + [row])[-HABIT_WINDOW:]
        if kinds is not None:
            self.recent = (self.recent + [kinds])[-(HABIT_WINDOW - 1):]
        try:
            usage_habit.record(kinds)
        except OSError:
            pass  # A habit that cannot be saved is only forgotten at restart.

    def habit(self):
        """The dominant kind of change, from stored transitions or this process's digests."""
        return usage_habit.dominant(self.recent or usage_habit.transitions(self.history))

    def input_vae_room(self, model, canvas, *, audio=False, tail=False):
        # Input encoding has its own live workspace; it cannot assume an output
        # decoder's memory footprint. Charge actual retained CPU model tensors
        # before upload plus a canvas-scaled starting workspace estimate.
        weights = sum(t.numel()*t.element_size() for t in list(model.parameters()) + list(model.buffers()))
        area = canvas.get('width', 1344)*canvas.get('height', 768)/(1344*768)
        workspace = 2*GiB if audio else max(2*GiB, 6*GiB*area)
        # The same stage also grows this whole process's host memory: the
        # video encoder's checkpoint pages and the decoded reference frames
        # rose by more than 13 GiB at 960x544 (about 26 GiB per full 1344x768
        # canvas) beside an idle engine's pinned weights. That pushed a
        # 25.6 GiB budget through its RAM guard and failed the continued
        # segment. The GPU estimate says nothing about host memory, so an idle
        # model's host copy is released unless the live budget covers the
        # stage as well. Plentiful hosts keep it for reuse.
        # A continuation's ending is 22 frames and about 15 s of sound whatever the canvas: measured at
        # 1344x768 the stage grew this process by 0.74 GiB of private memory and 0.76 GiB of mapped
        # checkpoint pages, nowhere near a reference clip's 26 GiB. Charging the clip figure released the
        # idle engine's pinned weights on 64 GB hosts and made the next load read and pin them again.
        host = weights + (2*GiB if audio else 3*GiB if tail else max(8*GiB, 26*GiB*area))
        role = 'input_audio_vae' if audio else 'input_video_vae'
        retained = model if self.entries.get(role, {}).get('model') is model else None
        self.make_room(role, weights + workspace, model=retained, ram_need=host)

    def input_video_encoder(self, base, canvas, *, device='cuda'):
        """Reuse just the image/video encoder; never load the output decoder."""
        from .vae_weights import load_video_encoder
        directory = Path(base) / 'vae'
        identity = key(dict(files=[file_identity(path) for path in
                           sorted([directory/'config.json', *checkpoint_files(directory)])],
                           device=str(device)))
        found = self.take('input_video_vae', identity)
        if found is not None:
            self.input_vae_room(found, canvas)
            return found
        found, _ = load_video_encoder(base, before_upload=lambda model: self.input_vae_room(model, canvas),
                                     device=device)
        self.put('input_video_vae', identity, found)
        return found

    def input_audio_encoder(self, base, canvas, *, device='cuda'):
        """Reuse the reference-audio VAE the way the image/video encoder is reused."""
        from .vae_weights import load_audio_vae
        directory = Path(base) / 'audio_vae'
        identity = key(dict(files=[file_identity(path) for path in
                           sorted([directory/'config.json', *checkpoint_files(directory)])],
                           device=str(device)))
        found = self.take('input_audio_vae', identity)
        if found is not None:
            self.input_vae_room(found, canvas, audio=True)
            return found
        found, _ = load_audio_vae(base, before_upload=lambda model: self.input_vae_room(model, canvas, audio=True),
                                  device=device)
        self.put('input_audio_vae', identity, found)
        return found

    def device_ceiling(self):
        """What this process's allocator can hold before the device itself is full.

        Its own pool plus what no process holds. Under Windows neither CUDA's
        free memory nor the allocator budget counts other applications until
        the device is already full. None when the device cannot be read.
        """
        read = self.device_free
        if not callable(read):
            return None
        try:
            free = read()
        except (OSError, RuntimeError, AttributeError, ValueError):
            return None
        if type(free) is not int or free < 0:
            return None
        return free + torch.cuda.memory_reserved()

    def make_room(self, role, peak, *, model=None, ram_need=2*GiB, device=False, bounded_ram=False):
        retained = gpu_bytes(model) if model is not None else 0
        extra = max(0, int(peak) - retained)
        # Read once: releasing a model moves its bytes from this pool to the
        # device's free memory and leaves their sum where it was.
        ceiling = self.device_ceiling() if device else None
        reserve = max(self.gpu_reserve, self.device_reserve)
        budgeted = self.available
        def available():
            room = budgeted()
            if ceiling is not None:
                room = min(room, max(0, ceiling - torch.cuda.memory_allocated() - reserve))
            return room
        # Only a bounded stage passes the keyword, so other callers' own ram_fits keep their signature.
        fits = (lambda: self.ram_fits(ram_need, bounded=True)) if bounded_ram else (lambda: self.ram_fits(ram_need))
        before = available()
        if not fits():
            self.converted_store.clear()
        # Once conditioning is ready the current video cannot use the encoder
        # again. Reclaim its speculative weights before a VAE needed later in
        # this very request, regardless of how recently preloading touched it.
        def eviction_order(item):
            return (0 if item == 'encoder' and role != 'encoder' else 1, self.entries[item]['used'])
        for other in sorted(self.entries, key=eviction_order):
            if available() >= extra and fits():
                break
            if other == role:
                continue
            if available() >= extra and gpu_only(self.entries[other]['model']):
                # Only host memory is short, and this model holds none: releasing it would empty the card and
                # give the host nothing back.
                self.keep_on_card(other, role)
                continue
            if is_parked(self.entries[other]['model']):
                # A parked engine holds no GPU memory; only RAM releases it.
                if fits():
                    continue
            elif self.available() < extra and self.park(
                    other, 'Next %s stage needs GPU memory; host copy kept for the next request' % role, ram_need):
                continue
            self.drop(other, 'Next %s stage needs memory; cached weights are reclaimable' % role)
        self.decisions.append(dict(action='admit', role=role, estimated_peak_bytes=int(peak),
            reused_model_bytes=retained, additional_bytes=extra, available_before_bytes=before,
            available_after_bytes=available(), budget_bytes=self.gpu_budget,
            reason='Keep idle models when live resources cover the next stage; estimates do not certify capacity'))
        if ceiling is not None:
            self.decisions[-1]['device_ceiling_bytes'] = ceiling

    def nonlocal_reserve(self):
        """Windows non-local budget the encoder leaves free for the next stage.

        A retained engine already planned the locked buffers sampling
        allocates after its weights (attention readouts, the residual staging
        buffer); weights the encoder pins must not take that room.
        """
        from .windows_gpu_memory import NONLOCAL_PIN_RESERVE
        entry = self.entries.get('engine')
        planned = getattr(entry['model'], 'nonlocal_reserve_bytes', None) if entry else None
        return max(NONLOCAL_PIN_RESERVE, planned) if type(planned) is int else NONLOCAL_PIN_RESERVE

    def engine_on_gpu(self):
        entry = self.entries.get('engine')
        return entry is not None and not is_parked(entry['model'])

    def engine_peak_key(self, request):
        """The request's complete options: what its measured sampling peak belongs to."""
        options = request['engine_options']
        return key(dict(engine=self.refined_text_key(request), plan=(request.get('geometry') or {}).get('sampling_plan'),
                        sampling={name: options.get(name) for name in ENGINE_SAMPLING_OPTIONS if name != 'task'}))

    def refined_text_key(self, request):
        """What refined text belongs to: everything but the steps, which the text refiner never sees. LoRAs do reach
        it, so their strengths count here, and a peak measured with it (engine_peak_key) is that of one size."""
        options = request['engine_options']
        canvas = request.get('geometry') or {}
        return key(dict(engine=self.engine_key(request), canvas={name: canvas.get(name) for name in CANVAS_NAMES},
                        task=options.get('task') or 't2va', cache=manifest_identity(Path(request['cache'])/'manifest.json'),
                        plan={name: options.get(name) for name in (*ENGINE_PASS_OPTIONS, 'attention', 'resident_blocks')},
                        **({'sparse': options['sparse_attention']} if options.get('sparse_attention') else {}),
                        **({'weights': options['weight_delta']['sha256']} if options.get('weight_delta') else {})))

    def engine_key(self, request):
        """What a kept engine must share with a request to serve it (engine_parts), as opposed to engine_peak_key()."""
        return key(ModelBank.engine_parts(request))

    @staticmethod
    def engine_parts(request):
        """The parts of engine_key, by name.

        The tiling and pipelining of a pass (head, window, feed-forward and projection chunks,
        prefetch) change neither the weights nor where they live, and every request re-applies
        its own values to a reused engine (pass_configuration). Planning picks them from the
        free memory of the moment, so a plan that drifted by a few hundred MiB must not discard
        a loaded engine. Whether a chunk exists at all stays in the key: the wrappers that a
        later change replaces are installed only for chunks that were on at load.

        The step count and the step cache are set on a reused engine too (Engine.set_sampling); the
        fastest mode is built for its own steps and keeps them in the key, with its size, length and references.
        """
        options = {k: v for k, v in request['engine_options'].items() if k != 'pin_host_gb'}
        for name in ENGINE_PASS_OPTIONS:
            options.pop(name, None)
        for name in ENGINE_CHUNK_SWITCHES:
            if request['engine_options'].get(name):
                options[name + '_on'] = True
        if options.get('head_chunk_on') and options.get('inference_kernels'):
            # The attention operators hold no weights: a kept engine takes the request's own (pass_configuration),
            # which it can do only on the bounded path.
            options.pop('attention', None)
            options.pop('sparse_attention', None)
        if not options.get('sparse_attention'):
            options.pop('sparse_attention', None)
        # What an acceleration LoRA adds to the weights is taken off and put on (Engine.set_weight_delta).
        options.pop('weight_delta', None)
        options.pop('resident_blocks', None)
        geometry = request.get('geometry')
        if options.get('fast_tier') is None:
            for name in ENGINE_SAMPLING_OPTIONS:
                options.pop(name, None)
            if isinstance(geometry, dict):
                # One pass or two is decided for each video. Only the room for early references, made at load,
                # follows the plan (two_pass.stage_tokens).
                left = ('steps',) if geometry.get('early_reference') is not None else ('steps', 'sampling_plan')
                geometry = {k: v for k, v in geometry.items() if k not in left}
                if geometry.get('early_reference') is None and {'width', 'height', 'frames'} <= set(geometry):
                    # Size, length and references are given to a kept engine too (Engine.set_canvas).
                    geometry = {k: v for k, v in geometry.items() if k not in CANVAS_NAMES}
        elif isinstance(geometry, dict) and geometry.get('early_reference') is None:
            # The fastest mode is loaded for its size, length and references, but reads nothing of the prompt's length:
            # two prompts for the same pictures seldom have the same one (Engine.set_canvas gives it the new one).
            geometry = {k: v for k, v in geometry.items() if k != PROMPT_LENGTH}
        parts = dict(cache=model_identity(Path(request['cache'])/'manifest.json'),
                     options=options, geometry=geometry,
                     inputs=request.get('input_cache_dir'))
        from .local_build import refused
        if refused():
            # Built without modules made on this computer (local_build): an engine kept from before the refusal,
            # with its compiled kernels, does not serve it.
            parts['portable'] = True
        return parts

    @staticmethod
    def resident_blocks_serve(retained, wanted):
        """A kept engine with a few blocks fewer on the card than planned still serves the request.

        The missing blocks stream like every other offloaded one. With more on the card than planned, or
        far fewer, the engine first moves the difference (Engine.rebind)."""
        if type(retained) is not int or type(wanted) is not int:
            return True  # Nothing to compare: the rest of the key decided.
        return wanted - RESIDENT_BLOCK_SHORTFALL <= retained <= wanted

    @staticmethod
    def locked_gb(config, given_back=0):
        """What a kept engine holds in locked host memory, at most its allowance, once `given_back` bytes of it are gone."""
        allowed = config.get('pin_host_gb', 0.)
        pinned = config.get('pinned_host_allocated_bytes') or config.get('pinned_model_bytes')
        return min(allowed, (pinned - given_back) / 1e9) if type(pinned) is int and pinned > 0 else allowed

    @staticmethod
    def given_back(engine, wanted):
        """The locked bytes of the blocks that this request wants on the card and that are not there yet."""
        held = getattr(engine, 'config', {}).get('resident_blocks')
        if type(held) is not int or type(wanted) is not int or wanted <= held or getattr(engine, 'transformer', None) is None:
            return 0
        from .engine_rebind import given_back
        return given_back(engine, wanted)

    def rebind(self, engine, cache, options):
        """Give a kept engine this request's LoRAs and blocks on the card. False: it could not take them and is gone."""
        held, wanted = getattr(engine, 'cache', None), options.get('resident_blocks', 0)
        config = getattr(engine, 'config', {})
        serves = self.resident_blocks_serve(config.get('resident_blocks'), wanted)
        # Kept with more locked than this request may: the blocks that go onto the card give it back (engine()).
        blocks = None if serves and self.locked_gb(config) <= options.get('pin_host_gb', 0.) else wanted
        other = held is not None and Path(held).resolve() != Path(cache).resolve()
        if not other and blocks is None and not getattr(engine, 'rebinding', False):
            return True
        started = time.perf_counter()
        try:
            if other and bool(options.get('ff_chunk', True)) != bool(config.get('ff_chunk', True)):
                raise ValueError('Feed-forward tiling is chosen when the model is loaded')
            gc.unfreeze()   # what the engine lets go of was there when tidy() ran
            done = engine.rebind(cache, blocks, options.get('pin_host_gb'))
        except Exception as error:
            self.decisions.append(dict(action='rebind', role='engine', error=type(error).__name__))
            self.drop('engine', 'The kept video model could not take the new LoRAs or placement')
            return False
        self.decisions.append(dict(action='rebind', role='engine', seconds=time.perf_counter() - started, **done))
        return True

    def set_weight_delta(self, engine, options):
        """Give a kept engine this request's acceleration LoRA. False: it could not take it and is gone."""
        held, wanted = getattr(engine, 'config', {}).get('weight_delta'), options.get('weight_delta')
        from .weight_delta import same
        if same(held, wanted):
            return True
        started = time.perf_counter()
        try:
            gc.unfreeze()
            done = engine.set_weight_delta(wanted)
        except Exception as error:
            self.decisions.append(dict(action='set_weight_delta', role='engine', error=type(error).__name__))
            self.drop('engine', 'The kept video model could not take the new acceleration LoRA')
            return False
        self.decisions.append(dict(action='set_weight_delta', role='engine', seconds=time.perf_counter() - started, **done))
        return True

    def set_canvas(self, engine, canvas):
        """Give a kept engine this request's size, length and references. False: it could not take them and is gone."""
        held = getattr(engine, 'canvas', None)
        names = [name for name in CANVAS_NAMES if held is not None and canvas and held.get(name) != canvas.get(name)]
        if not names:
            return True
        row = dict(action='set_canvas', role='engine', changed=names)
        try:
            engine.set_canvas(canvas)
        except Exception as error:
            self.decisions.append(dict(row, error=type(error).__name__))
            self.drop('engine', 'The kept video model could not take the new size')
            return False
        self.decisions.append(row)
        return True

    def set_sampling(self, engine, options):
        """Give a kept engine this request's step count, step cache, time shifts and task. False: it could not take them and is
        gone."""
        held, steps, cache = getattr(engine, 'config', {}), options.get('steps', 8), options.get('step_cache')
        shifts, renoise, levels, rule = (options.get(name) for name in ('shifts', 'renoise', 'step_points', 'step_rule'))
        task = options.get('task') or 't2va'  # What the engine takes when the request names none.
        tasks = (task, options.get('adaln_task') or task)
        had = (getattr(engine, 'task', task), getattr(engine, 'adaln_task', tasks[1]))
        if (held.get('steps', steps) == steps and held.get('step_cache') == cache and held.get('shifts') == shifts
                and had == tasks and held.get('renoise') == renoise and held.get('step_points') == levels
                and held.get('step_rule') == rule):
            return True
        row = dict(action='set_sampling', role='engine', steps=[held.get('steps'), steps],
                   step_cache=[held.get('step_cache'), cache],
                   **({} if held.get('shifts') == shifts else dict(shifts=[held.get('shifts'), shifts])),
                   **({} if had == tasks else dict(task=[had[1], tasks[1]])),
                   **({} if held.get('renoise') == renoise else dict(renoise=renoise)),
                   **({} if held.get('step_points') == levels else dict(step_points=levels)),
                   **({} if held.get('step_rule') == rule else dict(step_rule=rule)))
        started = time.perf_counter()
        try:
            engine.set_sampling(steps, cache, **({} if shifts is None else dict(shifts=shifts)), **(dict(renoise=renoise) if renoise else {}),
                                **({} if levels is None else dict(step_points=levels)), **({} if rule is None else dict(step_rule=rule)),
                                **({} if had == tasks else dict(task=task, adaln_task=options.get('adaln_task'))))
        except Exception as error:
            # Short of memory, a damaged table, or a step count without a stored table: load as for a first video.
            self.decisions.append(dict(row, error=type(error).__name__))
            self.drop('engine', 'The kept video model could not take the new sampling steps')
            return False
        self.decisions.append(dict(row, seconds=time.perf_counter() - started))
        return True

    def engine(self, request, factory):
        preloaded = self.preloaded
        identity = self.engine_peak_key(request)
        options, canvas = request['engine_options'], request.get('geometry', {})
        reuse_identity = self.engine_key(request)
        found = self.take('engine', reuse_identity)
        if found is not None:
            # The refined-text memo was computed with the arithmetic that the engine was loaded with.
            held = getattr(found, 'config', {})
            if isinstance(getattr(found, 'refined_text_memo', None), dict) and any(
                    name in held and held[name] != options.get(name) for name in ENGINE_ARITHMETIC_OPTIONS):
                found.refined_text_memo = {}
        # A larger host-cache allowance does not change weights or arithmetic.
        # Keep the existing affordable cache rather than rereading every block
        # just to pin one more layer. A lower cap must still release the old
        # placement; never silently retain pins beyond a reduced RAM budget.
        # The allowance is a ceiling the load may not have reached, and free
        # RAM moves it between requests: compare what the cache really pinned.
        config = getattr(found, 'config', {})
        retained_pin_gb = config.get('pin_host_gb', 0.)
        requested_pin_gb = options.get('pin_host_gb', 0.)
        # Blocks that go onto the card for this request take their locked copies out of host memory (rebind).
        if (found is not None and self.locked_gb(config) > requested_pin_gb
                and self.locked_gb(config, self.given_back(found, options.get('resident_blocks', 0))) > requested_pin_gb):
            self.drop('engine', 'Host weight cache allowance decreased')
            found = None
        hit = found is not None
        from .policy import BLOCK_BYTES
        # Use the same measured token/head envelopes as placement. The old
        # 10 GiB * tokens / 107856 estimate admitted a 13.19 GiB idle encoder
        # beside a 5090 request whose sampling actually reserved 18.71 GiB.
        # This only evicts idle models; it never lowers the requested compute.
        workspace, source, rows = sampling_workspace(options, canvas)
        estimate = int(options.get('resident_blocks', 0)*BLOCK_BYTES + workspace)
        # A preview samples the first pass alone, under the key of the request
        # it previews. Its peak is evidence for another preview only: an
        # upscale of it runs the second pass, whose workspace is about twice
        # as large, and an idle audio decoder admitted on the preview's figure
        # stayed on the card through that pass. A complete request's peak
        # covers a preview too.
        preview = request.get('preview') is True
        observed = self.peaks.get((PREVIEW_STAGE if preview else 'engine', identity))
        if observed is None and preview:
            observed = self.peaks.get(('engine', identity))
        peak = estimate if observed is None else observed
        # Sampling is the long stage: an idle model stays through it only where
        # the device still holds both beside every other application.
        self.make_room('engine', peak, model=found, device=True, ram_need=8*GiB)
        self.decisions[-1]['evidence'] = dict(source=source if observed is None else 'complete_local_stage_peak',
            cold_estimate_bytes=estimate, observed_peak_bytes=observed, video_and_reference_tokens=rows,
            head_chunk=options.get('head_chunk', 8), window_batch=options.get('window_batch', 1),
            requested_pin_host_gb=requested_pin_gb,
            retained_pin_host_gb=retained_pin_gb if hit else None)
        if found is not None and not self.set_canvas(found, canvas):
            found, hit = None, False        # Known before its weights are put back on the card.
        if found is not None and is_parked(found):
            started = time.perf_counter()
            # A plan with fewer blocks on the card: the others stay in host memory, where rebind() places them. The room
            # made above is the new plan's, and all of them at once may not fit beside what was kept.
            wanted = options.get('resident_blocks', 0)
            held = getattr(found, 'config', {}).get('resident_blocks')
            fewer = type(held) is int and held > wanted
            moved = found.unpark(wanted) if fewer else found.unpark()
            self.decisions.append(dict(action='unpark', role='engine', moved_bytes=moved,
                                       seconds=time.perf_counter() - started))
        if found is not None and not (self.set_weight_delta(found, options)
                                      and self.rebind(found, request['cache'], options)
                                      and self.set_sampling(found, options)):
            found, hit = None, False
        if preloaded is not None:
            # The preloaded model is the one held until a request takes or drops it.
            if hit:
                self.preload_outcome('hit')
            else:
                # Dropped just now for other settings, block count or host allowance: this request loads its own.
                from .engine_preload import differences
                changed = differences(preloaded['parts'], self.engine_parts(request))
                row = self.preloads[-1] if self.preloaded is None and self.preloads else None
                if row is not None and row['outcome'] == 'dropped':
                    row.update(outcome='miss', differs=changed)
                    print(json.dumps(dict(event='video_model_preload', **row)), flush=True)
                else:
                    self.preloaded = preloaded
                    self.preload_outcome('miss', differs=changed)
        if found is None:
            found = factory()
            self.put('engine', reuse_identity, found)
        # What it takes on the card, kept for a later preload of the same settings (engine_preload) even when a later
        # stage of this request releases it.
        self.engine_card_bytes = gpu_bytes(found)
        memo = getattr(found, 'refined_text_memo', None)
        if isinstance(memo, dict):
            text_identity = self.refined_text_key(request)
            cached = self.take('conditioning', text_identity)
            if cached is None:
                cached = ConditioningMemo(memo)
                self.put('conditioning', text_identity, cached)
            found.refined_text_memo = cached.memo
        return found, hit

    def encoder_room(self, clip, tokens, fallback_peak):
        """Admit a reused encoder with this input's workspace estimate."""
        import math
        workspace = clip.workspace_bytes(tokens, 'whole')
        weights = clip.model_bytes()
        source = 'encoder_workspace_formula'
        if type(weights) in (int, float) and math.isfinite(weights) and weights > 0:
            # Charge the larger of the packed model and what is on the card, plus the forward's workspace.
            peak = max(weights, gpu_bytes(clip)) + max(2*GiB, workspace)
        else:
            peak, source = fallback_peak, 'encoder_checkpoint_estimate'
        # Measured: a reused encoder grew the whole session's guarded working
        # set by 4 GiB beside 21.5 GiB of retained engine weights, passing a
        # 25 GiB budget that a 2 GiB admission had accepted. Charge 4 GiB so
        # the retained host copy is parked first on tight machines.
        self.make_room('encoder', min(self.gpu_budget, peak), model=clip, ram_need=4*GiB)
        self.decisions[-1]['evidence'] = dict(source=source, cold_estimate_bytes=int(fallback_peak),
                                            requested_peak_bytes=int(peak))

    def decoder_room(self, options, canvas, *, int8_bytes=None):
        """Card memory for the decode that comes next; returns the options, with fewer resident blocks where a kept model stays for it.

        `int8_bytes`: what the decode takes with the INT8 decoder (vae_int8.bytes_wanted), which lies on the card whole: giving up
        resident blocks makes no room for it. `decoder_for_int8` tells the decode what the room is for: True, the INT8 decoder;
        False, the FP16 one, because only it fits beside the video model kept for the next request; None, not said."""
        self.decoder_for_int8, self.decode_asked = None, (options, canvas)
        if int8_bytes and options.get('vae') != 'skipped':
            return self.room_for_int8(options, canvas, int8_bytes)
        if options.get('vae') == 'skipped':
            # The fastest mode draws its pixels with the adapter's head and never reads the video VAE: room for
            # the head's planned peak only. A resident VAE stays like any other kept model, evicted only when the
            # head needs its memory, and the VAE's own estimates, peaks and options do not apply.
            # Host memory of the stage, from the code rather than a measurement: the head's BF16 weights pass through
            # the host before the GPU (policy.PIXEL_HEAD_WEIGHT_BYTES, 1.1 GiB) and it returns its uint8 frames on the
            # host (frames x height x width x 3: 0.36 GiB at 1344x768 5 s). Never below the VAE stage's 2 GiB.
            from .policy import PIXEL_HEAD_WEIGHT_BYTES
            frames = (canvas.get('frames', 0) * canvas.get('width', 0) * canvas.get('height', 0) * 3
                      if all(type(canvas.get(name)) is int for name in ('frames', 'width', 'height')) else 0)
            # A head larger than the budget lays its two arrays of tokens in host memory (dwd_head.LAYOUTS): four BF16 tokens
            # of 2048 for each latent one, twice.
            aside = 2 * 4 * 2048 * 2 * canvas.get('video_tokens', 0) if options['pixel_head_bytes'] > self.gpu_budget else 0
            self.make_room('pixel_head', min(self.gpu_budget, options['pixel_head_bytes']),
                           ram_need=max(2*GiB, PIXEL_HEAD_WEIGHT_BYTES + frames + aside))
            return options
        if options.get('offload'):
            # The streamed decoder installs offload hooks on a different model;
            # its workspace cannot credit a cached full-GPU decoder it won't use.
            self.drop('video_vae', 'The requested streamed decoder cannot reuse the full-GPU VAE')
            from .policy import decoder_block_bytes
            need = (options.get('resident_blocks', 0)
                    * decoder_block_bytes(linear_compute_cache=bool(options.get('linear_compute_cache')))
                    + 4*GiB)
        else:
            need = 15*GiB + max(0, (canvas.get('video_tokens', 72576)-72576)*30000)
        observed = self.peaks.get(('decode', key(dict(options=options, canvas=canvas))))
        if observed is not None:
            need = observed
            if options.get('offload'):
                if self.engine_on_gpu() and not self.engine_kept_after_request():
                    # The decoder would give up resident blocks so that the engine stays on the card, and the
                    # host then releases the engine after this request anyway: a slower decode for nothing.
                    # Without a measured peak (the first decode of a session) the engine is released here too.
                    self.drop('engine', 'Host memory will not keep the engine for the next request; the decoder takes its room')
                options, need = self.fit_observed_decoder(options, observed)
        self.make_room('video_vae', min(self.gpu_budget, need),
                       model=self.entries.get('video_vae', {}).get('model'), ram_need=2*GiB)
        return options

    def room_without_int8(self):
        """The room of the last decoder_room again, for the FP16 decoder."""
        return self.decoder_room(*self.decode_asked)

    def room_for_int8(self, options, canvas, wanted):
        """decoder_room for a decode that can use the INT8 decoder."""
        from .vae_int8 import converted
        whole = not options.get('offload')
        entry = self.entries.get('video_vae')
        if not whole and entry is not None and not converted(entry['model']):
            self.drop('video_vae', 'The requested streamed decoder cannot reuse the full-GPU VAE')
        wanted += max(DECODE_SLACK_BYTES, int(wanted * DECODE_SLACK_FRACTION))
        cached = self.entries.get('video_vae', {}).get('model')
        others = sum(gpu_bytes(entry['model']) for role, entry in self.entries.items() if role not in ('engine', 'video_vae'))
        room = self.available() + others
        if not whole and room < wanted and self.engine_on_gpu() and self.engine_kept_after_request():
            # Only without the engine, which the next request would have to load again. The FP16 decoder with fewer blocks on the
            # card may fit beside it, and is then the faster way for the two together.
            from .policy import decoder_block_bytes
            from .vae_int8 import tiles_of
            planned = options.get('resident_blocks', 0)
            block = decoder_block_bytes(linear_compute_cache=bool(options.get('linear_compute_cache')))
            peak = self.peaks.get(('decode', key(dict(options=options, canvas=canvas))))
            if peak is None:
                peak = int(STREAMED_DECODE_BYTES * max(1, tiles_of(canvas) / 28)) + planned * block
            if peak - planned * block + max(DECODE_SLACK_BYTES, int(peak * DECODE_SLACK_FRACTION)) <= room:
                self.decoder_for_int8 = False
                options, need = self.fit_observed_decoder(options, peak)
                self.make_room('video_vae', min(self.gpu_budget, need), ram_need=2*GiB)
                return options
        self.decoder_for_int8 = True
        self.make_room('video_vae', min(self.gpu_budget, wanted), model=cached, ram_need=2*GiB)
        return options

    def engine_kept_after_request(self):
        """Whether settle() would keep the engine for the next request with host memory as it is now.

        The same order and need as settle(): lower-priority models go first, and each one that holds host memory
        returns it; the engine stays if the next request's start fits before the engine's turn comes, or if it holds
        no host memory at all (settle() keeps such a model on the card).
        """
        order = eviction_order(self.habit())
        freed, start = 0, self.next_request_host_bytes()
        for role in (*order, *(role for role in self.entries if role not in order)):
            if self.ram_fits(max(0, start - freed)):
                return True
            if role == 'engine':
                # settle() keeps a model wholly on the card: dropping it frees no host memory.
                entry = self.entries.get(role)
                return entry is not None and gpu_only(entry['model'])
            entry = self.entries.get(role)
            if entry is not None and not gpu_only(entry['model']):
                if role == 'pixel_head':
                    # The fastest mode's head weights are plain host tensors, not pinned: settle() sees their
                    # release in live RAM, so count them here too (about 0.8 GB).
                    freed += host_bytes(entry['model']) or 0
                else:
                    freed += sum(pinned_cpu_storages(entry['model']).values()) + parked_bytes(entry['model'])
        return self.ram_fits(max(0, start - freed))

    def fit_observed_decoder(self, options, observed):
        """Options and peak for a decoder that has run before, with the allocator's slack.

        The models kept for the next request are admitted against the measured
        peak, which leaves out the caching allocator's own overhead: a peak
        that only just fits leaves the allocator fragmented at its limit and
        the first clip fails. Leave that slack by dropping resident decoder
        blocks first, which only moves weight transfers and decodes the same
        values, so a kept model is evicted only when no block is left to drop.
        """
        slack = max(DECODE_SLACK_BYTES, int(observed * DECODE_SLACK_FRACTION))
        planned = options.get('resident_blocks', 0)
        if planned:
            from .policy import decoder_block_bytes
            block = decoder_block_bytes(linear_compute_cache=bool(options.get('linear_compute_cache')))
            cut = min(planned, max(0, -(-(observed + slack - self.available()) // block)))
            if cut:
                options, observed = dict(options, resident_blocks=planned - cut), observed - cut * block
        return options, observed + slack

    def snapshot(self):
        if not torch.cuda.is_initialized():
            return dict(reclaimable_gpu_bytes=0, reclaimable_ram_bytes=0, gpu_uuid=None, models=[],
                        evictions=list(self.evictions), preloads=list(self.preloads))
        uuid = str(getattr(device_properties(torch), 'uuid', ''))
        if uuid and not uuid.startswith(('GPU-', 'MIG-')):
            uuid = 'GPU-' + uuid
        host, committed = {}, {}
        for entry in self.entries.values():
            host.update(pinned_cpu_storages(entry['model']))
            committed.update(pinned_cpu_storages(entry['model'], committed=True))
        # Parked engine weights: private host copies, freed with the model.
        parked = sum(parked_bytes(entry['model']) for entry in self.entries.values())
        memory, gpu_capacity, idle_working = None, None, None
        from .system import windows
        if not windows():
            from .ram import ProcessMemory
            from .system import inference_memory_sample
            import os
            # What the RAM guard charges a request for this worker before the request adds anything (see credit()).
            own = inference_memory_sample(ProcessMemory().sample(os.getpid()))
            idle_working = int(own) if isinstance(own, (int, float)) and own > 0 else None
        if windows():
            from .ram import ProcessMemory
            import os
            # Use the same Windows physical/mapped/commit accounting as the
            # active-request guard, not raw GlobalMemoryStatusEx availability.
            memory = ProcessMemory().sample(os.getpid())
            from .gpu_budget import owned_pool_capacity
            gpu_capacity = owned_pool_capacity(torch)
        can_release_host = host_cache_release_supported(torch)
        return dict(reclaimable_gpu_bytes=torch.cuda.memory_reserved(),
                    allocated_gpu_bytes=torch.cuda.memory_allocated(),
                    reclaimable_ram_bytes=(sum(host.values()) if can_release_host else 0) + parked,
                    reclaimable_commit_bytes=(sum(committed.values()) if can_release_host else 0) + parked,
                    retained_pinned_ram_bytes=sum(host.values()), parked_ram_bytes=parked,
                    host_cache_release_supported=can_release_host,
                    memory=memory, gpu_capacity=gpu_capacity, idle_working_ram_bytes=idle_working,
                    ram_credit_scope='Owned pinned model storage and parked engine weights; deduplicated, reclaimable on eviction. No mapped-page or swap credit; commit only for private storage.',
                    gpu_uuid=uuid, models=[dict(role=role, gpu_bytes=gpu_bytes(entry['model']))
                                           for role, entry in self.entries.items()], decisions=self.decisions,
                    evictions=list(self.evictions), preloads=list(self.preloads))

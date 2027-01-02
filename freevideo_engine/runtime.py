"""VDN T2VA/FL2VA engine with file-backed weights and bounded layer offloading."""
import contextlib
import gc
import hashlib
import json
import os
import sys
from pathlib import Path
import time
import types

import torch

from . import engine_preload, model_folder, shared_reading
from .adaln import CachedModulation, StepModulation, TableCache, ScheduleCursor, schedule_embeddings, schedule_timesteps
from .attention import WindowAttention
from .backends import get_backend
from . import base_model
from .paths import base_path, checkpoint_path
from .pin_ahead import closed_when_a_load_fails
from .processes import pin_attention_priority
from .torch_compat import empty_host_cache


def _load_safetensors(path, names=None):
    """Materialize a shard, or these tensors of it, without retaining a file mapping.

    ``safetensors.torch.load_file`` uses a memory map by default.  That is
    useful for Linux page-cache reuse, but on Windows the section view also
    reserves system commit for the whole shard.  During model preparation we
    only need the tensors, so read them through the platform-aware streamed
    opener and close the handle before returning the dictionary.  Linux keeps
    its mmap path. Windows reads each shard on a few threads without a
    mapping (``tensor_io.ParallelReads``), twice as fast as safetensors'
    ``pread`` backend on the RTX 5060 Ti machine.
    """
    from .system import windows
    if windows():
        from .tensor_io import ParallelReads
        reads = ParallelReads(path)
        try:
            if not reads.skipped:
                return reads.tensors(sorted(reads.entries if names is None else names, key=lambda name: reads.entries[name][2]))
        finally:
            reads.close()
    from .streamed_weights import _open_safetensors
    with _open_safetensors(path, framework='pt', device='cpu') as handle:
        return {name: handle.get_tensor(name) for name in (handle.keys() if names is None else names)}


def modulation_task(task, adaln_task=None):
    """Whose timesteps the sampling table of a request holds."""
    if adaln_task not in (None, task, 'ref2va_audio') and not (task == 'ref2va' and adaln_task == 'ref2va_av'):
        raise ValueError('Unsupported continuation modulation schedule')
    return adaln_task or task


def weight_headroom(canvas, *, streamed, cpu_outputs, residual_offload):
    """Host memory the retained weights leave to the rest of a video of this size."""
    from .system import weight_cache_headroom, residual_host_headroom
    room = weight_cache_headroom(streamed=streamed, cpu_outputs=cpu_outputs, canvas=canvas)
    if residual_offload:
        # The new pageable residual must not compete with retained weights.
        # A reference packed residual is ~0.75 GiB; reserve 1 GiB and scale
        # with video/reference rows. The live RAM guard remains in charge.
        room += residual_host_headroom(canvas)
    return room


def renoising_passes(value):
    """Which passes put new noise on the finished picture at each step: none, the 'first', or 'both'."""
    if value not in (None, 'first', 'both'):
        raise ValueError("New noise at each step is for the 'first' pass or for 'both'")
    return value


def pass_reserves(canvas, config, *, cpu_outputs, residual_offload):
    """(locked, RAM views): what a video of this size still allocates after the weights."""
    from .streamed_weights import HOST_VIEW_RESERVE
    from .system import residual_host_headroom
    # Locked buffers allocated after the weights must also fit the Windows
    # non-local budget: CPU attention readouts grow with this request's rows.
    from .windows_gpu_memory import NONLOCAL_PIN_RESERVE, nonlocal_readout_bytes, nonlocal_residual_bytes
    readouts = (nonlocal_readout_bytes(canvas, config.num_attention_heads * config.attention_head_dim) if cpu_outputs else 0)
    residual = residual_host_headroom(canvas) if residual_offload else 0
    # RAM views fill during the first pass; leave what the refine pass will
    # still allocate. A 20 s request that let views take that room drove
    # physical availability to 0.01 GiB when its full-size readouts arrived.
    return (NONLOCAL_PIN_RESERVE + readouts + (nonlocal_residual_bytes(residual) if residual_offload else 0),
            HOST_VIEW_RESERVE + readouts + residual)


def refined_text_memo_capacity(canvas):
    """Stage prompts of an early-reference canvas plus the top-level prompt and one spare."""
    return len(((canvas or {}).get('early_reference') or {}).get('conditions') or []) + 2


def table_settings(table_cache, adaln_cache=True):
    """The entries of an engine's config that its sampling table decides."""
    return {'adaln_mode': ('portable-model-asset' if table_cache is not None and table_cache.asset else
                           'optional-model-asset' if table_cache is not None and table_cache.optional_loaded else
                           'local-precompute' if adaln_cache else 'original-projections'),
            'adaln_optional_blocks': len(table_cache.optional_loaded) if table_cache is not None else 0,
            'adaln_downloaded_files': len(table_cache.optional_downloaded) if table_cache is not None else 0,
            'adaln_downloaded_bytes': table_cache.optional_download_bytes if table_cache is not None else 0,
            'adaln_table_identity': table_cache.identity if table_cache is not None else None,
            'adaln_table_producer': table_cache.producer if table_cache is not None else None}


class Engine:
    model_kind = base_model.HYBRID   # base_model.describe of the prepared weights
    shifts = base_model.shifts(base_model.HYBRID)
    renoise = None
    step_rule = None        # of a plugin (step_rule_plugin)
    interval_heads = None   # those of an acceleration LoRA that has output heads for parts of the sampling time

    @torch.no_grad()
    @closed_when_a_load_fails
    def __init__(self, cache, *, base=None, checkpoint=None,
                 attention='dense', prefetch=True, adaln_cache=False,
                 inference_kernels=False, query_chunk=0, ff_chunk=0, head_chunk=0,
                 offload_refiner=False, attention_cpu_outputs=False, preload_host=False,
                 pin_host_weights=False, adaln_disk_cache=False, projection_chunk=0,
                 grouped_attention_outputs=False, fp8_ff_recompute=False,
                 resident_blocks=0, pin_host_gb=0., cache_refined_text=False, steps=8,
                 window_batch=1, linear_compute='native-fp8', input_cache_dir=None,
                 fp8_gemm='auto', window_varlen=False, varlen_smooth_k=True,
                 task='t2va', stream_weights=False, canvas=None, head_parallelism=1,
                 residual_offload=False, device_backend=None, gpu_allocation_bytes=None,
                 fetch_tables=True, adaln_task=None, step_cache=None, fast_tier=None, should_stop=None, shifts=None,
                 sparse_attention=None, weight_delta=None, renoise=None, step_points=None, step_rule=None):
        from .step_cache import requested
        requested(step_cache)  # Validate the effective selection before loading weights.
        from . import sparse_attention as sparse
        sparse_asked, sparse_attention = sparse_attention, sparse.requested(sparse_attention)
        if shifts is not None and fast_tier is not None:
            raise ValueError('The fastest mode samples on its own points')
        if weight_delta is not None and fast_tier is not None:
            raise ValueError('The fastest mode brings its own adapter')
        self.device_backend = device_backend if device_backend is not None else get_backend()
        if gpu_allocation_bytes is not None and (type(gpu_allocation_bytes) is not int or gpu_allocation_bytes < 0):
            raise ValueError('GPU allocation limit must be a nonnegative byte count')
        self.gpu_allocation_bytes = gpu_allocation_bytes
        # Compiling ahead of a request never fetches a sampling table: the
        # directories of tables it compiled with zeros (adaln.TableCache).
        self.fetch_tables = fetch_tables
        self.table_placeholders = set()
        if self.device_backend.capabilities.name != 'cuda':
            raise NotImplementedError('Engine model execution currently requires the CUDA backend')
        from .media_request import TASKS
        if task not in TASKS:
            raise ValueError('Unsupported Engine task: ' + str(task))
        self.task, self.adaln_task = task, modulation_task(task, adaln_task)
        if type(residual_offload) is not bool:
            raise ValueError('Residual offload must be boolean')
        if residual_offload and (not projection_chunk or not inference_kernels):
            raise ValueError('Residual offload requires bounded packing and fused inference blocks')
        self.canvas = dict(canvas) if canvas is not None else None
        # Ends the Performance slider's pause after a step early (performance.step_boundary), as it stops the load.
        self.should_stop = should_stop
        self.weight_cache_headroom_bytes = weight_headroom(self.canvas, streamed=stream_weights,
                                                           cpu_outputs=attention_cpu_outputs, residual_offload=residual_offload)
        base = base_path() if base is None else Path(base)
        checkpoint = checkpoint_path() if checkpoint is None else Path(checkpoint)
        if linear_compute not in ('native-fp8', 'bf16-weight-only', 'int8'):
            raise ValueError('Unknown linear compute policy')
        if min(query_chunk, ff_chunk, head_chunk, projection_chunk) < 0:
            raise ValueError('Chunk sizes cannot be negative; zero disables chunking')
        if window_batch < 1:
            raise ValueError('Window batch must be positive')
        if type(head_parallelism) is not int or head_parallelism not in (1, 2, 4):
            raise ValueError('Head parallelism must be 1, 2 or 4')
        if head_parallelism > 1 and (resident_blocks != 50 or attention_cpu_outputs or grouped_attention_outputs or not head_chunk):
            raise ValueError('Parallel head groups require all 50 blocks resident and GPU head outputs')
        if attention_cpu_outputs and not head_chunk:
            raise ValueError('CPU attention outputs require head chunking')
        if grouped_attention_outputs and not attention_cpu_outputs:
            raise ValueError('Grouped readouts require CPU attention outputs')
        if pin_host_weights and preload_host:
            raise ValueError('Pinned weights already include host preloading; select one storage mode')
        if pin_host_gb < 0 or resident_blocks < 0:
            raise ValueError('Residency and host cache budgets cannot be negative')
        if pin_host_gb and (pin_host_weights or preload_host):
            raise ValueError('Bounded pinning is a separate storage mode')
        if stream_weights and (pin_host_weights or preload_host):
            raise ValueError('Streamed weights allow a bounded pinned subset, but not host preload or whole-model pinning')
        if cache_refined_text and (not offload_refiner or not projection_chunk):
            raise ValueError('Text refinement caching requires refiner offloading and streamed packing')
        self.base = Path(base)
        self.steps = steps
        self.prefetch = prefetch
        self.cache = Path(cache)
        self.input_cache_dir = input_cache_dir
        self.closed = False
        # (module, '_parameters' or '_buffers', name) moved to host by park().
        self.parked = None
        self.offloader = None
        self.stream_weight_source = None
        self.stream_refiner_count = 0
        self.rebinding = False   # True while engine_rebind changes this engine, and after a change that stopped.
        self.cache_refined_text = cache_refined_text
        self.refiner_released = False
        self.refined_text_memo = {}
        self.refined_text_memo_capacity = refined_text_memo_capacity(self.canvas)
        started = time.perf_counter()
        from .weight_delta import ROOT, WeightDelta, on_card
        # Read beside everything below: a layer that comes to the card waits for its own part only.
        change = WeightDelta(weight_delta['path'], ahead=True) if weight_delta is not None else None
        manifest = json.loads((self.cache / 'manifest.json').read_text(encoding='utf-8'))
        self.model_folder = model_folder.find(self.cache, manifest)     # a LoRA folder holds only the adapter's factors
        online_lora = manifest.get('online_lora', {})
        self.online_lora_root = online_lora.get('blocks', {}).get('root', {}).get('file')
        if online_lora:
            if not head_chunk or not inference_kernels:
                raise ValueError('Online LoRA requires bounded attention; select the automatic generation profile')
            ff_chunk = ff_chunk or 2048
        lora_paths = [self.cache / spec['file'] for spec in online_lora.get('blocks', {}).values()]
        from .adaln_assets import SLIM_FORMATS, validate_catalog, restore_projections
        portable_adaln = manifest.get('format') in SLIM_FORMATS
        if portable_adaln:
            # In the slim format these constants are model parameters, not a
            # disposable optimization cache. The effective mode is reported.
            adaln_cache = True
        fast = None
        from .step_grid import points
        self.raw_grid = points(step_points, steps)
        if fast_tier is not None:
            # The adapter's own modulation replaces the tables; no 8-step table is read.
            from .fast_tier import RAW_GRID
            from .fast_tier_runtime import Runtime
            from .fast_tier import STEPS
            if manifest.get('precision') != 'int8' or steps != STEPS:
                raise ValueError('The fastest mode runs two steps on the int8 model')
            fast, self.raw_grid = Runtime(self.device_backend.device), RAW_GRID
        from .long_paths import io_path
        weight_places = self.weight_places = shared_reading.Places(self.model_folder)
        weight_file = weight_places.entry
        for group in manifest['groups']:
            # Through the long-path form, as the manifest was read: a deep install path is not a missing file. One
            # that is missing stops the run with FileNotFoundError, which the page answers by downloading the
            # model's missing files again (comfy_bridge.repair_model_files).
            places = ([self.cache / group['file']] if group['file'].startswith(model_folder.OWN) else weight_places.of(group['file']))
            size = sum(io_path(place).stat().st_size for place in places)
            if len(places) == 1 and size != group['bytes']:     # beside a base the bytes are checked as they are read
                raise ValueError('Incomplete prepared weights')
        self.attention = WindowAttention(attention, query_chunk, window_batch,
                                         window_varlen=window_varlen,
                                         varlen_smooth_k=varlen_smooth_k, device_backend=self.device_backend)
        self.model_kind = base_model.describe(manifest)
        self.shifts = base_model.shifts(self.model_kind, shifts)
        self.renoise, self.step_rule = renoising_passes(renoise), step_rule
        model = base_model.skeleton(self.base, Path(checkpoint), self.model_kind)
        validate_catalog(manifest, len(model.transformer_blocks))
        self.nonlocal_reserve_bytes, self.host_view_reserve_bytes = pass_reserves(
            self.canvas, model.config, cpu_outputs=attention_cpu_outputs, residual_offload=residual_offload)
        if resident_blocks > len(model.transformer_blocks):
            raise ValueError('More resident blocks requested than the model contains')
        # Build the streamed source before binding transformer blocks.  The
        # previous order loaded every non-resident block into CPU tensors and
        # only converted them to zero-storage placeholders when the first
        # LayerOffloader was created at sampling time.  On Windows that made
        # model preparation retain the whole checkpoint's CPU working set (and
        # its pagefile commit) even though stream_weights was selected. On
        # Windows, select the bounded pinned subset one block at a time; a
        # load-all pass would consume the free RAM used to admit that cache.
        # Discard unpinned blocks immediately and restore them on demand.
        streamed_source = None
        from .system import windows
        incremental_pinning = stream_weights and bool(pin_host_gb) and windows()
        prepared_pins = dict(logical=0, reserved=0, seconds=0., views=0, unread=0, unread_bytes=0)
        # The limit that first locked fewer layers than planned (see offload.live_pin_limits).
        pin_limits = []
        streamed_refiner_count = (len(model.token_refiner.refiner_blocks)
                                  if stream_weights and offload_refiner and not cache_refined_text else 0)
        if stream_weights and not adaln_cache:
            # SafetensorLayers indexes every streamed shard up front.  Slim
            # caches may restore their AdaLN projections lazily, so ensure
            # those files exist before constructing that index.
            if any(not (self.model_folder / f'adaln/{index:02d}.safetensors').is_file()
                   for index in range(resident_blocks, len(model.transformer_blocks))):
                restore_projections(self.model_folder, manifest)
        if stream_weights and (not pin_host_gb or incremental_pinning):
            from .streamed_weights import SafetensorLayers
            streamed_prefixes = ([f'token_refiner.refiner_blocks.{index}.'
                                  for index in range(streamed_refiner_count)]
                                 + [f'transformer_blocks.{index}.'
                                    for index in range(resident_blocks, len(model.transformer_blocks))])
            streamed_paths = [weight_file('root.safetensors')] if streamed_refiner_count else []
            streamed_paths += [weight_file(f'blocks/{index:02d}.safetensors')
                               for index in range(resident_blocks, len(model.transformer_blocks))]
            if not adaln_cache:
                streamed_paths += [weight_file(f'adaln/{index:02d}.safetensors')
                                   for index in range(resident_blocks, len(model.transformer_blocks))]
            if streamed_prefixes:
                streamed_source = SafetensorLayers(streamed_paths + lora_paths, streamed_prefixes, host_views=True,
                                                   host_view_reserve=self.host_view_reserve_bytes, beside_compute=True)
                self.stream_weight_source = streamed_source
                # Only source-backed placeholders may remain empty between
                # refinement requests; pinned groups keep their own storage.
                self.stream_refiner_count = streamed_refiner_count
        def unread_weights(index):
            """Layout-only tensors for a streamed block that loading cannot keep.

            A block is read here only for a pinned group or a view. Otherwise
            its values are dropped, and where RAM is that short the file cache
            cannot hold them until the first step either.
            """
            if streamed_source is None or not streamed_source.reads_while_loading or index < resident_blocks:
                return None
            from .offload import loading_retains
            layer = streamed_refiner_count + index - resident_blocks
            budget = max(0, lock_bytes - prepared_pins['reserved']) if incremental_pinning else 0
            if loading_retains(streamed_source, layer, pin_budget_bytes=budget,
                               headroom_bytes=self.weight_cache_headroom_bytes,
                               nonlocal_reserve_bytes=self.nonlocal_reserve_bytes,
                               commit_reserve_bytes=self.gpu_commit_reserve(), limits=pin_limits):
                return None
            tensors = streamed_source.placeholders(layer, self.model_folder / f'blocks/{index:02d}.safetensors')
            if tensors is not None:
                prepared_pins['unread'] += 1
                prepared_pins['unread_bytes'] += sum(streamed_source.layer_bytes(layer).values())
            return tensors
        def prepare_streamed(block, index, unread=False):
            logical = 0
            if unread:
                # Placeholder values: never pin or view them. The first direct
                # read in sampling adopts a view if RAM allows by then.
                if beside_locked is not None:
                    beside_locked.close()       # no room for this one, nor for those after it
                self.device_backend.unload_streamed_layer(block, streamed_source, index)
                return
            if incremental_pinning:
                tick = time.perf_counter()
                logical, reserved = self.device_backend.prepare_streamed_layer(block, streamed_source, index,
                    pin_budget_bytes=max(0, lock_bytes - prepared_pins['reserved']),
                    headroom_bytes=self.weight_cache_headroom_bytes,
                    nonlocal_reserve_bytes=self.nonlocal_reserve_bytes,
                    commit_reserve_bytes=self.gpu_commit_reserve(), limits=pin_limits)
                prepared_pins['logical'] += logical
                prepared_pins['reserved'] += reserved
                prepared_pins['seconds'] += time.perf_counter() - tick
            else:
                self.device_backend.unload_streamed_layer(block, streamed_source, index)
            if not logical and beside_locked is not None:
                beside_locked.close()       # as above
            if not logical:
                # Its bytes are still in the file cache; later pins would evict them.
                prepared_pins['views'] += int(streamed_source.adopt(index))
        precision = manifest.get('precision', 'bf16')
        actual_fp8_gemm = self.device_backend.prepare_linears(model, manifest, linear_compute, fp8_gemm)
        root_weights = weight_places.load('root.safetensors', _load_safetensors)
        root_weights = {name: value if offload_refiner and name.startswith('token_refiner.refiner_blocks.') else value.to(self.device_backend.device)
                        for name, value in root_weights.items()}
        result = model.load_state_dict(root_weights, strict=False, assign=True)
        if result.unexpected_keys or any(not key.startswith('transformer_blocks.') for key in result.missing_keys):
            raise ValueError('Unexpected root weight keys')
        del root_weights
        weight_places.bind(model)
        lock_bytes = int(pin_host_gb * 1e9)
        weight_places.kept.plan([*(model.token_refiner.refiner_blocks if offload_refiner else ()),
                                 *list(model.transformer_blocks)[resident_blocks:]],
                                len(model.transformer_blocks) - resident_blocks, lock_bytes)
        if change is not None:
            change.bind(model)
        # Beside what the layers that stay on the card are read with.
        beside = shared_reading.Ahead(getattr(layer, '_freevideo_own', None) for layer in (
            *(() if offload_refiner else model.token_refiner.refiner_blocks), *list(model.transformer_blocks)[:resident_blocks]))
        beside_locked, readers = None, contextlib.ExitStack()
        readers.callback(beside.close)
        for name in ROOT:
            on_card(model.get_submodule(name))
        for block in () if offload_refiner else model.token_refiner.refiner_blocks:
            shared_reading.on_card(block)
            on_card(block)
        if fast is not None:
            fast.install_root(model)
            fast.install_features(model, steps)
        self.fast = fast
        # Read by the worker: this engine draws its pixels with the fastest mode's head, not the video VAE.
        self.pixel_head = fast is not None
        if online_lora:
            from .lora_online import attach_block
            attach_block(model, 'root', self.cache, manifest, _load_safetensors,
                         device='cpu' if offload_refiner else self.device_backend.device)
            from .interval_heads import load as load_heads
            self.interval_heads = load_heads(self.cache, manifest, _load_safetensors)
        if streamed_source is not None and streamed_refiner_count:
            # Refiner weights live in root.safetensors and otherwise remain a
            # second large CPU allocation until LayerOffloader is constructed.
            # Apply the same metadata-only representation used for transformer
            # blocks immediately after binding the root state.
            if change is not None:
                change.read()       # what may be locked is worked out from the memory that is left
            for index, block in enumerate(model.token_refiner.refiner_blocks):
                prepare_streamed(block, index)
        model.rope.to(self.device_backend.device)
        self.cursor = None
        self.schedule_hook = None
        embeddings = None
        if adaln_cache and fast is None:
            self.cursor = ScheduleCursor(schedule_timesteps(steps, task=self.adaln_task, points=self.raw_grid, **self.shifts))
        from .weight_delta import NO_TABLE, tables_manifest
        table_cache = (TableCache(self.model_folder, manifest['source_id'], steps, task=self.adaln_task,
                                 manifest=tables_manifest(manifest, weight_delta),
                                 timesteps=self.cursor.timesteps, channels=model.config.hidden_size, device='cpu',
                                 fetch=fetch_tables)
                       if adaln_cache and fast is None and (adaln_disk_cache or portable_adaln) else None)
        table_cache_hits = 0
        fast_replaced = 0
        adaln_prepare_seconds = 0.
        self.resident_weight_bytes = 0
        block_bind_seconds = 0.
        upload_submit_seconds = 0.
        block_order = list(range(len(model.transformer_blocks)))
        from .model_load_progress import PreparedBlocks
        block_progress = PreparedBlocks(len(block_order))
        block_progress.report()
        if streamed_source is not None and streamed_source.reads_while_loading:
            # Pins and views are granted in the order blocks are prepared, and
            # the blocks RAM cannot keep are read from the drive every step.
            # Prepared in index order those were the last blocks of the model.
            from .streamed_weights import spread_layer_order
            block_order[resident_blocks:] = [resident_blocks + index for index in
                                             spread_layer_order(len(block_order) - resident_blocks)]
        if incremental_pinning:     # one before it is wanted: more would be memory that a layer could have been locked in
            beside_locked = shared_reading.Ahead((getattr(model.transformer_blocks[index], '_freevideo_own', None)
                                                  for index in block_order[resident_blocks:]), count=1)
            readers.callback(beside_locked.close)
        from .block_upload import ahead
        reads_ahead = ahead([weight_file(f'blocks/{index:02d}.safetensors') for index in range(resident_blocks)],
                            [f'transformer_blocks.{index}.' for index in range(resident_blocks)], model.transformer_blocks)
        pins_ahead = None
        if stream_weights and pin_host_gb and streamed_source is None and fast is None and not online_lora and adaln_cache:
            # Locked on their own thread from here on; the end of this load takes them over.
            from . import pin_ahead
            streamed = range(resident_blocks, len(model.transformer_blocks))
            refiners = range(len(model.token_refiner.refiner_blocks) if offload_refiner and not cache_refined_text else 0)
            count = len(refiners) + len(streamed)
            pins_ahead = self.pins_ahead = pin_ahead.ahead(
                [weight_file('root.safetensors')] * bool(refiners) + [weight_file(f'blocks/{index:02d}.safetensors') for index in streamed],
                [f'token_refiner.refiner_blocks.{index}.' for index in refiners] + [f'transformer_blocks.{index}.' for index in streamed],
                self._pin_order(count, attention_cpu_outputs and cache_refined_text), lock_bytes,
                capacity=self._pin_capacity, first=change.read if change is not None else None)
        with readers, reads_ahead or contextlib.nullcontext():
            for prepared, index in enumerate(block_order, 1):
                if should_stop is not None and should_stop():
                    raise engine_preload.LoadCancelled('The video model load was stopped for a request that needs the card')
                if change is not None and index >= resident_blocks:
                    change.read()       # as above
                block = model.transformer_blocks[index]
                prefix = f'transformer_blocks.{index}.'
                adaln_started = time.perf_counter()
                table = table_cache.load(index, steps) if table_cache is not None else None
                cache_hit = table is not None
                if fast is not None:
                    block.adaln_proj = fast.modulation(index)
                elif cache_hit:
                    block.adaln_proj = StepModulation(table, self.cursor)
                    table_cache_hits += 1
                    del table
                else:
                    if (weight_delta or {}).get('modulation'):
                        raise LookupError(NO_TABLE)
                    if table_cache is not None:
                        table_cache.check_room(manifest, len(block_order))
                    if not (self.model_folder / f'adaln/{index:02d}.safetensors').is_file():
                        restore_projections(self.model_folder, manifest)
                    adaln = {name.removeprefix(prefix): value for name, value in
                             _load_safetensors(self.model_folder / f'adaln/{index:02d}.safetensors').items()}
                if adaln_cache and fast is None and not cache_hit:
                    if embeddings is None:
                        _, embeddings = schedule_embeddings(model, steps, task=self.adaln_task,
                                                            points=self.raw_grid, **self.shifts)
                    block.load_state_dict({name: value.to(self.device_backend.device) for name, value in adaln.items()}, strict=False, assign=True)
                    table = [block.adaln_proj(embedding) for embedding in embeddings]
                    if table_cache is not None:
                        table_cache.save(index, CachedModulation(table, self.cursor))
                    block.adaln_proj = StepModulation(table, self.cursor)
                    del table, adaln
                adaln_prepare_seconds += time.perf_counter() - adaln_started
                bind_started = time.perf_counter()
                reading = reads_ahead is not None and index < resident_blocks
                weights = reads_ahead.take(index) if reading else unread_weights(index)
                unread = weights is not None and not reading
                if weights is None:
                    weights = weight_places.load(f'blocks/{index:02d}.safetensors', _load_safetensors)
                weights = {name.removeprefix(prefix): value for name, value in weights.items()}
                if not adaln_cache:
                    weights.update(adaln)
                result = block.load_state_dict(weights, strict=False, assign=True)
                if result.unexpected_keys or any(not key.startswith('adaln_proj.step_') for key in result.missing_keys):
                    raise ValueError(f'Incomplete block {index}: {result}')
                del weights
                if online_lora:
                    from .lora_online import attach_block
                    attach_block(block, index, self.cache, manifest, _load_safetensors)
                if fast is not None:
                    # Outside the block's own tensors: the offloader and the prepared files never see them.
                    fast_replaced += fast.replace_matrices(index, block, index < resident_blocks)
                    if (own := getattr(block, '_freevideo_own', None)) is not None:
                        own.only(block)
                if not adaln_cache:
                    # ``weights.update(adaln)`` leaves the source dictionary alive
                    # until the next iteration. Drop it before replacing this
                    # block's storage with a streamed placeholder.
                    del adaln
                block_bind_seconds += time.perf_counter() - bind_started
                if index < resident_blocks:
                    # Bind one immutable block, enqueue its copies, then prepare
                    # the next. Do not retain all 50 CPU mappings before starting
                    # the upload. Default-stream ordering protects sampling and
                    # the table copies without another GPU weight buffer.
                    from .offload import cpu_weights
                    self.resident_weight_bytes += sum(value.numel() * value.element_size() for _, value in cpu_weights(block))
                    upload_started = time.perf_counter()
                    block.to(self.device_backend.device, non_blocking=True)
                    shared_reading.on_card(block)
                    if reading:
                        reads_ahead.uploaded(index)
                    on_card(block)
                    upload_submit_seconds += time.perf_counter() - upload_started
                elif streamed_source is not None:
                    # Keep only the bounded pinned subset or metadata. Immutable
                    # unpinned bytes are reopened by SafetensorLayers on demand,
                    # rather than accumulating until the first sampling step.
                    prepare_streamed(block, streamed_refiner_count + index - resident_blocks, unread)
                block_progress.complete(adaln_cache=adaln_cache, adaln_reused_blocks=table_cache_hits,
                    resident_uploaded_blocks=min(prepared, resident_blocks),
                    phase='Load cached blocks and upload resident weights', seconds=time.perf_counter() - started)
        if change is not None:
            change.read()
            del change
        if adaln_cache:
            del embeddings
        if self.cursor is not None:
            self.schedule_hook = model.register_forward_pre_hook(self.cursor.before, with_kwargs=True)
        if any(p.is_meta for p in list(model.parameters()) + list(model.buffers())):
            raise RuntimeError('Some transformer parameters are still on meta')
        model.eval().requires_grad_(False)
        from src.models.hybrid_transform import set_inference_mode, set_softmax_backend
        # Engine supplies every window call. Avoid upstream auto importing an
        # unselected optional attention package.
        set_softmax_backend(model, 'flex')
        from .local_build import activate, install_vdn
        if activate():
            install_vdn()   # before the inference kernels: nothing below compiles or builds here
        if inference_kernels:
            from .row_kernels import install as install_row_kernels
            from .linear_kernels import install as install_linear_kernels
            from .delta_guard import install as install_delta_guard
            install_row_kernels()
            install_linear_kernels()
            install_delta_guard()
        set_inference_mode(model, inference_kernels)
        self.attention.install(model)
        if precision == 'int8' and inference_kernels:
            from .dit_joined import install as install_joined_steps
            install_joined_steps(model)
        sparse.select(self.attention, model, sparse_attention)
        if head_chunk:
            if self.attention is None or not inference_kernels:
                raise ValueError('Head chunks require a window policy and inference kernels')
            from .head_chunk import install_head_chunks
            install_head_chunks(model, self.attention, head_chunk, cpu_outputs=attention_cpu_outputs,
                                projection_chunk=projection_chunk or 1024, grouped_outputs=grouped_attention_outputs,
                                parallelism=head_parallelism)
        if ff_chunk:
            for block in model.transformer_blocks:
                if precision == 'fp8' and linear_compute == 'native-fp8':
                    if not inference_kernels:
                        raise ValueError('FP8 FF chunks require the official inference kernels')
                    self.device_backend.install_chunked_ff(block.ff, ff_chunk, recompute=fp8_ff_recompute)
                    continue
                from .blocks import chunked_ff
                original = block.ff.forward
                block.ff._freevideo_unchunked_forward = original
                block.ff.forward = types.MethodType(chunked_ff(original, ff_chunk), block.ff)
        if projection_chunk:
            from .packing import install_streamed_forward
            install_streamed_forward(model, projection_chunk, residual_offload=residual_offload)
            if inference_kernels:
                from .blocks import install_bounded_blocks
                install_bounded_blocks(model, residual_offload=residual_offload)
        self.transformer = model
        print(json.dumps({'event': 'model_load_phase', 'phase': 'Preparing offloaded weight storage'}), flush=True)
        self.offload_layers = (list(model.token_refiner.refiner_blocks) if offload_refiner and not cache_refined_text else []) + list(model.transformer_blocks)[resident_blocks:]
        if stream_weights and self.stream_weight_source is None:
            from .streamed_weights import SafetensorLayers
            prefixes = ([f'token_refiner.refiner_blocks.{index}.' for index in range(len(model.token_refiner.refiner_blocks))]
                        if offload_refiner and not cache_refined_text else [])
            paths = [weight_file('root.safetensors')] if prefixes else []
            prefixes += [f'transformer_blocks.{index}.' for index in range(resident_blocks, len(model.transformer_blocks))]
            paths += [weight_file(f'blocks/{index:02d}.safetensors') for index in range(resident_blocks, len(model.transformer_blocks))]
            if not adaln_cache:
                paths += [weight_file(f'adaln/{index:02d}.safetensors') for index in range(resident_blocks, len(model.transformer_blocks))]
            self.stream_weight_source = SafetensorLayers(paths + lora_paths, prefixes, host_views=True,
                                                         host_view_reserve=self.host_view_reserve_bytes, beside_compute=True)
        self.host_preload_seconds = 0.
        self.pinned_model_bytes = prepared_pins['logical']
        self.pinned_host_allocated_bytes = 0
        pin_seconds = prepared_pins['seconds']
        pin_order = 'sequential'
        if pin_host_weights or pin_host_gb:
            host_headroom = self.weight_cache_headroom_bytes
            if not incremental_pinning:
                from .work_progress import WorkProgress
                pin_state = {}
                def pin_report(pinned, required):
                    # Bytes already copied into locked host memory; a stopped load gives the card back here too.
                    if should_stop is not None and should_stop():
                        raise engine_preload.LoadCancelled('The video model load was stopped for a request that needs the card')
                    if 'report' not in pin_state:
                        pin_state['report'] = WorkProgress('load', 'weight_pin', max(1, required), 'bytes')
                    pin_state['report'].update(pinned)
                pin_start = time.perf_counter()
                pin_layers = self.offload_layers
                if stream_weights and attention_cpu_outputs and cache_refined_text and not windows():
                    pin_layers = [self.offload_layers[index] for index in self._pin_order(len(self.offload_layers), True)]
                    pin_order = 'interleaved'
                self.pinned_model_bytes = self.device_backend.pin_layer_weights(pin_layers, max_bytes=lock_bytes if pin_host_gb else None,
                                                           headroom_bytes=host_headroom,
                                                           nonlocal_reserve_bytes=self.nonlocal_reserve_bytes,
                                                           commit_reserve_bytes=self.gpu_commit_reserve(),
                                                           progress=pin_report, limits=pin_limits,
                                                           source=self._pin_source(online_lora), ahead=pins_ahead)
                pin_seconds = time.perf_counter() - pin_start
                if pins_ahead is not None:
                    pins_ahead.close()
                    del self.pins_ahead
            self.pinned_host_allocated_bytes = self.device_backend.host_memory_stats()['allocated_bytes.current']
            print(json.dumps({'event': 'host_weights_pinned', 'seconds': pin_seconds,
                              'logical_bytes': self.pinned_model_bytes,
                              'working_headroom_bytes': host_headroom,
                              'nonlocal_reserve_bytes': self.nonlocal_reserve_bytes,
                              'gpu_commit_reserve_bytes': self.gpu_commit_reserve(),
                              'pin_order': pin_order,
                              'host_allocator_bytes': self.pinned_host_allocated_bytes}), flush=True)
        weight_places.kept.hold()
        if preload_host:
            preload_start = time.perf_counter()
            buffer = bytearray(8 * 1024 * 1024)
            from .work_progress import WorkProgress
            read_files = [place for group in manifest['groups'] if not (group['group'].startswith('adaln/') and adaln_cache)
                          for place in ([self.cache / group['file']] if group['file'].startswith(model_folder.OWN)
                                        else weight_places.of(group['file']))]
            read_report = WorkProgress('load', 'weight_read', max(1, sum(path.stat().st_size for path in read_files)), 'bytes')
            bytes_read = 0
            for path in read_files:
                with path.open('rb', buffering=0) as stream:
                    while count := stream.readinto(buffer):
                        bytes_read += count
                        read_report.update(bytes_read)
            del buffer
            self.host_preload_seconds = time.perf_counter() - preload_start
            print(json.dumps({'event': 'host_weights_read', 'seconds': self.host_preload_seconds}), flush=True)
        self.device_backend.synchronize()
        self.device_backend.empty_cache()
        self.load_seconds = time.perf_counter() - started
        self.load_breakdown = {'adaln_prepare_seconds': adaln_prepare_seconds, 'pin_weights_seconds': pin_seconds,
                               'block_bind_seconds': block_bind_seconds,
                               'resident_upload_submit_seconds': upload_submit_seconds,
                               'resident_upload_overlaps_block_preparation': True,
                               'weight_cache_headroom_bytes': self.weight_cache_headroom_bytes,
                               'nonlocal_reserve_bytes': self.nonlocal_reserve_bytes,
                               'host_view_reserve_bytes': self.host_view_reserve_bytes,
                               'weight_cache_pin_order': pin_order,
                               'host_pinning_during_load': incremental_pinning,
                               'pin_ahead_seconds': pins_ahead.seconds if pins_ahead is not None else None,
                               'pin_ahead_stopped': pins_ahead.reason if pins_ahead is not None else None,
                               'host_pin_limit': pin_limits[0] if pin_limits else None,
                               'host_views_adopted_during_load': prepared_pins['views'],
                               'streamed_blocks_unread_during_load': prepared_pins['unread'],
                               'streamed_bytes_unread_during_load': prepared_pins['unread_bytes'],
                               'host_preload_seconds': self.host_preload_seconds,
                               'remaining_load_seconds': self.load_seconds - adaln_prepare_seconds - pin_seconds - self.host_preload_seconds,
                               'scope': 'Host wall time within model load; AdaLN includes table reads or computation and writes.'}
        if table_cache is not None and table_cache.placeholders:
            self.table_placeholders.add(table_cache.root.name)
        self.config = {'device_backend': self.device_backend.capabilities.name, 'task': task, 'attention': attention, 'prefetch': prefetch, 'adaln_cache': adaln_cache,
                       **table_settings(table_cache, adaln_cache),
                       'precision': precision, 'fp8_linears': len(manifest.get('linears', {})),
                       'linear_compute': linear_compute,
                       'online_lora': online_lora.get('summary'),
                       'fp8_gemm': actual_fp8_gemm,
                       'fp8_scale_granularity': manifest.get('scale_granularity'),
                       'fp8_ff_recompute': fp8_ff_recompute,
                       'resident_blocks': resident_blocks, 'resident_weight_bytes': self.resident_weight_bytes,
                       'stream_weights': stream_weights,
                       'cache_refined_text': cache_refined_text,
                       'pin_host_gb': pin_host_gb,
                       'inference_kernels': inference_kernels, 'query_chunk': query_chunk,
                       'window_batch': window_batch,
                       'ff_chunk': ff_chunk, 'head_chunk': head_chunk, 'head_parallelism': head_parallelism,
                       'offload_refiner': offload_refiner,
                       'attention_cpu_outputs': attention_cpu_outputs,
                       'grouped_attention_outputs': grouped_attention_outputs,
                       'preload_host': preload_host,
                       'pin_host_weights': pin_host_weights,
                       'pinned_model_bytes': self.pinned_model_bytes,
                       'pinned_host_allocated_bytes': self.pinned_host_allocated_bytes,
                       'allocator_config': os.environ.get('PYTORCH_ALLOC_CONF', os.environ.get('PYTORCH_CUDA_ALLOC_CONF', 'default')),
                       'adaln_disk_cache': adaln_disk_cache, 'adaln_table_cache_hits': table_cache_hits,
                       'projection_chunk': projection_chunk,
                       'reuse_block_outputs': bool(projection_chunk and inference_kernels),
                       'residual_offload': residual_offload,
                       'window_varlen': window_varlen,
                       'varlen_smooth_k': varlen_smooth_k if window_varlen else None,
                       'steps': steps, 'source_id': manifest['source_id']}
        if self.model_kind != base_model.HYBRID:
            self.config['model'] = dict(self.model_kind)    # Its times say nothing about the hybrid model's.
        if step_cache is not None:
            self.config['step_cache'] = step_cache
        if shifts is not None:
            self.config['shifts'] = list(shifts)
        if weight_delta is not None:
            self.config['weight_delta'] = dict(weight_delta)
        if renoise:
            self.config['renoise'] = renoise
        if step_rule is not None:
            self.config['step_rule'] = step_rule
        if step_points is not None:
            self.config['step_points'] = list(step_points)
        if sparse_asked is not None:
            self.config['sparse_attention'] = sparse_asked
        if fast_tier is not None:
            self.config.update(fast_tier=fast_tier, adaln_mode='fast-tier-adapter', fast_replaced_matrices=fast_replaced,
                               **(dict(fast_matrices_on_disk=len(fast.streamed)) if fast.streamed else {}))
        if self.adaln_task != self.task:
            self.config['adaln_task'] = self.adaln_task

    def gpu_commit_reserve(self):
        """Allocator room this request may still reserve, which WDDM will charge to commit."""
        from .system import windows
        if self.gpu_allocation_bytes is None or not windows():
            return 0
        return max(0, self.gpu_allocation_bytes - torch.cuda.memory_reserved())

    def rebind(self, cache, resident_blocks=None, pin_host_gb=None):
        """Take the LoRAs of another prepared folder of the same model, and keep another number of blocks on the card.
        `pin_host_gb`: what may be locked in host memory from now on.

        Raises when it cannot: the caller loads a new engine (engine_rebind.rebind)."""
        from .engine_rebind import rebind
        return rebind(self, cache, resident_blocks, pin_host_gb)

    def set_weight_delta(self, settings):
        """Take another acceleration LoRA, or none, without loading the model again (engine_rebind.change_weights)."""
        from .engine_rebind import change_weights
        return change_weights(self, settings)

    @torch.no_grad()
    def set_sampling(self, steps, step_cache=None, shifts=None, task=None, adaln_task=None, renoise=None, step_points=None, step_rule=None):
        """Sample the next video with another step count, step cache or time shifts, or for another task (with a first frame,
        with references); the model weights stay where they are.

        Only the sampling table (a few MB per step) is read again. The new table is complete in host memory before
        the first block changes. Raises when this engine cannot take the change: the caller loads a new one."""
        from .step_cache import requested
        requested(step_cache)
        if self.closed or self.parked or self.config.get('fast_tier') is not None:
            raise RuntimeError('This engine keeps the sampling settings it was loaded with')
        from .step_grid import points
        settings, asked, grid = {}, base_model.shifts(self.model_kind, shifts), points(step_points, steps)
        if task is None:        # both stay: a part that goes on from another video has the table of its own clock
            task, adaln_task = self.task, self.adaln_task
        table_task = modulation_task(task, adaln_task)
        if (steps != self.config.get('steps') or asked != self.shifts or grid != self.raw_grid or table_task != self.adaln_task) and self.cursor is not None:
            manifest = json.loads((self.cache / 'manifest.json').read_text(encoding='utf-8'))
            cursor = ScheduleCursor(schedule_timesteps(steps, task=table_task, points=grid, **asked), self.cursor.rows)
            from .weight_delta import tables_manifest
            table_cache = TableCache(self.model_folder, manifest['source_id'], steps, task=table_task,
                                     manifest=tables_manifest(manifest, self.config.get('weight_delta')),
                                     timesteps=cursor.timesteps, channels=self.transformer.config.hidden_size,
                                     device='cpu', fetch=self.fetch_tables)
            blocks, tables = self.transformer.transformer_blocks, []
            for index in range(len(blocks)):
                table = table_cache.load(index, steps)
                if table is None:
                    raise LookupError('No stored sampling table for this step count; loading the model makes it')
                tables.append(StepModulation(table, cursor))
            # Until every block has the new table the engine has no valid step count: one stopped in between
            # is changed again in full before it serves a video.
            self.config['steps'] = None
            for block, table in zip(blocks, tables):
                block.adaln_proj = table
            self.schedule_hook.remove()
            self.cursor = cursor
            self.schedule_hook = self.transformer.register_forward_pre_hook(cursor.before, with_kwargs=True)
            if table_cache.placeholders:
                self.table_placeholders.add(table_cache.root.name)
            settings = dict(table_settings(table_cache), adaln_table_cache_hits=len(blocks))
        if task != self.task:
            self.refined_text_memo = {}
        self.steps, self.shifts, self.raw_grid, self.task, self.adaln_task = steps, asked, grid, task, table_task
        self.renoise, self.step_rule = renoising_passes(renoise), step_rule
        self.config.update(settings, steps=steps, task=task)
        for name in ('step_cache', 'shifts', 'adaln_task', 'renoise', 'step_points', 'step_rule'):
            self.config.pop(name, None)
        if table_task != task:
            self.config['adaln_task'] = table_task
        if shifts is not None:
            self.config['shifts'] = list(shifts)
        if step_cache is not None:
            self.config['step_cache'] = step_cache
        if renoise:
            self.config['renoise'] = renoise
        if step_rule is not None:
            self.config['step_rule'] = step_rule
        if step_points is not None:
            self.config['step_points'] = list(step_points)

    def set_canvas(self, canvas):
        """Make the next video in another size or length, or with other references; the model weights stay where they are.

        Loading only sets aside host memory by the size. Raises when a larger video needs more of it than the weights locked
        at load left: the caller loads a new engine, which locks fewer."""
        if self.closed:
            raise RuntimeError('Engine is closed')
        if self.config.get('fast_tier') is not None:
            # Built for its size, length and references. Only the prompt may have another length.
            held = self.canvas or {}
            if any(held.get(name) != canvas.get(name) for name in {*held, *canvas} - {'reference_text_tokens'}):
                raise RuntimeError('This engine keeps the size it was loaded with')
            self.canvas = dict(canvas)
            return
        chosen = dict(cpu_outputs=self.config['attention_cpu_outputs'], residual_offload=self.config['residual_offload'])
        room = weight_headroom(canvas, streamed=self.config['stream_weights'], **chosen)
        locked, views = pass_reserves(canvas, self.transformer.config, **chosen)
        if self.pinned_host_allocated_bytes:
            if room > self.weight_cache_headroom_bytes or locked > self.nonlocal_reserve_bytes:
                raise MemoryError('The locked weights leave too little host memory for a video of this size')
            # What a longer video needs stays set aside while weights are locked: the next one that long is made here too.
            room, locked = self.weight_cache_headroom_bytes, self.nonlocal_reserve_bytes
        source = self.stream_weight_source
        if source is not None:
            if views > self.host_view_reserve_bytes:
                source.release_host_views()     # Read again as they are used, up to the room this size leaves.
            source.host_view_reserve = views
        self.weight_cache_headroom_bytes, self.nonlocal_reserve_bytes, self.host_view_reserve_bytes = room, locked, views
        self.canvas = dict(canvas)
        self.refined_text_memo_capacity = refined_text_memo_capacity(self.canvas)

    @torch.no_grad()
    def sample(self, *args, compute_options=None, **kwargs):
        from .interval_heads import sampling as heads_of_steps
        from .pass_configuration import configuration
        from .refine_schedule import modulation
        from .step_grid import renoising, using
        if vars(self).get('fast') is not None:
            from .geometry import geometry
            canvas = geometry(kwargs.get('width', args[3] if len(args) > 3 else 1344),
                              kwargs.get('height', args[4] if len(args) > 4 else 768),
                              frames=kwargs.get('frames', args[2] if len(args) > 2 else 243))
            # The token grid of the video rows the pixel head reads: latent frames, height and width / 32.
            self.fast.features.begin((canvas['latent_frames'], canvas['height'] // 32, canvas['width'] // 32))
        second = kwargs.get('refine_steps') is not None or kwargs.get('refine_schedule') is not None
        seed = kwargs.get('seed', args[1] if len(args) > 1 else 0) if self.renoise and not (second and self.renoise == 'first') else None
        # A second pass has a schedule of its own, or the last levels of the first pass's.
        grid = None if kwargs.get('refine_schedule') is not None and vars(self).get('fast') is None else self.raw_grid
        with using(grid), renoising(seed), heads_of_steps(self, kwargs.get('refine_schedule')) as headed, \
                configuration(self, compute_options), modulation(self, kwargs.get('refine_schedule')) as prepared:
            if self.step_rule is None:
                result = self._sample(*args, **kwargs)
            else:
                from .step_rule_plugin import sampling
                with sampling(self.step_rule, kwargs.get('refine_steps') or self.steps, kwargs.get('seed', args[1] if len(args) > 1 else 0)) as rule:
                    result = self._sample(*args, **kwargs)
                result[2]['step_rule'] = rule.stats()
            if headed is not None:
                result[2]['interval_heads'] = headed
            if prepared is not None:
                result[2]['refinement_schedule_preparation'] = prepared
            return result

    @torch.no_grad()
    def _sample(self, conditioning, seed, frames=243, width=1344, height=768, *, final_step_callback=None,
               step_callback=None, sampling_complete_callback=None, initial_latents=None, refine_steps=None, refine_schedule=None,
               allow_smaller_canvas=False, progress_offset=0, progress_total=None,
               pass_cache_budget_bytes=None, gpu_reserve_bytes=0, pass_resident_blocks=None,
               budget_refresh=None, continuation=None, refine_resume=None, refine_checkpoint=None,
               video_mask=None, step_state=None):
        from src.inference.render import load_prompt, generate_latents
        from .geometry import geometry, sampler_for_canvas
        from . import frame_preview
        refining = initial_latents is not None
        if video_mask is not None and (continuation is not None or refining):
            raise ValueError('Redrawing part of a clip cannot be combined with a continuation or a refinement')
        from . import video_state
        prepared = video_mask is not None and 'signal' in video_mask    # a state somebody else made
        if video_mask is not None and tuple(video_mask['original'].shape[1:3] if prepared else
                                            video_mask['video'].shape[-2:]) != (height // 16, width // 16):
            raise ValueError('The clip to redraw does not match the sampled picture size')
        if continuation is not None:
            from .continuation import validate_route
            # Audio references are admitted below, after inspecting the encoded modalities.
            if continuation.get('video_only'):
                validate_route(task=self.task, anchor=bool(continuation.get('anchor')), original_audio=True)
            elif self.task not in ('ref2va_audio', 'ref2va_av'):
                validate_route(task=self.task, anchor=bool(continuation.get('anchor')))
            if tuple(continuation['video'].shape[-2:]) != (height // 16, width // 16):
                from .continuation import SIZE_MISMATCH
                raise ValueError(SIZE_MISMATCH)
        if refining != (refine_steps is not None):
            raise ValueError('Refinement requires both initial latents and a tail step count')
        if refining:
            from .refine import generate_latents, validate_tail
            if refine_schedule is None:
                validate_tail(self.steps, refine_steps)
        resumed = 0
        if refine_resume is not None or refine_checkpoint is not None:
            if not refining:
                raise ValueError('Only a refinement saves or resumes its steps this way')
            if refine_resume is not None:
                resumed = refine_resume['step']
                if type(resumed) is not int or not 0 < resumed < refine_steps:
                    raise ValueError('A resumed refinement must continue after a completed, non-final step')
        # A plain first pass saves each completed step, and continues after the last one a stopped
        # attempt saved (step_resume). The other passes keep state a saved step does not hold.
        from .step_cache import plan as step_cache_plan
        step_cache_kind = None if video_state.changes_steps(video_mask) else self.config.get('step_cache')
        cache_plan = None if refining else step_cache_plan(step_cache_kind, self.steps)
        # Text, or a first and/or last picture: those keyframe rows are pinned and never stepped. The reference
        # sampler's reference rows come first and are never stepped either; nor is a continuation's kept original sound.
        # The fastest mode keeps features of its last step only, so its earlier steps can be saved like any other's.
        kept_sound = continuation is not None and bool(continuation.get('video_only'))
        first_steps = (step_state is not None and not refining
                       and (self.task.startswith('ref2va') or not kept_sound and self.task in ('t2va', 'i2va', 'l2va', 'fl2va'))
                       and (cache_plan is None or cache_plan[0] == 'easycache-av' or cache_plan[2] == 'plugin'))
        if first_steps:
            step_state.with_cache = None if cache_plan is None else (cache_plan[0], cache_plan[1], self.steps)
            step_state.fixed_audio = kept_sound
        if first_steps and step_state.load() is not None:
            resumed = step_state.start
            if vars(self).get('fast') is not None:
                self.fast.features.continued(resumed)
        active_steps = (refine_steps if refining else self.steps) - resumed
        if resumed and progress_total is None:
            # The only pass of its video: it counts all of its steps, those made before too.
            progress_total = progress_offset + resumed + active_steps
        progress_offset += resumed
        canvas = geometry(width, height, frames=frames)
        if self.canvas is not None and any(canvas[key] != self.canvas[key] for key in ('width', 'height', 'frames')):
            smaller = (allow_smaller_canvas and not refining and frames == self.canvas['frames']
                       and width <= self.canvas['width'] and height <= self.canvas['height'])
            if not smaller:
                raise ValueError('This engine was loaded for a different request geometry; reload its memory placement')
        if self.canvas is not None:
            for name in ('reference_video_tokens', 'reference_audio_tokens', 'reference_text_tokens'):
                if name in self.canvas:
                    canvas[name] = self.canvas[name]
        frames = canvas['frames']
        if self.task.startswith('ref2va') and not refining:
            from .reference_sampler import generate_latents
        generate_latents = sampler_for_canvas(generate_latents, width, height,
                                              **({'scheduler': step_state.scheduler} if first_steps else {}))
        if refining:
            from functools import partial
            generate_latents = partial(generate_latents, initial_latents=initial_latents, refine_steps=refine_steps, refine_schedule=refine_schedule,
                                       **({'resume': refine_resume} if refine_resume is not None else {}),
                                       **({'step_checkpoint': refine_checkpoint} if refine_checkpoint is not None else {}))
        if self.closed:
            raise RuntimeError('Engine is closed')
        from .sampling_progress import SamplingProgress
        progress = SamplingProgress(active_steps, len(self.transformer.transformer_blocks),
                                    offset=progress_offset, total=progress_total)
        progress.start()
        continuation_offset = continuation_audio_offset = 0
        continuation_made = None
        early_receipt = None
        keyframes_from = None   # a smaller first pass: whether its keyframes were encoded from the pictures
        condition_schedule = None
        sampling_kwargs = {}
        if self.shifts != base_model.shifts(base_model.HYBRID):
            sampling_kwargs.update(self.shifts)
        if self.task == 't2va' and (self.canvas or {}).get('early_reference'):
            # A zero-step proxy may leave an ordinary text-only request. Keep
            # that sampler and its exact RNG path, but still report the cutoff.
            early_receipt = dict(self.canvas['early_reference'], steps=[dict(step=i,
                condition='base', condition_start_step=0, reference_video_rows=0, reference_audio_rows=0,
                text_rows=self.canvas['early_reference']['conditions'][0]['text_tokens']) for i in range(resumed, resumed + active_steps)])
        if self.task.startswith('ref2va'):
            from .media_conditioning import describe
            value = torch.load(conditioning, map_location='cpu', weights_only=True)
            info = describe(value, width, height, frames)
            given = value.get('references')
            if info['task'] != self.task:
                raise ValueError('Reference modalities changed the precomputed schedule')
            if 'early_reference' in info:
                from .media_conditioning import condition_at
                early_receipt = dict(info['early_reference'], steps=[])
                if value['early_reference']['conditions']:
                    sampling_kwargs['timestep_task'] = self.task
                if refining:
                    value = condition_at(value)
                    row = info['early_reference']['conditions'][-1]
                    early_receipt['steps'] = [dict(step=i, condition='base', condition_start_step=row['start_step'],
                        reference_video_rows=row['reference_video_tokens'], reference_audio_rows=row['reference_audio_tokens'],
                        text_rows=row['text_tokens']) for i in range(resumed, resumed + active_steps)]
                else:
                    condition_schedule = [dict(stage) for stage in value['early_reference']['conditions']]
                    sampling_kwargs.update(condition_schedule=condition_schedule, condition_trace=early_receipt['steps'])
            conditions = value.get('references') or None
            if continuation is not None:
                from .continuation import UNSUPPORTED_MEDIA, check_encoded
                from .fixed_track import split
                # A clip used as is fills the part's own sound; only the other rows are references.
                references, fixed = split(conditions or [], frames, self.device_backend.device)
                if (fixed is None) == bool(continuation.get('video_only')):
                    raise ValueError(UNSUPPORTED_MEDIA)
                del fixed
                # By what the pass was given: the second pass may have none of it left.
                check_encoded(given or references, bool(continuation.get('anchor')))
                # Ref2VA packs independent-size references before generated
                # video rows in both passes. Their latents do not need the
                # keyframe resize used by first/last-frame conditioning.
                continuation_offset = info['reference_video_tokens']
                continuation_audio_offset = info['reference_audio_tokens']
                if 'early_reference' in info:
                    # Some of them leave after their steps, and the second pass begins without them.
                    continuation_made = (canvas['latent_frames'] * (width // 32) * (height // 32), 2 * round(frames / 24 * 40))
            prompt, tags = value['prompt_embeds'].to(self.device_backend.device, torch.bfloat16), value['text_token_tags']
        else:
            prompt, tags, conditions = load_prompt(str(conditioning), self.device_backend.device)
            if continuation is not None and conditions:
                from .continuation import UNSUPPORTED_MEDIA
                raise ValueError(UNSUPPORTED_MEDIA)
            from .keyframes import validate_conditioning
            source_canvas = self.canvas if allow_smaller_canvas and self.canvas is not None else canvas
            validate_conditioning(prompt, tags, conditions, self.task,
                                  source_canvas['width'], source_canvas['height'])
            if conditions and (width, height) != (source_canvas['width'], source_canvas['height']):
                from .keyframes import first_pass_conditions, used_pictures
                encoded = torch.load(str(conditioning), map_location='cpu', weights_only=True).get('first_pass_latents')
                keyframes_from = 'pictures' if used_pictures(encoded, conditions, canvas) else 'resized encoding'
                conditions = first_pass_conditions(conditions, source_canvas, canvas, encoded)
                validate_conditioning(prompt, tags, conditions, self.task, width, height)
            if conditions:
                canvas['reference_video_tokens'] = len(conditions[0]) * (width // 32) * (height // 32)
            from .mid_keyframes import install_for
            install_for(conditions)
        if self.cursor is not None:
            self.cursor.reset((self.steps - refine_steps if refining and refine_schedule is None else 0) + resumed)
        # DecoderReadAhead is CPU/file-cache only, so start it while the last
        # two denoising steps are still running. Starting at the final step
        # left slow SSDs with too little overlap to hide a cold VAE load;
        # beginning earlier is still bounded by DecoderReadAhead's live RAM
        # check and never allocates CUDA or pinned memory. Keep the trigger
        # timing in the sample receipt: it lets the report distinguish a
        # reader that had enough sampling time to finish from one that was
        # merely started before decode. The one-step case keeps the immediate
        # callback below.
        prefetch_step = max(1, active_steps - 2)
        prefetch_timing = dict(trigger_step=None, steps_remaining=None,
                               estimated_remaining_seconds=None,
                               trigger_elapsed_seconds=None,
                               drive_reads_last_step=None, drive_layers=None)
        # Layers the step just completed read from the weight files, and
        # offloaded layers that still depend on those files; both unknown
        # until this pass completes a step. Sampling leaves the drive to the
        # reader only when both are zero: a layer served by a cached device
        # copy goes back to its file once that copy is released.
        self.step_drive_reads = self.drive_layers = None
        self.drive_idle = False
        drive_reads = [0]

        def trigger_prefetch():
            if final_step_callback is None or prefetch_timing['trigger_step'] is not None:
                return
            completed = len(step_seconds)
            durations = list(step_seconds)
            average = (sum(durations) / len(durations)) if durations else None
            remaining = max(0, active_steps - completed)
            prefetch_timing.update(
                trigger_step=completed,
                steps_remaining=remaining,
                estimated_remaining_seconds=(average * remaining
                                             if average is not None else None),
                trigger_elapsed_seconds=time.perf_counter() - started,
                drive_reads_last_step=self.step_drive_reads, drive_layers=self.drive_layers)
            final_step_callback()

        class StepTimes(list):
            def append(self, value):
                # Before anything of this step is kept.
                finite.step_done()
                if prefix is not None:
                    prefix.restore_video()
                super().append(value)
                if first_steps:
                    step_state.completed(value)
                if watch is not None:
                    watch.step_done(pass_cache)
                count = getattr(offloader, 'drive_reads', None)
                total = count() if count is not None else None
                if total is None:
                    owner.step_drive_reads = None
                else:
                    owner.step_drive_reads, drive_reads[0] = total - drive_reads[0], total
                cached = offloader.cached_bytes() if budget_refresh is not None else 0
                peak = owner.device_backend.max_memory_reserved()
                if budget_refresh is None and pass_cache.get('admitted_bytes'):
                    # Blocks kept because there was room are not what the next video needs: it would let go of its
                    # idle decoders for them. The two figures say which part of this pass's peak they were.
                    pass_cache['peak_cache_bytes'] = max(pass_cache.get('peak_cache_bytes', 0), offloader.cached_bytes())
                if budget_refresh is not None:
                    # Cache tensors are idle here; no forward hook or transfer
                    # owns them. Drop optional residency before lowering a cap.
                    # CUDA's peak is cumulative across this pass. Remember the
                    # largest cache too, so releasing a cache does not turn its
                    # historical peak into fictional activation workspace.
                    cache_peak = max(pass_cache.get('peak_cache_bytes', 0), cached)
                    pass_cache['peak_cache_bytes'] = cache_peak
                    planned = getattr(owner, 'planned_layers', None)
                    # With every planned block on the card, also where some were not in the step that was measured.
                    base_peak = max(pass_cache.get('workspace_peak_bytes', 0),
                                    peak - cache_peak + (0 if planned is None else planned.missing_at(peak)))
                    pass_cache['workspace_peak_bytes'] = base_peak
                    if planned is not None:
                        base_peak -= planned.saved()

                        def fewer(limit):
                            given = planned.give_back(base_peak - limit + 512 * 2**20)
                            return base_peak - (given or 0)
                    live_budget = budget_refresh('sample', lambda limit: offloader.cache_between_steps(
                        min(cached, max(0, limit - base_peak - 512 * 2**20)), allow_growth=False),
                        workspace=base_peak, **({} if planned is None else dict(fewer=fewer)))
                    if planned is not None:
                        base_peak = pass_cache['workspace_peak_bytes'] - planned.saved()
                    if watch is not None and type(live_budget) is int:
                        # After the refresh: a cut since the last layer's read
                        # is in `live_budget`. The planned group's workspace
                        # replaces the narrower one's, and the cache this pass
                        # grew beside the narrower group gives back what that
                        # workspace needs.
                        wide = watch.restore_if_room(live_budget)
                        if wide is not None:
                            base_peak = max(base_peak, wide)
                            pass_cache['workspace_peak_bytes'] = base_peak + (0 if planned is None else planned.saved())
                            offloader.cache_between_steps(
                                min(offloader.cached_bytes(), max(0, live_budget - base_peak - 512 * 2**20)),
                                allow_growth=False)
                    if len(self) < active_steps:
                        from .two_pass import pass_cache_allowance
                        from .system import system_memory
                        cached = offloader.cached_bytes()
                        free, _ = owner.device_backend.memory_info()
                        commit = system_memory().get('commit_available_bytes')
                        from .two_pass import reusable_cache_bytes
                        held = reusable_cache_bytes(cached, owner.device_backend.memory_reserved(), base_peak)
                        # Other applications' memory counts once the device is
                        # full: growing into it made Windows cut this process's
                        # budget below its own workspace. Unread: no extra bound.
                        room = getattr(budget_refresh, 'device_headroom', None)
                        headroom = room() if callable(room) else None
                        if type(headroom) is not int:
                            headroom = None
                        # The budget read here is the one of a nearly empty card.
                        # What the last steps ran under bounds the cache too.
                        lowest = getattr(watch, 'room', lambda: None)()
                        cache_budget = (max(0, min(live_budget, lowest - gpu_reserve_bytes))
                                        if type(lowest) is int and type(live_budget) is int else live_budget)
                        allowance = pass_cache_allowance(cache_budget, base_peak, free + held,
                            gpu_reserve_bytes, None if commit is None else commit + held,
                            device_free=None if headroom is None else headroom + held)
                        if planned is not None and planned.off and allowance > 0:
                            # Those planned to be there come first, then what is kept because there is room.
                            allowance = max(0, allowance - planned.come_back(allowance))
                        pass_cache.update(gpu_budget_bytes=live_budget, measured_peak_reserved_bytes=peak,
                            live_free_bytes=free, commit_available_bytes=commit, admitted_bytes=allowance,
                            device_headroom_bytes=headroom)
                        # New planes fill during the next step and only save a
                        # transfer on a subsequent step. The two-step refine
                        # pass therefore cannot benefit from a late fill.
                        offloader.cache_between_steps(allowance, allow_growth=len(self) + 1 < active_steps)
                    if planned is not None:
                        planned.step_begins()
                elif (len(self) == 1 and pass_cache_budget_bytes is not None and allow_smaller_canvas
                        and owner.canvas is not None and canvas['video_tokens'] < owner.canvas['video_tokens']):
                    from .two_pass import pass_cache_allowance
                    from .system import system_memory
                    free, _ = owner.device_backend.memory_info()
                    peak = owner.device_backend.max_memory_reserved()
                    commit = system_memory().get('commit_available_bytes')
                    allowance = pass_cache_allowance(pass_cache_budget_bytes, peak, free, gpu_reserve_bytes, commit)
                    pass_cache.update(measured_peak_reserved_bytes=peak, live_free_bytes=free,
                                      commit_available_bytes=commit, admitted_bytes=allowance,
                                      workspace_peak_bytes=peak)
                    # What this step left free counts, not the number of blocks planned for this size beforehand: that
                    # estimate is for loading, and kept five where thirteen fit. A retry keeps none (no budget is given).
                    # Windows does not say here what other programs take later, so nothing beyond the plan is kept there.
                    target = (max(0, pass_resident_blocks - owner.config['resident_blocks'])
                              if os.name == 'nt' and pass_resident_blocks is not None else None)
                    offloader.cache_between_steps(allowance, max_layers=target, allow_growth=len(self) + 1 < active_steps)
                elif offloader is not None and pass_cache.get('admitted_bytes') and len(self) < active_steps:
                    # Another program took device memory meanwhile: give back as much of the kept blocks.
                    short = gpu_reserve_bytes - owner.device_backend.memory_info()[0]
                    if short > 0 and (cached := offloader.cached_bytes()):
                        pass_cache['returned_bytes'] = pass_cache.get('returned_bytes', 0) + min(short, cached)
                        offloader.cache_between_steps(max(0, cached - short), allow_growth=False)
                        from .gpu_memory import empty_cache
                        empty_cache()
                if owner.config.get('residual_offload'):
                    residual_steps.append(dict(owner.transformer._freevideo_residual_stats))
                if progressive:
                    # Layers whose planes the background took become pinned here, at an idle boundary.
                    progressive[0].at_boundary(value, active_steps - len(self))
                if len(self) < active_steps:
                    from .host_give import between_steps
                    between_steps(owner, offloader)
                # After the cache changes above: what the remaining steps need.
                waiting = getattr(offloader, 'drive_layers', None)
                owner.drive_layers = waiting() if waiting is not None else None
                owner.drive_idle = owner.step_drive_reads == 0 and owner.drive_layers == 0
                # A step the step cache reused is several times faster than a computed one: the event says so
                # (the memory fallback's paging guard takes its reference from computed steps only).
                hits = getattr(getattr(owner.transformer, '_freevideo_step_cache', None), 'hits', None)
                progress.complete(value, reused=isinstance(hits, list) and bool(hits)
                                  and hits[-1] == owner.transformer._freevideo_step_cache.step)
                if step_callback is not None:
                    step_callback(value)
                if len(self) < active_steps:
                    # The Performance slider: threads, priority and the pause it asks, from this step on.
                    from .performance import step_boundary
                    step_boundary(value, stop=getattr(owner, 'should_stop', None))
                if active_steps > 1 and len(self) == prefetch_step:
                    trigger_prefetch()
                elif active_steps > 1 and 1 < len(self) < prefetch_step and owner.drive_idle:
                    # A drive too slow to read the decoder in the last two steps
                    # starts sooner. The first step carries compilation, so the
                    # remaining time comes from the steps after it.
                    due = getattr(final_step_callback, 'due', None)
                    if due is not None and prefetch_timing['trigger_step'] is None:
                        steady = list(self)[1:]
                        if due(sum(steady) / len(steady) * (active_steps - len(self))):
                            trigger_prefetch()

        owner = self
        step_seconds = StepTimes()
        # A progressive.Residency while one takes memory in the background during this pass.
        progressive = []
        pass_cache = dict(gpu_budget_bytes=pass_cache_budget_bytes, admitted_bytes=0,
                          requested_resident_blocks=pass_resident_blocks)
        residual_steps = []
        from .activation_staging import refusals_mark, refusals_since
        refusals_before = refusals_mark()
        attention_before = dict(self.attention.backend_calls) if self.attention is not None else None
        sparse = getattr(self.attention, 'sparse', None)
        if sparse is not None:
            sparse.restart((refine_resume or {}).get('step', 0))
        gemm_before = None
        if self.config.get('fp8_gemm'):
            from .fp8_gemm import execution_counts
            gemm_before = execution_counts()
        parallel_before = {name: getattr(self.attention, name, 0)
                           for name in ('parallel_head_calls', 'parallel_head_warmups')}
        self.device_backend.reset_peak_memory_stats()
        self.device_backend.synchronize()
        started = time.perf_counter()
        refinement = None
        checkpoint_seconds = 0.
        # A budget cut inside a step (Windows): see step_pressure. The watch is
        # the innermost context, so a narrowed group is put back before the
        # offloader and the progress hooks leave.
        from contextlib import nullcontext
        from .continuation import sampling
        from .video_mask import sampling as mask_sampling
        planned, watch = self.config, None
        source = getattr(budget_refresh, 'pressure', None)
        if source is not None:
            from .step_pressure import LayerWatch
            trial = getattr(source, 'trial', None)
            if type(trial) is not dict or (refining or trial['frames'] != canvas.get('frames') or trial['video_tokens'] != canvas.get('video_tokens')):
                trial = None        # another pass than the one it was planned for
            watch = LayerWatch(self, source, pass_cache=pass_cache, **({'trial': trial} if trial else {}))
            watch.steps = active_steps
            progress.pace = watch.pace
            from .resident_layers import of_engine
            self.planned_layers = of_engine(self)
        try:
            if self.cache_refined_text:
                if condition_schedule:
                    # An engine serves several requests; size the memo for this
                    # request's stage prompts plus the top-level prompt.
                    self.refined_text_memo_capacity = max(self.refined_text_memo_capacity, len(condition_schedule) + 2)
                    for stage in condition_schedule:
                        # Prepare the final subset too, even when K >= steps:
                        # refinement always uses it. Keep host refiner weights
                        # until every distinct prompt has been prepared.
                        if stage['start_step'] >= self.steps and stage is not condition_schedule[-1]:
                            continue
                        self._prepare_refined_text(stage['value']['prompt_embeds'].to(self.device_backend.device, torch.bfloat16),
                                                   release_weights=False)
                        # Share the memo's CPU storage; another device-to-host
                        # copy here would double every stage's retained text.
                        stage['refined_text'] = next(reversed(self.refined_text_memo.values()))
                if prepared:
                    video_state.refine_words(self, video_mask)
                refinement = self._prepare_refined_text(prompt)
            if active_steps == 1:
                trigger_prefetch()
            from .finite_steps import watching
            with progress.layers(self.transformer.transformer_blocks), watching(
                    self.transformer, resumed + active_steps, offset=resumed, refining=refining) as finite, \
                    self.device_backend.make_offloader(
                    self.offload_layers, prefetch=self.prefetch, weight_source=self.stream_weight_source,
                    split=True) as offloader, (
                    video_state.engine_sampling(self, video_mask, seed, canvas) if prepared else
                    mask_sampling(self.transformer, video_mask, seed, self.device_backend.device)
                    if video_mask is not None else sampling(
                    self.transformer, continuation, seed, self.device_backend.device,
                    **({'video_offset': continuation_offset} if continuation_offset else {}),
                    **({'audio_offset': continuation_audio_offset} if continuation_audio_offset else {}),
                    **({'made': continuation_made} if continuation_made else {}))) as prefix, \
                    (watch.layers(self.transformer.transformer_blocks) if watch is not None else nullcontext()), \
                    frame_preview.observing(latent_frames=canvas.get('latent_frames'), frame_h=height // 32,
                                            frame_w=width // 32, step_offset=progress_offset,
                                            total=progress_total if progress_total is not None else active_steps,
                                            seconds=canvas.get('seconds')):
                if watch is not None:
                    from .step_pressure import drive_seconds
                    watch.waited = lambda: drive_seconds(offloader)
                    if hasattr(offloader, 'give_back'):
                        watch.give_back, watch.all_given = offloader.give_back, False
                    if self.planned_layers is not None:
                        watch.give_planned, watch.all_given = self.planned_layers.give_back, False
                        if type(limit := getattr(source, 'cut', lambda: None)()) is int:
                            # The pass begins under less than it was planned for, and its first step is not measured yet.
                            self.planned_layers.fit(limit, self.config, canvas)
                        self.planned_layers.pass_begins()
                    if sparse is not None:
                        watch.kind = lambda layer: bool(sparse.wants(layer - 1))
                from .step_cache import begin_pass, end_pass
                from .progressive import Residency, target_bytes
                # Layers adopted by an earlier pass or request stay pinned (their parameters keep the planes) and count
                # against the target.
                held = getattr(self, 'progressive_adopted_bytes', 0)
                if self.offload_layers and self.stream_weight_source is not None and target_bytes() > held:
                    progressive.append(Residency(offloader, target_bytes() - held, steps=active_steps).start())
                if not refining:
                    disabled = ('residual_offload' if self.config.get('residual_offload') and self.config.get('step_cache') == 'fbcache' else
                                'streamed_forward_unavailable' if not self.config.get('projection_chunk') else None)
                    # The whole pass's length, also when it goes on after saved steps: the cache decides by it.
                    cache = begin_pass(self.transformer, self.steps, step_cache_kind,
                                       offloader=offloader if self.offload_layers else None, disabled_reason=disabled)
                    if first_steps:
                        step_state.cache = cache
                        if resumed:
                            step_state.restore_cache(self.device_backend.device)
                from .host_give import between_steps
                between_steps(self, offloader)
                try:
                    if first_steps:
                        if video_mask is not None:
                            step_state.hold = prefix
                        else:
                            step_state.prefix = prefix
                        step_state.attach(self.transformer, self.device_backend.device)
                    latents, audio = generate_latents(self.transformer, prompt, tags, frames,
                                                    self.steps, seed, self.device_backend.device, step_seconds=step_seconds,
                                                    conditions=conditions, **sampling_kwargs)
                except BaseException as error:
                    if first_steps and type(error).__name__ == 'ResumeRejected':
                        # Saved steps that could not be applied: any later attempt starts from the first step.
                        step_state.clear()
                    raise
                finally:
                    if first_steps:
                        step_state.detach()
                    step_cache = end_pass(self.transformer)
                    taken = progressive.pop().close() if progressive else None
                if prefix is not None:
                    latents, audio = prefix.finish(latents, audio)
                stats = offloader.stats()
                if taken is not None:
                    stats['progressive'] = taken
                    self.progressive_adopted_bytes = held + taken['adopted_bytes']
                    # Adopted planes stay pinned with the engine: the resident cache compares the pins it holds.
                    self.pinned_model_bytes += taken['adopted_bytes']
                    self.pinned_host_allocated_bytes += taken['adopted_bytes']
                    self.config['pinned_model_bytes'] = self.pinned_model_bytes
                    self.config['pinned_host_allocated_bytes'] = self.pinned_host_allocated_bytes
                # StepTimes.append closes over the live offloader. Retaining
                # that list subclass in a receipt also retains its pinned
                # weights through VAE loading. Reports own plain numbers only.
                # A continued pass reports every step: the saved ones' seconds belong to the attempt that ran them.
                sampled = {'sample_seconds': time.perf_counter() - started,
                           'step_seconds': list(step_state.previous_seconds if first_steps and resumed else step_seconds),
                           'offload': stats, 'residual_offload_steps': residual_steps,
                           'locked_copy_refusals': refusals_since(refusals_before),
                           'pass_cache_admission': pass_cache,
                           'compute_configuration': {key: planned.get(key) for key in
                               ('head_chunk', 'window_batch', 'ff_chunk', 'projection_chunk', 'prefetch',
                                'attention_cpu_outputs', 'grouped_attention_outputs', 'residual_offload',
                                'fp8_ff_recompute', 'resident_blocks', 'stream_weights', 'pin_host_gb')},
                           'decoder_prefetch': dict(prefetch_timing),
                           'geometry': canvas, 'conditioning_shape': list(prompt.shape),
                           'attention_backend_calls': ({key: count - attention_before[key]
                                for key, count in self.attention.backend_calls.items()} if attention_before is not None else None),
                           'fp8_kernel_calls': ({key: count - gemm_before[key]
                                for key, count in execution_counts().items()} if gemm_before is not None else None),
                           'head_execution': dict(requested_parallelism=self.config.get('head_parallelism', 1),
                               **{name: getattr(self.attention, name, 0) - count
                                  for name, count in parallel_before.items()}),
                           'text_refinement': refinement, 'step_cache': step_cache,
                           **({} if sparse is None else {'sparse_attention': sparse.record()}),
                           'torch_peak_allocated_bytes': self.device_backend.max_memory_allocated(),
                           'torch_peak_reserved_bytes': self.device_backend.max_memory_reserved()}
                if watch is not None:
                    sampled['step_pressure'] = watch.result()
                    if self.planned_layers is not None and (left := self.planned_layers.record()):
                        sampled['planned_layers'] = left
                    sampled['torch_peak_allocated_bytes'], sampled['torch_peak_reserved_bytes'] = watch.peaks(
                        sampled['torch_peak_allocated_bytes'], sampled['torch_peak_reserved_bytes'])
                if refining:
                    sampled['refinement'] = dict(base_steps=self.steps, steps=refine_steps,
                        start_index=1 if refine_schedule else self.steps - refine_steps, restart_seed=seed,
                        schedule=refine_schedule or 'original-tail', resumed_steps=resumed,
                        audio_policy='first_pass_preserved_with_audio_clock_conditioning')
                if keyframes_from is not None:
                    sampled['first_pass_keyframes'] = keyframes_from
                if early_receipt is not None:
                    sampled['early_reference'] = early_receipt
                if first_steps:
                    sampled['step_resume'] = dict(resumed_steps=resumed, saved=step_state.failed is None,
                                                  save_seconds=[round(value, 4) for value in step_state.save_seconds],
                                                  **({'mixed_grouping': True} if step_state.mixed else {}),
                                                  **({'save_error': step_state.failed} if step_state.failed else {}))
                # The final latents must be durable before exiting the weight
                # offloader: its cleanup can fail after all NFE have completed.
                if sampling_complete_callback is not None:
                    tick = time.perf_counter()
                    sampling_complete_callback(latents, audio, sampled)
                    checkpoint_seconds = time.perf_counter() - tick
        finally:
            self.transformer._freevideo_refined_text = None
            if condition_schedule and self.cache_refined_text and not self.stream_refiner_count:
                # Also release a partially prepared batch when refinement fails.
                self.transformer.token_refiner.refiner_blocks.to('meta')
                self.refiner_released = True
        self.device_backend.synchronize()
        elapsed = time.perf_counter() - started - checkpoint_seconds
        self.device_backend.empty_cache()
        allocated, reserved = self.device_backend.max_memory_allocated(), self.device_backend.max_memory_reserved()
        if watch is not None:
            sampled['step_pressure'] = watch.result()
            if self.planned_layers is not None and (left := self.planned_layers.record()):
                sampled['planned_layers'] = left
            allocated, reserved = watch.peaks(allocated, reserved)
        sampled.update(sample_seconds=elapsed, torch_peak_allocated_bytes=allocated, torch_peak_reserved_bytes=reserved)
        return latents, audio, sampled

    @torch.no_grad()
    def _prepare_refined_text(self, prompt, *, release_weights=True):
        """The upstream text refiner has no timestep or video input.

        Keep a bounded LRU of CPU results for the stage and top-level prompts.
        A batch retains host weights until its last prompt, then discards them.
        Sampling clears the active device tensor even when preparation fails.
        """
        from .fp8 import input_dtype
        started = time.perf_counter()
        refiner = self.transformer.token_refiner.refiner_blocks
        if prompt.ndim not in (2, 3) or (prompt.ndim == 3 and prompt.shape[0] != 1):
            raise ValueError('Expected one text prompt for refinement')
        cpu = prompt.detach().to('cpu').contiguous()
        cache_key = str(cpu.dtype) + str(list(cpu.shape)) + hashlib.sha256(cpu.view(torch.uint8).numpy().tobytes()).hexdigest()
        del cpu
        # Pass-local tiling (pass_configuration) rewires only the video blocks
        # and this engine's weights are fixed, so the second pass of a request
        # reuses the first pass's tensor instead of reloading the refiner
        # weights to compute the same values again.
        memo = (cache_key, tuple(self.config.get(k) for k in ('attention', 'linear_compute', 'fp8_gemm', 'inference_kernels')))
        def remember(text):
            self.refined_text_memo[memo] = text.detach().cpu()
            while len(self.refined_text_memo) > self.refined_text_memo_capacity:
                del self.refined_text_memo[next(iter(self.refined_text_memo))]

        def release():
            if release_weights:
                if not self.stream_refiner_count:
                    refiner.to('meta')
                self.refiner_released = True

        if memo in self.refined_text_memo:
            cpu_text = self.refined_text_memo.pop(memo)
            self.refined_text_memo[memo] = cpu_text
            text = cpu_text.to(self.device_backend.device)
            self.transformer._freevideo_refined_text = text
            release()
            return dict(seconds=time.perf_counter() - started, shape=list(text.shape), cache_hit=False,
                        previous_pass=True, refiner_weights_released=self.refiner_released)
        cache, note = None, None
        if self.input_cache_dir:
            from .input_cache import InputCache, digest
            try:
                implementation = Path(sys.modules[type(self.transformer).__module__].__file__)
                identity = dict(manifest=digest(self.cache / 'manifest.json'), weights=model_folder.stamp(self.cache, self.model_folder, 'root.safetensors'),
                    engine=digest(Path(__file__)), upstream=digest(implementation), torch=str(torch.__version__),
                    # The layers pass through the loader: a result kept before a correction there is computed again.
                    loading=digest(Path(__file__).with_name('offload.py')),
                    arithmetic={k: self.config[k] for k in ('attention', 'linear_compute', 'fp8_gemm', 'inference_kernels', 'head_chunk', 'projection_chunk')},
                    **self.device_backend.arithmetic_identity())
                if self.config.get('weight_delta'):     # the text refiner of the same files, but with other weights
                    identity['weight_delta'] = self.config['weight_delta']['sha256']
                cache = InputCache(identity, root=self.input_cache_dir, kind='refined-text')
                found = cache.lookup(cache_key)
                if found:
                    path, entry = found
                    text = torch.load(path, map_location=self.device_backend.device, weights_only=True)
                    expected_shape = [1, prompt.shape[-2], self.transformer.context_embedder.out_features]
                    if (isinstance(text, torch.Tensor) and list(text.shape) == expected_shape
                            and str(text.dtype) == entry['metrics'].get('dtype') and bool(torch.isfinite(text).all())):
                        release()
                        self.transformer._freevideo_refined_text = text
                        remember(text)
                        return dict(seconds=time.perf_counter() - started, shape=list(text.shape), cache_hit=True,
                                    refiner_weights_released=self.refiner_released, cache_receipt=str(cache.receipt(cache_key)))
                    del text
            except (OSError, ValueError, KeyError, RuntimeError) as error:
                note = str(error)
        if self.refiner_released and not self.stream_refiner_count:
            prefix = 'token_refiner.refiner_blocks.'
            values = {name.removeprefix(prefix): tensor for name, tensor in
                      shared_reading.places(self).load('root.safetensors', _load_safetensors).items() if name.startswith(prefix)}
            if self.online_lora_root:
                values.update({name.removeprefix(prefix): tensor for name, tensor in
                               _load_safetensors(self.cache / self.online_lora_root).items()})
            refiner.load_state_dict(values, strict=True, assign=True)
            for block in refiner.modules():
                shared_reading.as_filed(block)
            del values
            self.refiner_released = False
        # load_prompt returns [tokens, width]; generate_latents adds the batch
        # dimension before the original transformer call.
        pin_attention_priority()
        prompt = prompt.unsqueeze(0) if prompt.ndim == 2 else prompt
        text = self.transformer.context_embedder(prompt.to(input_dtype(self.transformer.context_embedder)))
        # Two layers, once: a second locked buffer to read ahead into (0.39 GB) took longer to get than the reading did.
        single = {} if self.stream_refiner_count or torch.device(self.device_backend.device).type != 'cuda' else dict(host_prefetch=False)
        with self.device_backend.make_offloader(refiner, prefetch=False, **single,
                            weight_source=self.stream_weight_source if self.stream_refiner_count else None) as loader:
            text = self.transformer.token_refiner(text)
            stats = loader.stats()
        del loader
        self.device_backend.synchronize()
        release()
        self.transformer._freevideo_refined_text = text
        remember(text)
        saved = False
        if cache is not None:
            try:
                import uuid
                cache.root.mkdir(parents=True, exist_ok=True)
                temporary = cache.root / ('refined-' + uuid.uuid4().hex + '.partial')
                torch.save(self.refined_text_memo[memo], temporary)
                saved = cache.put(cache_key, temporary, dict(success=True, shape=list(text.shape), dtype=str(text.dtype)), move=True)
                note = cache.note or note
            except (OSError, ValueError) as error:
                note = str(error)
        if release_weights:
            gc.collect()
            self.device_backend.empty_cache()
            empty_host_cache(torch)
        return {'seconds': time.perf_counter() - started, 'shape': list(text.shape),
                'refiner_weights_released': self.refiner_released, 'offload': stats, 'cache_hit': False, 'cache_saved': saved, 'cache_note': note,
                **({'cache_receipt': str(cache.receipt(cache_key))} if saved else {})}

    def device_tensors(self):
        """The registered tensors this engine keeps on the GPU, or None.

        None when two of them share storage or one is a view of a larger
        storage: a per-tensor copy would duplicate that storage on its way back.
        """
        found, storages = [], set()
        device = torch.device(self.device_backend.device).type
        for module in self.transformer.modules():
            for kind in ('_parameters', '_buffers'):
                for name, tensor in getattr(module, kind).items():
                    if tensor is None or tensor.device.type != device or not tensor.numel():
                        continue        # a block that left the card (resident_layers) has nothing there
                    storage = tensor.untyped_storage()
                    if storage.data_ptr() in storages or storage.nbytes() != tensor.numel() * tensor.element_size():
                        return None
                    storages.add(storage.data_ptr())
                    found.append((module, kind, name))
        return found

    planned_layers = None       # resident_layers.ResidentLayers of the pass under way, and after it while some of them are off the card

    host_desk = None            # host_give.Desk of the request under way

    def as_planned(self):
        """Blocks that left the card for other programs are back on it. False: there is no room for them."""
        if self.planned_layers is None or not self.planned_layers.off:
            return True
        from . import room
        self.planned_layers.come_back(room.left() or 0)
        return not self.planned_layers.off

    @torch.no_grad()
    def park(self):
        """Move the weights this engine keeps on the GPU to ordinary host memory.

        Streamed, pinned and mapped weights stay where they are, so the next
        request with the same plan copies only these back instead of reading,
        binding and pinning every block again. Copies are exact, so the output
        is unchanged. Returns the bytes moved, or None when this engine cannot
        be parked; the caller then releases it as before.
        """
        if self.closed or self.parked is not None:
            return None
        found = self.device_tensors()
        if found is None:
            return None
        moved = 0
        for module, kind, name in found:
            tensor = getattr(module, kind)[name]
            moved += tensor.numel() * tensor.element_size()
            # .data keeps every reference to this tensor object valid, as
            # Module.to does for parameters.
            tensor.data = tensor.data.to('cpu')
        if vars(self).get('cursor') is not None:
            self.cursor.release()
        self.parked = found
        gc.collect()
        self.device_backend.empty_cache()
        return moved

    @torch.no_grad()
    def unpark(self, blocks=None):
        """Copy parked weights back to the GPU; returns the bytes moved.

        With `blocks`, only that many of the model's blocks go back: the caller gives the others their place in host
        memory next (rebind), and the card never holds more than the new plan.
        """
        if self.parked is None:
            return 0
        moved = 0
        left = set() if blocks is None else {part for block in self.transformer.transformer_blocks[blocks:]
                                             for part in block.modules()}
        for module, kind, name in self.parked:
            if module in left:
                continue
            tensor = getattr(module, kind)[name]
            moved += tensor.numel() * tensor.element_size()
            tensor.data = tensor.data.to(self.device_backend.device)
        self.parked = None
        self.device_backend.synchronize()
        return moved

    @staticmethod
    def _pin_order(count, interleaved):
        from .streamed_weights import interleaved_layer_order
        return list(interleaved_layer_order(count) if interleaved else range(count))

    def _pin_capacity(self):
        """Bytes that may be locked now, for one layer after another: of the computer, and of the container this runs in."""
        from .hardware import cgroup_memory
        from .offload import live_pin_capacity
        free = live_pin_capacity(headroom_bytes=self.weight_cache_headroom_bytes, nonlocal_reserve_bytes=self.nonlocal_reserve_bytes,
                                 commit_reserve_bytes=self.gpu_commit_reserve())
        limited = cgroup_memory().get('reclaimable_available_bytes')
        return free if limited is None else min(free, limited - 2 * 2**30)       # pin_layer_weights leaves the same

    def _pin_source(self, online_lora):
        """What pin_layer_weights reads the files with, or None where the layers hold more than their files do."""
        source = self.stream_weight_source
        if online_lora or getattr(source, 'beside_compute', False) is not True:
            return None
        return source, {id(layer): index for index, layer in enumerate(self.offload_layers)}

    def close(self):
        if self.closed:
            return
        self.parked = None
        if self.schedule_hook is not None:
            self.schedule_hook.remove()
        if vars(self).get('cursor') is not None:
            self.cursor.release()
        self.refine_tables = None
        self.planned_layers = None      # it holds the blocks
        self.transformer = None
        self.refined_text_memo.clear()
        self.offload_layers = []
        if self.stream_weight_source is not None:
            self.stream_weight_source.release_host_views()
        self.stream_weight_source = None
        self.attention = None
        self.closed = True
        gc.collect()
        self.device_backend.empty_cache()
        empty_host_cache(torch)

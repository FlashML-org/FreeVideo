"""Native MPS model lifecycle around the shared VDN model, sampler and assets.

The CUDA engine remains its own entry point. This explicit reference path uses
BF16 projections, native SDPA and one streamed layer; it does not use CUDA kernel
profiles or declare the installed application ready.
"""
import gc
from contextlib import contextmanager
import json
import math
from pathlib import Path
import os
import time

from . import frame_preview, model_folder
from .macos_compute import FLOOR_FAILURE, WORKER_FLOOR_BYTES
from .macos_conditions import BLOCK_SECONDS_SCOPE, runtime_conditions
from .sampling_progress import SamplingProgress


class MacSamplingProgress(SamplingProgress):
    """Retain every existing host block-start callback, including throttled events."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.block_seconds = []
        self.conditions = []
        self._block_started = None
        self._blocks = []

    def start(self):
        self.conditions.append(runtime_conditions())
        super().start()

    def layer(self, index):
        if len(self.completed) >= self.steps:
            return
        now = self.clock()
        if self._block_started is not None:
            self._blocks.append(round(now - self._block_started, 2))
        self._block_started = now
        super().layer(index)

    def complete(self, seconds):
        now = self.clock()
        if self._block_started is not None:
            self._blocks.append(round(now - self._block_started, 2))
        self.block_seconds.append(self._blocks)
        self._blocks, self._block_started = [], None
        self.conditions.append(runtime_conditions())
        super().complete(seconds)


def upscale_latents(video, sampling, base, backend, checkpoint=None):
    """The same learned upscale/crop for resident and process-separated stages."""
    import torch
    from .latent_upscale import upscale
    from .two_pass import UPSCALER, crop_latents
    from .sampling_progress import elapsed_reports
    event = dict(event='latent_upscale', completed_steps=sampling['base_steps'], total=sampling['total_steps'])
    print(json.dumps(event), flush=True)
    checkpoint = checkpoint or Path(base).parent / 'latent_upscaler' / Path(UPSCALER['file']).name
    tick = time.monotonic()
    with torch.no_grad(), elapsed_reports(lambda report: print(json.dumps(report), flush=True), event):
        backend.empty_cache()
        lifted, stats = upscale(video.to('mps'), checkpoint,
            sampling['upscale_target']['width'], sampling['upscale_target']['height'], memory_saving=True)
        lifted = crop_latents(lifted, sampling).cpu()
        backend.synchronize()
        backend.empty_cache()
    return lifted, dict(stats, stage_seconds=time.monotonic() - tick, crop=dict(sampling['crop']))


# What a stage worker's planning read of the saved conditioning keeps for the engine's own load in the same
# process (macos_stages.stage_rows): {path: (size and modification time, containers)}. The engine takes it, so
# the file is read once and nothing stays in memory through sampling; a changed file is read again.
_KEPT = {}


def _containers(item):
    """Fresh dicts, lists and tuples around the same tensors: callers update their own copy of the containers."""
    if isinstance(item, dict):
        return {key: _containers(each) for key, each in item.items()}
    if isinstance(item, (list, tuple)):
        return type(item)(_containers(each) for each in item)
    return item


def saved_conditioning(path, keep=False):
    """The saved conditioning file's contents on the CPU; `keep` holds them for the next read of the same file."""
    import torch
    stat = os.stat(path)
    identity = (stat.st_size, stat.st_mtime_ns)
    kept = _KEPT.pop(os.fspath(path), None)
    value = kept[1] if kept is not None and kept[0] == identity else torch.load(path, map_location='cpu', weights_only=True)
    if keep:
        _KEPT[os.fspath(path)] = (identity, _containers(value))
    return value


def kept_bytes():
    """Bytes of the tensors a planning read keeps for the engine: memory this process gives back once the engine
    has taken them, which a stage's allowance counts as available, as it did when the planning read kept nothing."""
    if not _KEPT:
        return 0
    import torch
    storages = {}
    def walk(item):
        # Views of one storage (a saved file can hold several) are its memory once.
        if isinstance(item, torch.Tensor):
            storage = item.untyped_storage()
            storages[storage.data_ptr()] = storage.nbytes()
        elif isinstance(item, dict):
            for each in item.values():
                walk(each)
        elif isinstance(item, (list, tuple)):
            for each in item:
                walk(each)
    for _, value in _KEPT.values():
        walk(value)
    return sum(storages.values())


def load_conditioning(path, device, *, task, canvas, target=None, keep=False, refining=False, early=None):
    """Validate H3 inputs; resize keyframes and retain complete reference rows.

    Saved conditioning with an early-reference schedule is read as the CUDA engine reads it: the first pass starts from the
    full condition and the second pass from the last one. A dict passed as `early` receives the schedule's receipt and, for the
    first pass, the stages to switch at."""
    import torch
    from .conditioning import to_cache
    from .keyframes import first_pass_conditions, validate_conditioning
    from .media_conditioning import describe
    value = saved_conditioning(path, keep=keep)
    anchors = tuple(value.get('keyframe_anchors', ()))
    from .mid_keyframes import native_anchors
    inferred = {(): 't2va', ('first',): 'i2va', ('last',): 'l2va',
                ('first', 'last'): 'fl2va'}.get(native_anchors(anchors))
    actual_task = value.get('task', inferred)
    reference = str(actual_task).startswith('ref2va')
    if (not reference and (actual_task != task or inferred != task)
            or not anchors and value.get('condition_latents')):
        raise ValueError('Saved conditioning does not match the native request task')
    prompt = value['prompt_embeds']
    if not isinstance(prompt, torch.Tensor) or prompt.ndim != 2:
        raise ValueError('Expected saved H3 layer-50 prompt embeddings [L,5120]')
    checked = to_cache([[prompt.unsqueeze(0), {'minimax_token_tags': value['text_token_tags']}]], task=actual_task)
    value.update(checked, task=actual_task)
    source = target or canvas
    info = describe(value, source['width'], source['height'], source['frames'])
    if info['task'] != task:
        raise ValueError('Saved conditioning does not match the native request task')
    if 'early_reference' in info and reference:
        from .media_conditioning import condition_at
        stages = value['early_reference']['conditions']
        if early is not None:
            early.update(receipt=dict(info['early_reference'], steps=[]), timestep=bool(stages),
                         schedule=[] if refining else [dict(stage) for stage in stages])
        if refining:
            # The second pass runs on the last condition: whatever references remain after the final boundary.
            value = dict(condition_at(value))
            prompt = value['prompt_embeds']
            checked = to_cache([[prompt.unsqueeze(0), {'minimax_token_tags': value['text_token_tags']}]],
                               task=value.get('task', 't2va'))
            reference = bool(value.get('references'))
            if not reference:
                return checked['prompt_embeds'].to(device), checked['text_token_tags'], None
    if 'early_reference' in info and not reference and early is not None:
        # Every reference was for zero steps: a text-only request that still reports the cutoff, as on CUDA.
        early.update(receipt=dict(info['early_reference'], steps=[]), timestep=False, schedule=[])
    if reference:
        references = [{name: (item.to(device=device, dtype=torch.float32)
                       if isinstance(item, torch.Tensor) else item) for name, item in row.items()}
                      for row in value['references']]
        return checked['prompt_embeds'].to(device), checked['text_token_tags'], references
    conditions = (anchors, value['condition_latents']) if anchors else None
    if conditions:
        if (source['width'], source['height']) != (canvas['width'], canvas['height']):
            # Latents are still on the host. Use the shared deterministic input
            # resize before uploading; the original full-size anchors stay saved.
            conditions = first_pass_conditions(conditions, source, canvas, value.get('first_pass_latents'))
        validate_conditioning(checked['prompt_embeds'], checked['text_token_tags'], conditions,
                              task, canvas['width'], canvas['height'])
        conditions = (conditions[0], [latent.to(device, torch.float32) for latent in conditions[1]])
        from .mid_keyframes import install_for
        install_for(conditions)
    return checked['prompt_embeds'].to(device), checked['text_token_tags'], conditions


def conditioning_tokens(task, canvas, conditions):
    """Packed reference rows from already validated conditioning, on CPU or MPS.

    Arbitrary references keep their original latent geometry in both passes;
    keyframes follow the current pass's resized canvas. Use the same accounting
    for lifetime admission and the actual per-pass compute plan.
    """
    if not conditions:
        return {}
    if task.startswith('ref2va'):
        return dict(reference_video_tokens=sum(math.prod(row['latent'].shape[2:]) // 4
                    for row in conditions if row['kind'] in ('image', 'video')),
                    reference_audio_tokens=sum(row['audio_latent'].shape[0]
                    # A clip used as is fills the generated sound rows; it adds none of its own.
                    for row in conditions if row.get('audio_latent') is not None and row.get('use') != 'original'))
    return dict(reference_video_tokens=len(conditions[0]) * (canvas['width'] // 32)
                * (canvas['height'] // 32))


class Engine:
    # Engines built without __init__ (tests) sample without a cache.
    step_cache = None

    def __init__(self, cache, *, base, checkpoint, steps=8, budget_bytes=4 * 2**30,
                 reserve_bytes=2 * 2**30, query_chunk=128, ff_chunk=256, projection_chunk=256,
                 weight_decoder='cpu', budget_ceiling_bytes=None, attention_chunk=None, task='t2va', canvas=None,
                 head_chunk=4, window_batch=1, attention_impl='torch', fast_kernels=False,
                 resident_bytes=0, attention_batch_bytes=1 << 29, plan_compute=False, memory_retry=False,
                 step_cache=None, adaln_task=None, fast_tier=None, stream_fast_matrices=False, lean_buffers=False):
        if step_cache not in (None, 'easycache-av'):
            raise ValueError('MPS supports the easycache-av step cache only')
        self.step_cache = step_cache
        attention_chunk = projection_chunk if attention_chunk is None else attention_chunk
        if type(attention_chunk) is not int or attention_chunk < 1:
            raise ValueError('MPS attention row chunk must be a positive integer')
        for name, value in (('head_chunk', head_chunk), ('window_batch', window_batch)):
            if type(value) is not int or value < 1:
                raise ValueError('MPS ' + name + ' must be a positive integer')
        if attention_impl not in ('torch', 'mlx'):
            raise ValueError('Native window attention must use torch or mlx')
        if type(resident_bytes) is not int or resident_bytes < 0:
            raise ValueError('MPS retained layer bytes must be a nonnegative integer')
        if any(type(value) is not bool for value in (plan_compute, memory_retry, lean_buffers)):
            raise ValueError('MPS compute planning must be explicitly enabled or disabled')
        # A stage retried after running out of unified memory plans its smallest,
        # grouped-projection partitions whatever the fresh allowance suggests.
        self.plan_compute, self.memory_retry, self.compute = plan_compute, memory_retry, None
        # Decided by the stage before this process started; the pass keeps it.
        self.lean_buffers = lean_buffers
        self._ff_originals = []
        self._block_originals = []
        self.block_policy = None
        self.fused_modulation = bool(fast_kernels)
        self.modulation_policy = None
        self.resident_bytes = resident_bytes
        self._reuse_sampling_weights = False
        self._shared_residency = None
        self._shared_residency_final = None
        self.kernels = {}
        self.kernel_stats = {}
        from .media_request import TASKS
        if task not in TASKS:
            raise ValueError('Unsupported native conditioning task')
        if task != 't2va' and canvas is None:
            raise ValueError('Native media generation requires its full target canvas')
        self.task, self.canvas = task, dict(canvas) if canvas is not None else None
        self.adaln_task = schedule_task = adaln_task or task
        from .macos_vdn import activate
        self.overlay = activate()
        import torch
        from .backends import get_backend
        from .backends.mps_weights import load_group, attach_lora
        from .backends.mps_linear import install as install_linear
        from .weights import skeleton
        from .adaln import CachedModulation, ScheduleCursor, TableCache, schedule_embeddings, schedule_timesteps
        from .adaln_assets import SLIM_FORMATS, asset_path, validate_catalog, restore_projections
        from .attention import WindowAttention
        from .packing import install_streamed_forward
        self.backend = get_backend('mps')
        if not self.backend.is_available():
            raise RuntimeError('Native MPS is unavailable')
        if type(steps) is not int or steps < 1:
            raise ValueError('Sampling steps must be positive')
        if budget_ceiling_bytes is not None and (type(budget_ceiling_bytes) is not int or budget_ceiling_bytes < 1):
            raise ValueError('MPS budget ceiling must be a positive integer')
        self.policy = self.backend.configure_budget(budget_bytes, reserve_bytes=reserve_bytes)
        self.budget_ceiling_bytes = budget_ceiling_bytes
        self.reserve_bytes = reserve_bytes
        self.allocator_limits = [self.policy['effective_allocator_limit_bytes']]
        self.steps, self.cache = steps, Path(cache).resolve()
        self.base = Path(base).resolve()
        self.model = None
        self.closed = False
        self.residency = None
        self.specs = []
        self.manifest = json.loads((self.cache / 'manifest.json').read_text())
        self.model_folder = model_folder.find(self.cache, self.manifest)     # a LoRA folder holds only the adapter's factors
        manifest = self.manifest
        from .base_model import check_request
        check_request(manifest, mac=True)
        precision = manifest.get('precision')
        int8_compute = False
        if precision == 'int8':
            from .backends import mps_int8
            # Apple M5 and newer run int8 products; earlier Macs read the same
            # ConvRot weights as BF16 (better than the FP8 export, no int8 speedup).
            int8_compute = mps_int8.available()
        self.linear_compute = 'int8' if int8_compute else {'fp8': 'bf16-weight-only', 'int8': 'bf16-weight-only'}.get(
            precision, 'bf16')
        # The fastest mode: the adapter's own modulation, output heads and last-step features, as on CUDA
        # (runtime.Engine). M5 and newer run the base's int8 layers as int8, earlier Macs read them as BF16; the
        # adapter's whole matrices are BF16 either way.
        fast, FAST_REPLACED = None, ()
        self.raw_grid = None
        self.cursor = None
        self.schedule_hook = None
        if fast_tier is not None:
            from .fast_tier import RAW_GRID, STEPS
            from .fast_tier_runtime import REPLACED as FAST_REPLACED, Runtime
            if precision != 'int8' or steps != STEPS or step_cache is not None:
                raise ValueError('The fastest mode runs two steps on the int8 model')
            fast = Runtime('mps', stream_matrices=True) if stream_fast_matrices else Runtime('mps')
            self.raw_grid = RAW_GRID
        self.fast = fast
        self.backend.prepare_linears(None, manifest, self.linear_compute, 'auto')
        groups = {row['group']: row for row in manifest['groups']}
        if len(groups) != len(manifest['groups']):
            raise ValueError('Duplicate prepared model group')
        def path(name):
            row = groups[name]
            value = asset_path(self.cache if row['file'].startswith(model_folder.OWN) else self.model_folder, row['file'])
            if value.stat().st_size != row['bytes']:
                raise ValueError('Incomplete prepared model group: ' + name)
            return value
        self.linears = manifest.get('linears', {})
        self.weight_decoder_name = weight_decoder
        if weight_decoder == 'metal':
            from .backends.mps_fp8 import decode_weight
            self.weight_decoder = decode_weight
        elif weight_decoder == 'cpu':
            self.weight_decoder = None
        else:
            raise ValueError('Unknown MPS weight decoder')
        started = time.monotonic()
        try:
            with torch.no_grad():
                model = self.model = skeleton(self.base, Path(checkpoint))
                count = len(model.transformer_blocks)
                validate_catalog(manifest, count)
                if precision == 'int8':
                    rotation = manifest.get('rotation')
                    if rotation is not None and rotation != dict(rotation, kind='convrot', group=256):
                        raise ValueError('Unknown int8 weight rotation')
                    int8_linears = {name: entry for name, entry in manifest['linears'].items()
                                    if entry.get('storage') == 'int8'}
                    if any(entry.get('convrot_group') != (256 if rotation is not None else None)
                           for entry in int8_linears.values()):
                        raise ValueError('Int8 manifest rotation differs between its Linears')
                    int8_stats = {}
                    int8_info = (mps_int8.install(model, stats=int8_stats, storage='int8', int8_linears=int8_linears)
                                 if int8_compute else dict(implementation='mps-int8-dequantized-bf16'))
                root = path('root')
                root_lora = attach_lora(model, 'root', self.cache, manifest)
                load_group(model, root, self.linears,
                    exclude=('transformer_blocks.', 'token_refiner.refiner_blocks.', 'rope.'),
                    decoder=self.weight_decoder)
                if fast is not None:
                    # After the root weights, which the adapter's output heads and final norm replace.
                    fast.install_root(model)
                    fast.install_features(model, steps)
                model.rope.to('mps')
                times = None
                if fast is None:
                    # The fastest mode samples on the adapter's own grid and takes its modulation from the adapter,
                    # not from a table of this schedule: a cursor on the uniform grid would reject its first step
                    # (as on CUDA, where runtime.Engine builds none).
                    times = schedule_timesteps(steps, device='mps', task=schedule_task)
                    self.cursor = ScheduleCursor(times)
                tables = None if fast is not None else TableCache(self.model_folder, manifest['source_id'], steps,
                    manifest=manifest, timesteps=times, channels=model.config.hidden_size, device='cpu', task=schedule_task)
                embeddings = None
                delivery_checked = False
                for index, layer in enumerate(model.token_refiner.refiner_blocks):
                    files = [root, root_lora] if root_lora is not None else root
                    self.specs.append((layer, files, f'token_refiner.refiner_blocks.{index}.', ()))
                fast_replaced = 0
                for index, layer in enumerate(model.transformer_blocks):
                    self._block_originals.append((layer, layer.forward))
                    if fast is not None:
                        # No schedule table: the adapter's modulation, and its whole matrices in blocks 46-49. Those
                        # matrices stay on the GPU (unified memory) and are left out of the streamed block weights.
                        layer.adaln_proj = fast.modulation(index)
                        # The request's own LoRAs first, as on CUDA: a matrix the adapter replaces takes its LoRA with it.
                        factors = attach_lora(layer, index, self.cache, manifest)
                        # A pass that is run again for want of memory reads them for each use instead.
                        replaced = (fast.stream_block(index, layer) if stream_fast_matrices
                                    else fast.replace_matrices(index, layer, True))
                        fast_replaced += replaced
                        files = [path(f'blocks/{index:02d}'), factors] if factors is not None else path(f'blocks/{index:02d}')
                        excluded = ('adaln_proj.',) + (tuple(module + '.' for _, module in FAST_REPLACED) if replaced else ())
                        self.specs.append((layer, files, f'transformer_blocks.{index}.', excluded))
                        self._ff_originals.append((layer.ff, layer.ff.forward))
                        self.backend.install_chunked_ff(layer.ff, ff_chunk)
                        continue
                    table = tables.load(index, steps)
                    if (table is None and not delivery_checked and manifest.get('format') in SLIM_FORMATS
                            and f'adaln/{index:02d}' not in groups):
                        from .macos_reference import prepare_missing
                        delivery_checked = True
                        if prepare_missing(self.model_folder, tables.identity, count):
                            table = tables.load(index, steps)
                            if table is None:
                                raise RuntimeError('Downloaded reference constants are incomplete; files retained')
                    if table is None:
                        tables.check_room(manifest, count)
                        if manifest.get('format') in SLIM_FORMATS and f'adaln/{index:02d}' not in groups:
                            # Audio references add time zero; arbitrary step
                            # counts can also need constants absent from a slim
                            # package. Restore the original, pinned projections
                            # through the existing shared path only on a miss.
                            # The package manifest and published tables stay
                            # immutable; verified computed tables are reusable.
                            groups.update({row['group']: row for row in restore_projections(self.model_folder, manifest)})
                        load_group(layer.adaln_proj, path(f'adaln/{index:02d}'), self.linears,
                                   prefix=f'transformer_blocks.{index}.adaln_proj.', decoder=self.weight_decoder)
                        if embeddings is None:
                            _, embeddings = schedule_embeddings(model, steps, device='mps', task=schedule_task)
                        table = [layer.adaln_proj(value) for value in embeddings]
                        layer.adaln_proj = CachedModulation(table, self.cursor)
                        tables.save(index, layer.adaln_proj, producer_device='mps')
                    else:
                        layer.adaln_proj = CachedModulation(table, self.cursor).to('mps')
                    factors = attach_lora(layer, index, self.cache, manifest)
                    files = [path(f'blocks/{index:02d}'), factors] if factors is not None else path(f'blocks/{index:02d}')
                    self.specs.append((layer, files,
                        f'transformer_blocks.{index}.', ('adaln_proj.',)))
                    self._ff_originals.append((layer.ff, layer.ff.forward))
                    self.backend.install_chunked_ff(layer.ff, ff_chunk)
                if self.cursor is not None:
                    self.schedule_hook = model.register_forward_pre_hook(self.cursor.before, with_kwargs=True)
                if attention_impl == 'mlx':
                    from .backends.mps_mlx_attention import MLXWindowAttention
                    self.attention = MLXWindowAttention(batch_bytes=attention_batch_bytes)
                else:
                    self.attention = WindowAttention('mps', query_chunk=query_chunk, window_batch=window_batch,
                                                     device_backend=self.backend)
                self.attention.install(model)
                # Keep FP32 input/output packing independent from BF16 attention
                # workspace tuning. Changing the output-head GEMM batch changed
                # rounding and amplified differences across sampling steps.
                install_streamed_forward(model, projection_chunk)
                self.linear_policy = install_linear(model, head_chunk=head_chunk, gate_chunk=attention_chunk)
                qk_prepare = None
                if fast_kernels:
                    from functools import partial
                    from .backends import mps_delta, mps_features, mps_qk
                    self.kernel_stats = dict(delta_rule={}, features={}, qk={})
                    self.kernels = dict(
                        delta_rule=mps_delta.install(model, stats=self.kernel_stats['delta_rule']),
                        features=mps_features.install(model, stats=self.kernel_stats['features']),
                        qk='mps-fused-qk-norm-rope-v1')
                    qk_prepare = partial(mps_qk.prepare_qk, stats=self.kernel_stats['qk'])
                self.qk_prepare = qk_prepare
                if precision == 'int8':
                    # Fast kernels above rebuild these reports; keep the int8 receipt.
                    self.kernel_stats['int8'] = int8_stats
                    self.kernels['int8_linears'] = int8_info['implementation']
                self._bind_attention(head_chunk=head_chunk, row_chunk=attention_chunk, ff_chunk=ff_chunk)
                self.kernels['attention'] = attention_impl
                if fast is not None:
                    self.kernels['fast_tier'] = dict(mode=fast_tier, replaced_matrices=fast_replaced,
                                                     **(dict(streamed_matrices=True) if stream_fast_matrices else {}))
                model.eval().requires_grad_(False)
                self.backend.synchronize()
            self.load_seconds = time.monotonic() - started
        except BaseException:
            self.close()
            raise

    def _bind_attention(self, *, head_chunk, row_chunk, ff_chunk, bounded=False, row_readout=False):
        """Bind one phase's attention and owned-buffer policy as a unit.

        Planning enables the bounded candidate only where the smallest original
        partition does not fit, or for a memory retry (macos_compute.plan). Validate
        the block contract before changing attention, and restore the captured
        upstream block methods when returning to the reference path.
        """
        if type(bounded) is not bool:
            raise ValueError('MPS bounded buffers must be explicitly enabled or disabled')
        if bounded:
            from .backends import mps_blocks, mps_grouped_qkv
            mps_blocks.validate(self.model, row_chunk=row_chunk, ff_chunk=ff_chunk)
            hybrid = mps_grouped_qkv.install(self.model, self.attention,
                head_chunk=head_chunk, row_chunk=row_chunk, qk_prepare=self.qk_prepare,
                **(dict(row_readout=True) if row_readout else {}))
            blocks = mps_blocks.install(self.model, row_chunk=row_chunk, ff_chunk=ff_chunk)
        else:
            from .backends.mps_attention import install_hybrid
            hybrid = install_hybrid(self.model, self.attention,
                head_chunk=head_chunk, row_chunk=row_chunk, qk_prepare=self.qk_prepare)
            if (getattr(self, 'block_policy', None) is not None
                    or getattr(self, 'modulation_policy', None) is not None):
                for module, original in self._block_originals:
                    module.forward = original
            blocks = None
        self.modulation_policy = None
        if getattr(self, 'fused_modulation', False) and not bounded:
            from .backends import mps_modulation
            self.modulation_policy = mps_modulation.install(self.model)
            self.kernel_stats['modulation'] = self.modulation_policy
            self.kernels['modulation'] = mps_modulation.IMPLEMENTATION
        elif hasattr(self, 'kernel_stats'):
            self.kernel_stats.pop('modulation', None)
            self.kernels.pop('modulation', None)
        self.hybrid_policy, self.block_policy = hybrid, blocks

    def _block_metrics(self, previous=None):
        policy = getattr(self, 'block_policy', None)
        if policy is None:
            return None
        result = dict(policy)
        for name in ('block_calls', 'post_chunks', 'modulation_chunks', 'ff_chunks'):
            result[name] -= (previous or {}).get(name, 0)
        return result

    @contextmanager
    def _sampling_weights(self, specs, options):
        """Own the offloader for one sample, or for this generate() invocation."""
        if not getattr(self, '_reuse_sampling_weights', False):
            with self.backend.make_offloader(specs, linears=self.linears,
                    decoder=self.weight_decoder, **options) as residency:
                yield residency
            return
        residency = self._shared_residency
        if residency is None:
            residency = self.backend.make_offloader(specs, linears=self.linears,
                decoder=self.weight_decoder, **options)
            # __enter__ cleans a partial load itself. Publish only a successful
            # entry so close() never sees a half-constructed shared context.
            residency.__enter__()
            self._shared_residency = residency
        else:
            if list(specs) != residency.specs:
                raise RuntimeError('Shared sampling weights must keep the same model and checkpoints')
            residency.reconfigure(resident_bytes=getattr(self, 'resident_bytes', 0),
                                  working_reserve_bytes=self.reserve_bytes)
        try:
            yield residency
        except BaseException:
            self._release_shared_weights()
            raise

    def _release_shared_weights(self):
        residency = getattr(self, '_shared_residency', None)
        if residency is not None:
            self._shared_residency_final = residency.stats()
            # Clear only after cleanup succeeds. A failed fence/release must be
            # visible to Engine.close() rather than silently losing ownership.
            residency.close()
            self._shared_residency = None

    @staticmethod
    def _residency_metrics(residency, previous=None):
        result = residency.stats()
        if previous is None:
            return result
        counters = ('layer_loads', 'hydrated_weight_bytes', 'load_seconds',
                    'retained_layer_hits', 'retained_layer_evictions', 'deferred_cached_forwards')
        result = dict(result)
        for key in counters:
            if key in result:
                result[key] -= previous.get(key, 0)
        if 'prefetch' in result:
            result['prefetch'] = dict(result['prefetch'])
            for key in ('hits', 'misses', 'wait_seconds', 'read_seconds'):
                result['prefetch'][key] -= previous.get('prefetch', {}).get(key, 0)
        result.update(counter_scope='Current sampling phase', peak_scope='Shared sampling lifetime')
        return result

    def _plan_compute(self, canvas, prompt_rows):
        """Rebind this pass's partitions against the enforced cap and actual rows.

        This runs before the offloader is entered or any sampling forward. Keep
        the original FF methods so repeated passes never nest chunk wrappers.
        Explicit diagnostic/reference partitions opt out of planning.
        """
        if not getattr(self, 'plan_compute', False):
            return
        from .macos_compute import fast_budget, plan, sequence_tokens
        from .backends.mps_linear import install as install_linear
        rows = sequence_tokens(canvas, prompt_rows)
        fast_mode = 'fast2' if vars(self).get('fast') is not None else None
        lean = getattr(self, 'lean_buffers', False)
        computed = plan(fast_budget(self.policy['effective_allocator_limit_bytes'], fast_mode), rows['total'],
                        frames=canvas['latent_frames'], layers=len(self.model.transformer_blocks),
                        allow_bounded=True, force_bounded=getattr(self, 'memory_retry', False) or lean,
                        **(dict(lean=True) if lean else {}))
        computed.update(tokens=rows['total'], packed_rows=rows, frames=canvas['latent_frames'],
                        admission='enforced allocator cap, after conditioning; before sampling')
        for module, original in self._ff_originals:
            module.forward = original
            self.backend.install_chunked_ff(module, computed['ff_chunk'])
        self.linear_policy = install_linear(self.model, head_chunk=computed['head_chunk'],
                                            gate_chunk=computed['attention_chunk'])
        self._bind_attention(head_chunk=computed['head_chunk'], row_chunk=computed['attention_chunk'],
                             ff_chunk=computed['ff_chunk'], bounded=computed.get('bounded_buffers', False),
                             **(dict(row_readout=True) if computed.get('readout_by_rows') else {}))
        self.attention.window_batch = computed['window_batch']
        if hasattr(self.attention, 'batch_bytes'):
            self.attention.batch_bytes = computed['attention_batch_bytes']
        self.resident_bytes = computed['resident_bytes']
        self.compute = computed
        if getattr(self, '_shared_residency', None) is not None:
            self._shared_residency.reconfigure(resident_bytes=self.resident_bytes,
                                               working_reserve_bytes=self.reserve_bytes)

    def _refine_prompt(self, prompt, schedule=()):
        """Release one-use prompt weights before the repeating sampling cycle.

        The refined tensor lives for this sample call. Keeping its refiner
        weights consumes the layer cache without another forward, and including
        them in the prefetch cycle reads them again after the last video block.
        So every early-reference stage this pass switches to gets its own text
        here, kept on the host until the sampler reaches its step: the stage
        prompt has fewer reference rows than the first one.
        """
        specs = [row for row in self.specs if row[2].startswith('token_refiner.refiner_blocks.')]
        try:
            with self.backend.make_offloader(specs, linears=self.linears,
                                             decoder=self.weight_decoder) as residency:
                self.residency = residency
                for stage in schedule:
                    if stage['start_step'] >= self.steps:
                        continue
                    embeds = stage['value']['prompt_embeds'].to(prompt.device, prompt.dtype)
                    stage['refined_text'] = self.model.token_refiner(
                        self.model.context_embedder(embeds.unsqueeze(0))).cpu()
                text = self.model.context_embedder(prompt.unsqueeze(0))
                self.model._freevideo_refined_text = self.model.token_refiner(text)
                return residency.stats()
        finally:
            self.residency = None

    def sample(self, *args, **kwargs):
        from .refine_schedule import modulation
        from .step_grid import using
        if vars(self).get('fast') is not None:
            from .geometry import geometry
            canvas = geometry(kwargs['width'], kwargs['height'], frames=kwargs['frames'])
            # The token grid of the video rows the pixel head reads: latent frames, height and width / 32.
            self.fast.features.begin((canvas['latent_frames'], canvas['height'] // 32, canvas['width'] // 32))
        with using(vars(self).get('raw_grid')), modulation(self, kwargs.get('refine_schedule')) as prepared:
            result = self._sample(*args, **kwargs)
            if prepared is not None:
                result[2]['refinement_schedule_preparation'] = prepared
            return result

    def _sample(self, conditioning, seed, *, width, height, frames, progress_offset=0, progress_total=None,
               initial_latents=None, refine_steps=None, refine_schedule=None, continuation=None, step_state=None):
        import torch
        from .geometry import geometry, sampler_for_canvas
        from .system import system_memory
        from src.inference.render import generate_latents
        if self.closed:
            raise RuntimeError('MPS engine is closed')
        if continuation is not None:
            from .continuation import SIZE_MISMATCH
            if tuple(continuation['video'].shape[-2:]) != (height // 16, width // 16):
                raise ValueError(SIZE_MISMATCH)
        shared = getattr(self, '_shared_residency', None)
        previous_residency = shared.stats() if shared is not None else None
        if self.budget_ceiling_bytes is not None:
            # Recheck at a phase boundary, before loading the next set of layers.
            # Per-layer allocator changes react to transient release accounting
            # and can shrink the limit below the next layer's working set.
            self.policy = self.backend.configure_budget(self.budget_ceiling_bytes,
                                                        reserve_bytes=self.reserve_bytes)
            self.allocator_limits.append(self.policy['effective_allocator_limit_bytes'])
        if shared is not None:
            # Return retained weights under newly observed pressure before even
            # uploading conditioning or loading the one-use prompt refiner.
            shared.reconfigure(resident_bytes=self.resident_bytes,
                               working_reserve_bytes=self.reserve_bytes)
        refining = initial_latents is not None
        if refining != (refine_steps is not None):
            raise ValueError('Refinement requires both initial latents and tail steps')
        if refining:
            from .refine import generate_latents, validate_tail
            if refine_schedule is None:
                validate_tail(self.steps, refine_steps)
        elif self.task.startswith('ref2va'):
            from .reference_sampler import generate_latents
        active_steps = refine_steps if refining else self.steps
        canvas = geometry(width, height, frames=frames)
        # Only the plain first pass without a step cache saves its steps; a retry
        # of it continues after the last saved one.
        resumable = (step_state is not None and not refining and self.task == 't2va'
                     and continuation is None and not self.step_cache)
        resumed = step_state.load() if resumable else None
        start = step_state.start if resumed else 0
        sampler = sampler_for_canvas(generate_latents, width, height,
                                     scheduler=step_state.scheduler if resumable else None)
        progress = MacSamplingProgress(active_steps - start, len(self.model.transformer_blocks),
                                    offset=progress_offset + start,
                                    total=progress_total if progress_total is not None else active_steps + progress_offset)
        if start:
            print(json.dumps(dict(event='step_resume', completed_steps=start, total=active_steps)), flush=True)
            if vars(self).get('fast') is not None:
                self.fast.features.continued(start)     # its last step is still the pass's last
        prefix = None
        class StepTimes(list):
            def append(owner, duration):
                if prefix is not None:
                    prefix.restore_video()
                super().append(duration)
                progress.complete(duration)
                if resumable:
                    step_state.completed(duration)
        durations = StepTimes()
        previous_calls = dict(self.attention.backend_calls)
        previous_kernel_calls = {name: dict(counts) for name, counts in
                                 getattr(self, 'kernel_stats', {}).items()}
        def host_guard(module, inputs):
            if system_memory()['available_bytes'] < WORKER_FLOOR_BYTES:
                raise MemoryError('MPS generation reached the 1 GiB ' + FLOOR_FAILURE)
        guards = [module.register_forward_pre_hook(host_guard, prepend=True) for module, _, _, _ in self.specs]
        try:
            with torch.no_grad():
                early = {}
                prompt, tags, conditions = load_conditioning(conditioning, self.backend.device, task=self.task,
                    canvas=canvas, target=self.canvas, refining=refining, early=early)
                early_trace = []
                canvas.update(conditioning_tokens(self.task, canvas, conditions))
                if continuation is not None:
                    from .continuation import validate_route, encoded_references, UNSUPPORTED_MEDIA, LATENT_FRAMES
                    anchor = bool(continuation.get('anchor'))
                    sound, video_only = False, bool(continuation.get('video_only'))
                    references, fixed = conditions, None
                    if self.task.startswith('ref2va'):
                        from .fixed_track import split
                        # A clip used as is fills the part's own sound; only the other rows are references.
                        references, fixed = split(conditions or [], canvas['frames'], self.backend.device)
                    elif conditions:
                        raise ValueError(UNSUPPORTED_MEDIA)
                    if (fixed is None) == video_only:
                        raise ValueError(UNSUPPORTED_MEDIA)
                    del fixed
                    if self.task.startswith('ref2va') and (not video_only or references):
                        sound = encoded_references(references, self.task, anchor)
                        if sound and video_only:
                            raise ValueError(UNSUPPORTED_MEDIA)
                    validate_route(task=self.task, backend='mps', anchor=anchor, sound=sound, original_audio=video_only,
                                   media=dict(references=[dict(kind=row['kind']) for row in references])
                                   if references and not video_only else None)
                    canvas['continuation_tokens'] = (LATENT_FRAMES * (width // 32) * (height // 32)
                                                     + 2 * continuation['audio'].shape[2])
                self._plan_compute(canvas, prompt.shape[0])
                previous_block_calls = self._block_metrics()
                if self.cursor is not None:
                    self.cursor.reset(self.steps - refine_steps if refining and refine_schedule is None else start)
                progress.start()
                resident = getattr(self, 'resident_bytes', 0)
                retention = (dict(resident_bytes=resident, working_reserve_bytes=self.reserve_bytes)
                             if resident else {})
                if getattr(self, 'kernels', {}).get('delta_rule'):
                    from .macos_compute import PREFETCH_BYTES
                    # Fast kernels also stream without a per-layer sync or cache
                    # release, reading the next streamed layer during this one.
                    retention.update(synchronize_layers=False, release_cache_every_layer=False,
                                     prefetch=(getattr(self, 'compute', None) or {}).get('prefetch') is not False,
                                     prefetch_bytes=PREFETCH_BYTES)
                text_residency = self._refine_prompt(prompt, early.get('schedule') or ())
                sampling_specs = [row for row in self.specs
                                  if not row[2].startswith('token_refiner.refiner_blocks.')]
                from .continuation import sampling
                with self._sampling_weights(sampling_specs, retention) as residency, sampling(
                        self.model, continuation, seed, self.backend.device,
                        video_offset=canvas.get('reference_video_tokens', 0),
                        audio_offset=canvas.get('reference_audio_tokens', 0)) as prefix, \
                        progress.layers(self.model.transformer_blocks), \
                        frame_preview.observing(latent_frames=canvas['latent_frames'], frame_h=height // 32,
                                                frame_w=width // 32, step_offset=progress_offset + start,
                                                total=progress_total if progress_total is not None else active_steps,
                                                seconds=canvas.get('seconds')):
                    self.residency = residency
                    from .step_cache import begin_pass, end_pass
                    step_cache = None
                    if not refining and self.step_cache:
                        begin_pass(self.model, active_steps, self.step_cache)
                    try:
                        if resumable:
                            step_state.attach(self.model, self.backend.device)
                        video, audio = sampler(self.model, prompt, tags, canvas['frames'], self.steps,
                                              seed, self.backend.device, step_seconds=durations,
                                              **(dict(conditions=conditions) if conditions else {}),
                                              **(dict(condition_schedule=early['schedule'], condition_trace=early_trace)
                                                 if early.get('receipt') is not None and not refining
                                                 and self.task.startswith('ref2va') else {}),
                                              **(dict(timestep_task=self.task) if early.get('timestep') else {}),
                                              **(dict(initial_latents=initial_latents, refine_steps=refine_steps, refine_schedule=refine_schedule)
                                                 if refining else {}))
                    finally:
                        if resumable:
                            step_state.detach()
                        step_cache = end_pass(self.model)
                    if prefix is not None:
                        video, audio = prefix.finish(video, audio)
                    self.backend.synchronize()
                    if not bool(video.isfinite().all()) or not bool(audio.isfinite().all()):
                        raise ValueError('MPS sampling produced nonfinite video or audio latents')
                    if early.get('receipt') is not None:
                        # The second pass, and a request whose references were all for zero steps, runs on one condition.
                        last = early['receipt']['conditions'][-1]
                        early['receipt']['steps'] = early_trace if not refining and self.task.startswith('ref2va') else [
                            dict(step=i, condition='base', condition_start_step=last['start_step'],
                                 reference_video_rows=last['reference_video_tokens'],
                                 reference_audio_rows=last['reference_audio_tokens'], text_rows=last['text_tokens'])
                            for i in range(active_steps)]
                    return video.cpu(), audio.cpu(), dict(device_backend='mps', canvas=canvas,
                        **(dict(early_reference=early['receipt']) if early.get('receipt') is not None else {}),
                        steps=active_steps, seed=seed, task=self.task, linear_compute=self.linear_compute,
                        refinement=(dict(base_steps=self.steps, steps=refine_steps,
                            start_index=1 if refine_schedule else self.steps - refine_steps, restart_seed=seed,
                            schedule=refine_schedule or 'original-tail') if refining else None),
                        weight_decoder=self.weight_decoder_name,
                        linear_attention=self.linear_policy,
                        hybrid_attention=self.hybrid_policy,
                        block_buffers=self._block_metrics(previous_block_calls),
                        kernels=dict(getattr(self, 'kernels', {})),
                        compute=getattr(self, 'compute', None),
                        kernel_calls={name: {key: count - previous_kernel_calls.get(name, {}).get(key, 0)
                                             for key, count in counts.items()}
                                      for name, counts in getattr(self, 'kernel_stats', {}).items()},
                        attention_stats=dict(getattr(self.attention, 'stats', {})),
                        allocator_limits=dict(min_bytes=min(self.allocator_limits),
                                              max_bytes=max(self.allocator_limits)),
                        attention_calls={name: value - previous_calls[name]
                                         for name, value in self.attention.backend_calls.items()},
                        step_seconds=list(step_state.previous_seconds if resumable else durations), step_cache=step_cache,
                        **(dict(resumed_from_step=start) if start else {}),
                        block_seconds=progress.block_seconds, block_seconds_scope=BLOCK_SECONDS_SCOPE,
                        conditions=progress.conditions,
                        load_seconds=self.load_seconds, residency=self._residency_metrics(residency, previous_residency),
                        text_refiner_residency=text_residency,
                        residency_scope='Repeated video blocks; one-use prompt weights reported separately',
                        memory=self.backend.memory_stats())
        finally:
            for handle in guards:
                handle.remove()
            if self.model is not None:
                self.model.__dict__.pop('_freevideo_refined_text', None)
            self.residency = None
            self.backend.empty_cache()

    def generate(self, conditioning, seed, *, width, height, frames, two_pass=True, refine_steps=3,
                 upscaler_checkpoint=None, first_pass_saved=None, reuse_weights=False,
                 refinement_resident_bytes=None, phase_changed=None, staged=False, scale=2, continuation=None,
                 made_for=None):
        """Optional cross-pass weight lifetime, isolated to this one request.

        Product admission remains separate. Retention obeys each sample's live
        allocator decision and the existing per-layer pressure checks. The model
        is released on completion, failure or cancellation, including upscaling.
        """
        if type(reuse_weights) is not bool:
            raise ValueError('Cross-pass weight reuse must be explicitly enabled or disabled')
        if refinement_resident_bytes is not None and (not reuse_weights or
                type(refinement_resident_bytes) is not int or refinement_resident_bytes < 0):
            raise ValueError('Refinement weight allowance requires shared sampling and nonnegative bytes')
        if phase_changed is not None and not callable(phase_changed):
            raise ValueError('Sampling phase callback must be callable')
        options = dict(width=width, height=height, frames=frames, two_pass=two_pass,
                       refine_steps=refine_steps, upscaler_checkpoint=upscaler_checkpoint,
                       first_pass_saved=first_pass_saved, phase_changed=phase_changed,
                       refinement_resident_bytes=refinement_resident_bytes, staged=staged, scale=scale,
                       made_for=made_for,
                       **(dict(continuation=continuation) if continuation is not None else {}))
        if getattr(self, '_reuse_sampling_weights', False) or getattr(self, '_shared_residency', None) is not None:
            raise RuntimeError('Native sampling weight lifetimes cannot overlap')
        if not reuse_weights:
            return self._generate(conditioning, seed, **options)
        self._reuse_sampling_weights = True
        self._shared_residency = None
        self._shared_residency_final = None
        try:
            video, audio, metrics = self._generate(conditioning, seed, **options)
        finally:
            self._reuse_sampling_weights = False
            self._release_shared_weights()
        metrics['shared_sampling_residency'] = self._shared_residency_final
        return video, audio, metrics

    def _generate(self, conditioning, seed, *, width, height, frames, two_pass=True, refine_steps=3,
                  upscaler_checkpoint=None, first_pass_saved=None,
                  refinement_resident_bytes=None, phase_changed=None, staged=False, scale=2, continuation=None,
                  made_for=None):
        """Use the shared canvas/schedule, including the original audio clock.

        Single-pass behavior remains explicit; memory pressure never disables
        refinement or reduces geometry. First-pass latents can be retained by
        the worker before the upscaler runs, including on a later failure.
        """
        import torch
        from .geometry import geometry
        from .two_pass import plan
        canvas = geometry(width, height, frames=frames)
        if self.canvas is not None and any(canvas[k] != self.canvas[k] for k in ('width', 'height', 'frames')):
            raise ValueError('Native generation differs from its loaded target canvas')
        sampling = plan(canvas, enabled=two_pass, task=self.task,
                        base_steps=self.steps, refine_steps=refine_steps, staged=staged, scale=scale,
                        made_for=made_for)
        if phase_changed is not None:
            phase_changed('first-pass')
        from .continuation import load
        video, audio, first = self.sample(conditioning, seed, **sampling['first'],
            **(dict(continuation=load(continuation, 'first')) if continuation is not None else {}),
            progress_total=sampling['total_steps'])
        metrics = dict(sampling_plan=sampling, sampling_passes=[first])
        if not sampling['enabled']:
            return video, audio, metrics
        if first_pass_saved is not None:
            first_pass_saved(video, audio, metrics)
        if phase_changed is not None:
            phase_changed('upscale')
        shared = getattr(self, '_shared_residency', None)
        if shared is not None and refinement_resident_bytes is not None:
            # The larger second-pass workspace may retain fewer layers. Return
            # those weights before loading the upscaler, keeping eligible ones.
            shared.reconfigure(resident_bytes=min(shared.resident_limit, refinement_resident_bytes),
                               working_reserve_bytes=self.reserve_bytes)
        lifted, metrics['latent_upscale'] = upscale_latents(video, sampling, self.base,
                                                           self.backend, upscaler_checkpoint)
        if phase_changed is not None:
            phase_changed('refinement')
        result, sound, second = self.sample(conditioning, seed + sampling['restart_seed_offset'],
            **sampling['second'], initial_latents=(lifted, audio), refine_steps=refine_steps,
            refine_schedule=sampling.get('refine_schedule'),
            **(dict(continuation=load(continuation, 'final')) if continuation is not None else {}),
            progress_offset=self.steps, progress_total=sampling['total_steps'])
        if not torch.equal(sound, audio):
            raise ValueError('MPS refinement changed first-pass audio')
        metrics['sampling_passes'].append(second)
        return result, sound, metrics

    def close(self):
        shared = getattr(self, '_shared_residency', None)
        self._release_shared_weights()
        if self.residency is not None and self.residency is not shared:
            self.residency.close()
        self.residency = None
        if getattr(self, 'schedule_hook', None) is not None:
            self.schedule_hook.remove()
            self.schedule_hook = None
        self.specs.clear()
        self._ff_originals.clear()
        self._block_originals.clear()
        self.block_policy = None
        self.model = None
        self.attention = None
        self.closed = True
        gc.collect()
        self.backend.empty_cache()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

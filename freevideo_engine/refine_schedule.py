"""Exact independent LBH three-step clocks and pass-local modulation tables."""
from contextlib import contextmanager
import json
from pathlib import Path
import time

COMMUNITY = 'community-sigma3-v1'
VIDEO_SIGMAS = (0.9035, 0.6316, 0.3158, 0.)
# Upscaling a finished video: the community clocks scaled to start at 0.30, so
# three steps add detail at the larger size while the picture keeps its content.
UPSCALE = 'upscale-sigma3-v1'
UPSCALE_SIGMAS = (0.30, 0.2097, 0.1049, 0.)
KEEP_ROOM = 16 * 2**30
SIGMAS = {COMMUNITY: VIDEO_SIGMAS, UPSCALE: UPSCALE_SIGMAS}


def sigmas(schedule):
    if schedule not in SIGMAS:
        raise ValueError('Unsupported refinement schedule')
    return SIGMAS[schedule]


def schedulers(device, schedule=COMMUNITY):
    import torch
    from diffusers import MiniMaxH3Scheduler
    # Keep the leading 1.0 used by the verified community workflow. It is
    # initialization only: the three executed calls start at index one.
    sigma = torch.tensor((1.,) + sigmas(schedule), device=device, dtype=torch.float32)
    raw = sigma / (12. + (1. - 12.) * sigma)
    audio_sigma = 3. * raw / (1. + 2. * raw)
    video, audio = MiniMaxH3Scheduler(shift=12.), MiniMaxH3Scheduler(shift=3.)
    video.set_timesteps(device=device, sigmas=sigma)
    audio.set_timesteps(device=device, sigmas=audio_sigma)
    return video, audio


def timesteps(device, task, schedule=COMMUNITY):
    from .adaln import modality_timesteps
    video, audio = schedulers(device, schedule)
    return modality_timesteps(video.timesteps[1:], audio.timesteps[1:], task)


def room_to_keep():
    """Whether the tables (about 60 MB of host memory) may stay for the next video instead of being read for each one."""
    from .system import system_memory
    try:
        return system_memory()['available_bytes'] >= KEEP_ROOM
    except (OSError, RuntimeError, KeyError):
        return False


@contextmanager
def modulation(engine, schedule):
    """Swap only small constants; always restore the resident first-pass state."""
    if schedule is None:
        yield None
        return
    sigmas(schedule)
    import torch
    from .adaln import CachedModulation, ScheduleCursor, StepModulation, TableCache
    from .adaln_assets import restore_projections
    model = getattr(engine, 'transformer', None) or engine.model
    backend = getattr(engine, 'device_backend', None) or engine.backend
    device = backend.device
    modulation_type = StepModulation if torch.device(device).type == 'cuda' else CachedModulation
    previous_cursor = engine.cursor
    # Uncached modulation evaluates the same exact clocks directly.
    if previous_cursor is None:
        yield dict(schedule=schedule, table_cache_hits=0)
        return
    manifest = json.loads((Path(engine.cache) / 'manifest.json').read_text(encoding='utf-8'))
    from .weight_delta import NO_TABLE, tables_manifest
    change = getattr(engine, 'config', {}).get('weight_delta')
    task = getattr(engine, 'adaln_task', engine.task)
    times = timesteps(device, task, schedule)
    cursor = ScheduleCursor(times, previous_cursor.rows)
    fetch = getattr(engine, 'fetch_tables', True)
    cache = TableCache(engine.model_folder, manifest['source_id'], 3, task=task,
        manifest=tables_manifest(manifest, change), timesteps=times, channels=model.config.hidden_size, device='cpu', fetch=fetch)
    originals = []
    started, hits = time.perf_counter(), 0
    # Named by the weights and the clocks, so a table of other weights or another schedule is never taken for this one.
    key = json.dumps([str(engine.model_folder), cache.identity], sort_keys=True) if modulation_type is StepModulation else None
    held = vars(engine).get('refine_tables') or {}
    kept = held['tables'] if key is not None and held.get('key') == key else None
    try:
        if kept is not None:
            cursor, hits = held['cursor'], len(kept)
            cursor.reset()
            for block, table in zip(model.transformer_blocks, kept):
                originals.append((block, block.adaln_proj))
                block.adaln_proj = table
        with torch.no_grad():
            embeddings = None
            for index, block in enumerate(model.transformer_blocks if kept is None else ()):
                # Preserve the original tensors without keeping two schedules
                # resident on the GPU. Offloaders are outside this boundary.
                originals.append((block, block.adaln_proj.cpu()))
                values = cache.load(index, 3)
                if values is None and (change or {}).get('modulation'):
                    raise LookupError(NO_TABLE)
                if values is None:
                    from diffusers.models.transformers.transformer_minimax_h3 import MiniMaxH3AdaLayerNormModulation
                    if embeddings is None:
                        embeddings = [model.time_embedder(model.time_proj(t).to(
                            model.time_embedder.linear_1.weight.dtype)) for t in times]
                    path = Path(engine.model_folder) / f'adaln/{index:02d}.safetensors'
                    if not path.is_file():
                        restore_projections(engine.model_folder, manifest)
                    prefix = f'transformer_blocks.{index}.adaln_proj.'
                    from .runtime import _load_safetensors
                    state = {k.removeprefix(prefix): v.to(device) for k, v in _load_safetensors(path).items()}
                    with torch.device('meta'):
                        projection = MiniMaxH3AdaLayerNormModulation(state['linear.weight'].shape[1], model.config.hidden_size)
                    projection.load_state_dict(state, strict=True, assign=True)
                    values = [projection(e) for e in embeddings]
                    cache.save(index, CachedModulation(values, cursor), producer_device=str(device))
                    del projection, state
                else:
                    hits += 1
                block.adaln_proj = modulation_type(values, cursor).to(device)
                del values
            del embeddings
        if not fetch and cache.placeholders:
            engine.table_placeholders.add(cache.root.name)
        engine.schedule_hook.remove()
        engine.cursor = cursor
        engine.schedule_hook = model.register_forward_pre_hook(cursor.before, with_kwargs=True)
        if kept is None and key is not None and hits == len(originals) and not cache.placeholders and room_to_keep():
            engine.refine_tables = dict(key=key, cursor=cursor, tables=[block.adaln_proj for block, _ in originals])
        yield dict(schedule=schedule, table_cache_hits=hits, seconds=time.perf_counter()-started,
                   table_identity=cache.identity)
    finally:
        # Clear all new tables before restoration, bounding GPU storage by the
        # larger of the two schedules rather than their combined size.
        for block, _ in originals:
            block.adaln_proj.cpu()
        for block, original in originals:
            block.adaln_proj = original.to(device)
        for table in cursor.blocks:
            table.now = None        # kept tables are in host memory only
        engine.schedule_hook.remove()
        engine.cursor = previous_cursor
        engine.schedule_hook = model.register_forward_pre_hook(previous_cursor.before, with_kwargs=True)

"""Other LoRAs, or another number of blocks on the card, for a video model that is already loaded.

The model's own weights stay where they are: on the card, locked in host memory, or in their files. Only the LoRA
branches of the blocks whose LoRA files differ are taken off and put on, and only the blocks that the new plan wants
elsewhere move. What results is what loading with the same request gives; a change that cannot be made raises, and one
that stopped half way leaves `engine.rebinding` set: the caller then loads a new engine."""
from itertools import chain
import json
from pathlib import Path

import torch

from . import model_folder


def _manifest(folder):
    return json.loads((Path(folder) / 'manifest.json').read_text(encoding='utf-8'))


def _files(manifest, lora):
    return {row['file']: row['sha256'] for row in manifest['groups'] if row['group'].startswith('lora/') == lora}


def _source(engine, manifest, cache, model, first):
    """The stream source loading builds for blocks `first` and up on the drive."""
    from .streamed_weights import SafetensorLayers
    count, refiners = len(engine.transformer.transformer_blocks), engine.stream_refiner_count
    streamed = range(first, count)
    paths = [model / 'root.safetensors'] if refiners else []
    paths += [model / f'blocks/{index:02d}.safetensors' for index in streamed]
    if not engine.config['adaln_cache']:
        paths += [model / f'adaln/{index:02d}.safetensors' for index in streamed]
    paths += [cache / spec['file'] for spec in manifest.get('online_lora', {}).get('blocks', {}).values()]
    source = SafetensorLayers(paths, [f'token_refiner.refiner_blocks.{index}.' for index in range(refiners)]
                              + [f'transformer_blocks.{index}.' for index in streamed],
                              host_views=True, host_view_reserve=engine.host_view_reserve_bytes)
    source.reads_delay_compute = engine.stream_weight_source.reads_delay_compute
    return source


def _tensors(layer):
    return [value for value in chain(layer.parameters(), layer.buffers()) if value.device.type != 'meta']


def _bytes(layers, wanted=lambda value: True):
    return sum(value.numel() * value.element_size() for layer in layers for value in _tensors(layer) if wanted(value))


def _locked(layers):
    return _bytes(layers, lambda value: value.device.type == 'cpu' and value.numel() and value.is_pinned())


def _pin_options(engine):
    return dict(headroom_bytes=engine.weight_cache_headroom_bytes, nonlocal_reserve_bytes=engine.nonlocal_reserve_bytes,
                commit_reserve_bytes=engine.gpu_commit_reserve())


def _lock_additions(engine, layer):
    """Lock the new branches of a layer whose weights are locked already. False: there is no room for them."""
    from .offload import _pin_reservation, cpu_weights, live_pin_capacity
    added = [value for _, value in cpu_weights(layer) if value.numel() and not value.is_pinned()]
    if not added:
        return True
    if live_pin_capacity(**_pin_options(engine)) < _pin_reservation([value.numel() * value.element_size() for value in added]):
        return False
    try:
        for value in added:
            value.data = value.pin_memory()
    except (RuntimeError, MemoryError):
        return False
    return True


def _off_the_card(engine, block, source, index, locked):
    """A block the card gives back: locked in host memory where the plan's allowance has room beside the `locked` bytes,
    else read when needed. Returns what it takes of the allowance, counted as loading does (_pin_reservation)."""
    from .offload import _pin_reservation, cpu_weights
    block.to('cpu')
    config, allowance = engine.config, None
    if config.get('pin_host_gb'):
        allowance = max(0, int(config['pin_host_gb'] * 1e9) - locked)
    if source is not None:
        engine.device_backend.prepare_streamed_layer(block, source, index, pin_budget_bytes=allowance or 0, **_pin_options(engine))
    elif allowance or config.get('pin_host_weights'):
        engine.device_backend.pin_layer_weights([block], max_bytes=allowance, **_pin_options(engine))
    sizes = {}
    for _, value in cpu_weights(block):
        if value.numel() and value.is_pinned():
            sizes[value.dtype] = sizes.get(value.dtype, 0) + value.numel() * value.element_size()
    return _pin_reservation(sizes.values())


def _onto_the_card(engine, block, index, cache, model, manifest):
    from .offload import cpu_weights
    from .runtime import _load_safetensors
    values = {}
    if hasattr(block, '_freevideo_streamed_layout'):
        files = [f'blocks/{index:02d}.safetensors'] + ([] if engine.config['adaln_cache'] else [f'adaln/{index:02d}.safetensors'])
        lora = manifest.get('online_lora', {}).get('blocks', {}).get(str(index))
        for file in files + ([lora['file']] if lora else []):
            values.update(_load_safetensors(model_folder.file(cache, model, file)))
        del block._freevideo_streamed_layout
    prefix = f'transformer_blocks.{index}.'
    for name, value in cpu_weights(block):
        if not value.numel():
            value.data = values[prefix + name]
    block.to(engine.device_backend.device)


@torch.no_grad()
def rebind(engine, cache, resident_blocks=None):
    from .lora_online import attach_block, branch_factors, detach_block
    from .offload import restream_layer
    from .runtime import _load_safetensors
    cache, config = Path(cache), engine.config
    if engine.closed or engine.parked is not None or engine.rebinding or config.get('fast_tier') is not None:
        raise RuntimeError('This engine keeps the LoRAs and the placement it was loaded with')
    before, after = _manifest(engine.cache), _manifest(cache)
    if _files(before, False) != _files(after, False):
        raise ValueError('Another model')
    folder = model_folder.find(cache, after)
    old, new = (manifest.get('online_lora', {}).get('blocks', {}) for manifest in (before, after))
    if bool(old) != bool(new) and not (config['inference_kernels'] and config['head_chunk'] and config['ff_chunk']):
        raise ValueError('LoRAs need the bounded inference path from the start')
    model = engine.transformer
    blocks, held = model.transformer_blocks, config['resident_blocks']
    wanted = held if resident_blocks is None else resident_blocks
    if not 0 <= wanted <= len(blocks):
        raise ValueError('More resident blocks requested than the model contains')
    sums = _files(before, True), _files(after, True)
    changed = [index for index in sorted({*old, *new}) if index not in old or index not in new
               or sums[0][old[index]['file']] != sums[1][new[index]['file']]]
    refiners = engine.offload_layers[:len(engine.offload_layers) - (len(blocks) - held)]
    source = engine.stream_weight_source
    # Another strength of the same LoRAs is another folder with the same files. They are read by path for as long as the
    # model is loaded, and only the folders used last are kept (online_lora_folders.prune): read from the one in use.
    if source is not None and (cache != Path(engine.cache) or wanted != held):
        source = _source(engine, after, cache, folder, wanted)
    locked = {layer: all(value.is_pinned() for value in _tensors(layer))
              for layer in engine.offload_layers if not hasattr(layer, '_freevideo_streamed_layout')}

    engine.rebinding = True
    for index in changed:
        part = model if index == 'root' else blocks[int(index)]
        if index in old:
            detach_block(part, index, before)
        if index in new:
            attach_block(part, index, cache, after, _load_safetensors, device=None)
    for factor, patch in branch_factors(model, after):
        factor.scale = patch['scale']
    if source is not engine.stream_weight_source:
        engine.stream_weight_source.release_host_views()
    layers = refiners + list(blocks)[wanted:]
    for index, layer in enumerate(layers):
        if hasattr(layer, '_freevideo_streamed_layout'):
            if source is not engine.stream_weight_source:
                restream_layer(layer, source, index)
        elif locked.get(layer) and not _lock_additions(engine, layer) and source is not None:
            engine.device_backend.unload_streamed_layer(layer, source, index)
    pinned = engine.pinned_host_allocated_bytes - engine.pinned_model_bytes + (_locked(layers) if held > wanted else 0)
    for index in range(wanted, held):
        pinned += _off_the_card(engine, blocks[index], source, len(refiners) + index - wanted, pinned)
    for index in range(held, wanted):
        _onto_the_card(engine, blocks[index], index, cache, folder, after)

    engine.stream_weight_source, engine.offload_layers = source, layers
    engine.resident_weight_bytes = _bytes(list(blocks)[:wanted])
    pinned = _locked(layers)
    engine.pinned_host_allocated_bytes = max(0, engine.pinned_host_allocated_bytes + pinned - engine.pinned_model_bytes)
    engine.pinned_model_bytes = pinned
    engine.cache, engine.model_folder = cache, folder
    engine.online_lora_root = new.get('root', {}).get('file')
    if after['source_id'] != before['source_id']:
        # LoRAs reach the text refiner too: what it made with the old ones is not used again.
        engine.refined_text_memo = {}
    config.update(online_lora=after.get('online_lora', {}).get('summary'), source_id=after['source_id'],
                  resident_blocks=wanted, resident_weight_bytes=engine.resident_weight_bytes, pinned_model_bytes=pinned,
                  pinned_host_allocated_bytes=engine.pinned_host_allocated_bytes)
    if changed or wanted != held:
        engine.device_backend.synchronize()
        engine.device_backend.empty_cache()
    engine.rebinding = False
    return dict(lora_blocks=len(changed), resident_blocks=[held, wanted])

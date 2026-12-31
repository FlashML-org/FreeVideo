"""Other LoRAs, or another number of blocks on the card, for a video model that is already loaded.

The model's own weights stay where they are: on the card, locked in host memory, or in their files. Only the LoRA
branches of the blocks whose LoRA files differ are taken off and put on, and only the blocks that the new plan wants
elsewhere move. What results is what loading with the same request gives; a change that cannot be made raises, and one
that stopped half way leaves `engine.rebinding` set: the caller then loads a new engine."""
from itertools import chain
import json
from pathlib import Path

import torch

from . import model_folder, shared_reading
from .torch_compat import empty_host_cache
from .weight_delta import ROOT, WeightDelta, blocks as delta_blocks, off_card, on_card


def _manifest(folder):
    return json.loads((Path(folder) / 'manifest.json').read_text(encoding='utf-8'))


def _files(manifest, lora):
    return {row['file']: row['sha256'] for row in manifest['groups'] if row['group'].startswith('lora/') == lora}


def _source(engine, manifest, cache, model, first):
    """The stream source loading builds for blocks `first` and up on the drive."""
    from .streamed_weights import SafetensorLayers
    count, refiners = len(engine.transformer.transformer_blocks), engine.stream_refiner_count
    streamed = range(first, count)
    weight_file = shared_reading.places(engine).entry
    paths = [weight_file('root.safetensors')] if refiners else []
    paths += [weight_file(f'blocks/{index:02d}.safetensors') for index in streamed]
    if not engine.config['adaln_cache']:
        paths += [weight_file(f'adaln/{index:02d}.safetensors') for index in streamed]
    paths += [cache / spec['file'] for spec in manifest.get('online_lora', {}).get('blocks', {}).values()]
    source = SafetensorLayers(paths, [f'token_refiner.refiner_blocks.{index}.' for index in range(refiners)]
                              + [f'transformer_blocks.{index}.' for index in streamed],
                              host_views=True, host_view_reserve=engine.host_view_reserve_bytes, beside_compute=True)
    source.reads_delay_compute = engine.stream_weight_source.reads_delay_compute
    return source


def _tensors(layer):
    return [value for value in chain(layer.parameters(), layer.buffers()) if value.device.type != 'meta']


def _bytes(layers, wanted=lambda value: True):
    return sum(value.numel() * value.element_size() for layer in layers for value in _tensors(layer) if wanted(value))


def _locked(layers):
    return _bytes(layers, lambda value: value.device.type == 'cpu' and value.numel() and value.is_pinned())


def given_back(engine, resident_blocks):
    """The locked bytes that a move of more blocks onto the card (`rebind`) gives back."""
    return _locked(list(engine.transformer.transformer_blocks)[engine.config['resident_blocks']:resident_blocks])


def _pin_options(engine):
    return dict(headroom_bytes=engine.weight_cache_headroom_bytes, nonlocal_reserve_bytes=engine.nonlocal_reserve_bytes,
                commit_reserve_bytes=engine.gpu_commit_reserve())


def _lock_additions(engine, layer):
    """Lock the new branches of a layer whose weights are locked already. False: there is no room for them."""
    from .offload import _pin_reservation, cpu_weights, live_pin_capacity
    from .residual import locked_copy
    added = [value for _, value in cpu_weights(layer) if value.numel() and not value.is_pinned()]
    if not added:
        return True
    if live_pin_capacity(**_pin_options(engine)) < _pin_reservation([value.numel() * value.element_size() for value in added]):
        return False
    try:
        for value in added:
            value.data = locked_copy(value)
    except (RuntimeError, MemoryError):
        return False
    return True


def _off_the_card(engine, block, source, index, number, locked):
    """Block `number`, which the card gives back: locked in host memory where the plan's allowance has room beside the
    `locked` bytes, else read when needed. Returns what it takes of the allowance, counted as loading does (_pin_reservation)."""
    from .offload import _pin_reservation, cpu_weights
    block.to('cpu')
    off_card(block, f'transformer_blocks.{number}', shared_reading.places(engine))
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
        for file in files:
            values.update(shared_reading.places(engine).load(file, _load_safetensors))
        if lora:
            values.update(_load_safetensors(cache / lora['file']))
        del block._freevideo_streamed_layout
    prefix = f'transformer_blocks.{index}.'
    for name, value in cpu_weights(block):
        if not value.numel():
            value.data = values[prefix + name]
    block.to(engine.device_backend.device)
    shared_reading.on_card(block)
    on_card(block)


@torch.no_grad()
def change_weights(engine, settings):
    """Another acceleration LoRA (weight_delta), or none. The layers that stay on the card give back the old one and take
    the new, also those that lie in host memory just now (parked, and not wanted there by the next plan: rebind gives
    them their place later); for the others only what is added on their way to the card changes. Raises, or leaves
    `engine.rebinding` set, when the engine is not to be used any more."""
    if engine.closed or engine.parked is not None or engine.rebinding or engine.config.get('fast_tier') is not None:
        raise RuntimeError('This engine keeps the weights it was loaded with')
    held = engine.config.get('weight_delta')
    if (settings or {}).get('modulation') != (held or {}).get('modulation') and engine.cursor is None:
        raise RuntimeError('This engine computes its modulation from the weights it was loaded with')      # no tables to change
    if settings is not None and held is not None and settings['sha256'] == held['sha256']:
        if settings.get('modulation') != held.get('modulation'):
            engine.config['steps'] = None       # only the sampling tables: set_sampling reads them before the next video
        engine.config['weight_delta'] = dict(settings)
        return dict(resident_layers=0)
    model, resident, layers = engine.transformer, 0, {}
    places = list(delta_blocks(model))
    if settings is not None:
        new = WeightDelta(settings['path'])      # read whole before the first block changes
        places, layers = new.places(model), new.layers
    engine.rebinding = True
    # By the plan, not by where the tensors are: a parked block that was not brought back still holds the change.
    keeps = [*(layer for name, layer in places if name in ROOT), *list(model.transformer_blocks)[:engine.config['resident_blocks']],
             *([] if engine.config['offload_refiner'] else model.token_refiner.refiner_blocks)]
    keeps = {id(layer) for layer in keeps}
    for name, layer in places:
        on = id(layer) in keeps
        if on:
            off_card(layer, name, shared_reading.places(engine))
            resident += name not in ROOT
        layer._freevideo_change = layers.get(name)
        if on:
            on_card(layer)
    engine.refined_text_memo = {}       # the text refiner's weights change too
    if (settings or {}).get('modulation') != (held or {}).get('modulation'):
        engine.config['steps'] = None   # its sampling tables are other ones: set_sampling reads them before the next video
    engine.config.pop('weight_delta', None)
    if settings is not None:
        engine.config['weight_delta'] = dict(settings)
    engine.device_backend.synchronize()
    engine.rebinding = False
    return dict(resident_layers=resident)


@torch.no_grad()
def rebind(engine, cache, resident_blocks=None, pin_host_gb=None):
    """`pin_host_gb`: what this request may lock in host memory; None: what the model was loaded with."""
    from .interval_heads import load as load_heads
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
    heads = load_heads(cache, after, _load_safetensors)

    engine.rebinding = True
    if pin_host_gb is not None:
        config['pin_host_gb'] = pin_host_gb
    unlocked = given_back(engine, wanted)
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
    shared_reading.places(engine).kept.plan(layers, len(blocks) - wanted, int(config.get('pin_host_gb', 0.) * 1e9))
    for index in range(wanted, held):
        pinned += _off_the_card(engine, blocks[index], source, len(refiners) + index - wanted, index, pinned)
    for index in range(held, wanted):
        _onto_the_card(engine, blocks[index], index, cache, folder, after)

    engine.stream_weight_source, engine.offload_layers = source, layers
    engine.resident_weight_bytes = _bytes(list(blocks)[:wanted])
    pinned = _locked(layers)
    engine.pinned_host_allocated_bytes = max(0, engine.pinned_host_allocated_bytes + pinned - engine.pinned_model_bytes)
    engine.pinned_model_bytes = pinned
    engine.cache, engine.model_folder = cache, folder
    engine.online_lora_root = new.get('root', {}).get('file')
    engine.interval_heads = heads
    if after['source_id'] != before['source_id']:
        # LoRAs reach the text refiner too: what it made with the old ones is not used again.
        engine.refined_text_memo = {}
    config.update(online_lora=after.get('online_lora', {}).get('summary'), source_id=after['source_id'],
                  resident_blocks=wanted, resident_weight_bytes=engine.resident_weight_bytes, pinned_model_bytes=pinned,
                  pinned_host_allocated_bytes=engine.pinned_host_allocated_bytes)
    if changed or wanted != held:
        engine.device_backend.synchronize()
        engine.device_backend.empty_cache()
    if unlocked:
        empty_host_cache(torch)     # else the allocator keeps those pages locked
    engine.rebinding = False
    return dict(lora_blocks=len(changed), resident_blocks=[held, wanted])

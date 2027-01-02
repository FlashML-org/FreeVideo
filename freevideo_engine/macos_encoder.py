"""Native H3 conditioning with bounded weight decoding for MPS.

Runs the FreeVideo text encoder module (``text_encoder``: tokenizer, layer-50
model, AWQ input smoothing and output contract, all authoritative). Quantized checkpoint storage stays on the host; MPS
executes FP32 model operations, as the native H3 text forward requests. This
entry point is isolated from the existing CUDA encoder worker.
"""
import gc
import json
import os
from pathlib import Path
import sys
import time
import types


def nvfp4_weight(weight, dtype, device, *, rows=128, row_range=None):
    """Decode original E2M1 storage in bounded rows using FP32 scale arithmetic."""
    import torch
    from .text_encoder.formats import unswizzle_block_scales
    if rows < 1 or weight._qdata.device.type != 'cpu':
        raise ValueError('MPS NVFP4 reader requires host storage and a positive row chunk')
    params, packed = weight._params, weight._qdata
    if getattr(params, 'transposed', False) or packed.dtype != torch.uint8 or packed.ndim != 2:
        raise ValueError('Unsupported NVFP4 storage layout')
    count, columns = packed.shape[0], packed.shape[1] * 2
    if columns % 16 or params.scale.numel() != 1:
        raise ValueError('Invalid NVFP4 scale geometry')
    if row_range is None:
        scales = unswizzle_block_scales(params.block_scale, count, columns // 16).float()
    else:
        from .backends.mps_nvfp4 import row_storage
        packed, scales = row_storage(weight, row_range)
        count = row_range[1] - row_range[0]
    lut = torch.tensor([0., .5, 1., 1.5, 2., 3., 4., 6., -0., -.5, -1., -1.5, -2., -3., -4., -6.])
    result = torch.empty((count, columns), dtype=dtype, device=device)
    for start in range(0, count, rows):
        part = packed[start:start + rows]
        indices = torch.stack((part >> 4, part & 15), dim=-1).long()
        decoded = lut[indices].reshape(len(part), -1, 16)
        # The reference decode multiplies block scale before tensor scale (formats.decode_nvfp4).
        decoded.mul_(scales[start:start + rows, :, None]).mul_(params.scale.float())
        result[start:start + rows].copy_(decoded.reshape(len(part), columns).to(dtype))
        del part, indices, decoded
    return result[:count if row_range is not None else params.orig_shape[0], :params.orig_shape[1]]


class _Hosted:
    """Marks parameters the layers read from host memory themselves, so streaming leaves them there."""
    def __init__(self, parameters):
        self.parameters = list(parameters)
        for parameter in self.parameters:
            parameter.stay_on_host = True

    def remove(self):
        for parameter in self.parameters:
            parameter.__dict__.pop('stay_on_host', None)


def install_weight_reader(encoder, backend, checkpoint, *, decoder=nvfp4_weight, pool_bytes=None):
    """Adapt only this encoder instance; never patch shared encoder code."""
    import torch
    from .text_encoder.layers import DenseLinear, Embedding, NVFP4Linear
    from .macos_encoder_linear import buffer_release, linear_bias, nvfp4_source, pool_scale, smooth
    from .encoder_checkpoint import release_mapped_pages
    from .system import system_memory
    handles, restores = [], []
    stats = dict(linear_calls=0, embedding_calls=0, largest_weight_bytes=0,
                 weight_decode_seconds=0., host_storage='original read-only checkpoint',
                 weight_decode_seconds_scope='Host read/decode/submit time; Metal completion is included in encoding elapsed time')
    release_buffers = buffer_release(backend, pool_scale(pool_bytes), lambda: system_memory()['available_bytes'], stats)
    def guard():
        if system_memory()['available_bytes'] >= 2**30:
            return
        # Buffers kept for the next slice count as used: they go back before the floor is judged.
        backend.empty_cache()
        if system_memory()['available_bytes'] < 2**30:
            raise MemoryError('MPS encoding reached the 1 GiB physical RAM emergency floor')
    def linear(module, input, *args, **kwargs):
        if input.device.type != 'mps' or input.dtype != torch.float32:
            raise ValueError('Native H3 encoder must execute FP32 operations on MPS')
        guard()
        tick = time.monotonic()
        input = smooth(module, input)
        if isinstance(module, NVFP4Linear):
            weight = decoder(nvfp4_source(module), input.dtype, input.device)
        else:
            weight = module.weight.data.to(device=input.device, dtype=input.dtype)
        bias = linear_bias(module, input.device, input.dtype)
        stats['weight_decode_seconds'] += time.monotonic() - tick
        stats['largest_weight_bytes'] = max(stats['largest_weight_bytes'], weight.numel() * weight.element_size())
        try:
            output = torch.nn.functional.linear(input, weight, bias)
            backend.synchronize()
            stats['linear_calls'] += 1
            return output
        finally:
            del weight, bias
            release_buffers()
            release_mapped_pages([checkpoint])
    def embedding(module, ids, dtype=None):
        guard()
        stats['embedding_calls'] += 1
        # The rows are looked up and decoded on the host (a few rows per prompt) in FP32.
        return Embedding.forward(module, ids, dtype or torch.float32)
    def patch_embedding(embed, pixels):
        c = embed.cfg
        x = pixels.view(-1, c.in_channels, c.temporal_patch_size, c.patch_size, c.patch_size).to(torch.float32)
        projection = embed.proj
        return torch.nn.functional.conv3d(
            x, projection.weight.data.to(device=x.device, dtype=x.dtype),
            projection.bias.data.to(device=x.device, dtype=x.dtype), stride=projection.kernel).view(-1, c.hidden_size)
    model = encoder.module.model
    if len(model.layers) != 50:
        raise ValueError('Expected the native H3 encoder truncated to layer 50')
    selected, hosted = [], []
    for module in encoder.module.modules():
        if isinstance(module, Embedding):
            function = embedding
        elif isinstance(module, (NVFP4Linear, DenseLinear)):
            function = linear
        else:
            continue
        selected.append((module, function))
        hosted.extend(module.parameters(recurse=False))
    for module, function in selected:
        restores.append((module, module.__dict__.get('forward')))
        module.forward = types.MethodType(function, module)
    embed = encoder.module.visual.patch_embed
    restores.append((embed, embed.__dict__.get('forward')))
    embed.forward = types.MethodType(patch_embedding, embed)
    handles.append(_Hosted(hosted))
    for index, layer in enumerate(model.layers):
        def progress(module, inputs, output, index=index):
            print(json.dumps(dict(event='encoder_layer', completed=index + 1, total=50)), flush=True)
        handles.append(layer.register_forward_hook(progress))
    from .macos_encoder_linear import install
    stats['projection_slices'], slice_handles = install(
        [module for module, function in selected if function is linear], model.layers,
        decoder=decoder, quantized_type=NVFP4Linear, backend=backend,
        guard=guard, release=lambda: release_mapped_pages([checkpoint]), reader_stats=stats,
        pool_bytes=pool_bytes, release_buffers=release_buffers)
    handles.extend(slice_handles)
    return stats, restores, handles


def encode(prompt, output, *, root, budget_bytes=3 * 2**30, reserve_bytes=2 * 2**30,
           library=None, checkpoint=None, weight_decoder='cpu', media=None, canvas=None, base=None,
           media_budget_bytes=None, allow_empty_prompt=False, first_pass=None):
    if sys.platform != 'darwin' or os.environ.get('PYTORCH_ENABLE_MPS_FALLBACK', '0') not in ('', '0'):
        raise RuntimeError('This encoder requires native Mac with CPU fallback disabled')
    if not isinstance(prompt, str) or not (prompt.strip() or allow_empty_prompt is True):
        raise ValueError('A nonempty prompt is required')
    if media_budget_bytes is not None and (type(media_budget_bytes) is not int or media_budget_bytes <= 0):
        raise ValueError('Native media encoding requires a positive byte allowance')
    from .media_request import task_for, TASKS, reference_stages
    if (media or {}).get('conditioning_info'):
        raise ValueError('Native encoding expects raw media, not preencoded conditioning information')
    # Same schedule as the CUDA encoder: references that stop guiding after some steps need the prompt encoded again
    # without them, one condition per boundary.
    stages = reference_stages(media) if media else []
    early = [dict(reference_index=i, early_steps=row['early_steps'])
             for i, row in enumerate((media or {}).get('references', [])) if 'early_steps' in row]
    early_reference = dict(version=1, early_steps=early, conditions=[]) if early else None
    task = task_for(stages[0][1] if early_reference else media or {})
    if task not in TASKS:
        raise ValueError('Unsupported native conditioning task')
    if task != 't2va' and (canvas is None or base is None):
        raise ValueError('Native media encoding requires the target canvas and H3 base')
    if weight_decoder == 'metal':
        from .backends.mps_nvfp4 import decode_weight as decoder
    elif weight_decoder == 'cpu':
        decoder = nvfp4_weight
    else:
        raise ValueError('Unknown native encoder weight decoder')
    root, output = Path(root), Path(output)
    import torch
    torch.set_num_threads(2)
    from .backends import get_backend
    backend = get_backend('mps')
    policy = backend.configure_budget(budget_bytes, reserve_bytes=reserve_bytes)
    started = time.monotonic()
    encoder = None
    handles, restores = [], []
    def release_encoder():
        nonlocal encoder
        for handle in handles:
            handle.remove()
        for module, original in restores:
            if original is None:
                module.__dict__.pop('forward', None)
            else:
                module.forward = original
        handles.clear()
        restores.clear()
        if encoder is not None:
            text_encoder.release(encoder)
        encoder = None
        gc.collect()
        backend.empty_cache()
    try:
        from . import text_encoder
        from .encoder_checkpoint import release_mapped_pages
        from .conditioning import to_cache
        if checkpoint is not None and not Path(checkpoint).is_file():
            raise FileNotFoundError('Selected encoder checkpoint is missing: ' + str(checkpoint))
        checkpoint = Path(checkpoint) if checkpoint else root / 'models/encoder/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors'
        if not checkpoint.is_file():
            candidates = list((root / 'models/encoder').rglob(checkpoint.name))
            if len(candidates) != 1:
                raise ValueError('Expected one installed native H3 encoder checkpoint')
            checkpoint = candidates[0]
        with torch.no_grad():
            normalized, vision_kwargs = None, {}
            if task != 't2va':
                from .media_encoding import prepare
                normalized, vision_kwargs = prepare(stages[0][1] if early_reference else media, canvas,
                                                    output.parent / 'media')
            print(json.dumps(dict(event='encoder_phase', stage='encoder_load')), flush=True)
            encoder = text_encoder.load(checkpoint)
            encoder._device = 'mps'   # compute device; weights stay in host memory and are read by the layers
            pool_bytes = policy['effective_allocator_limit_bytes']
            stats, restores, handles = install_weight_reader(encoder, backend, checkpoint, decoder=decoder,
                                                             pool_bytes=pool_bytes)
            from .macos_encoder_attention import install
            stats['attention'], attention_handles = install(encoder, pool_bytes)
            handles.extend(attention_handles)
            # Placement is handled by the instance reader; tokenization, forward
            # and output packing run through the text encoder module.
            print(json.dumps(dict(event='encoder_phase', stage='encoder_tokenize')), flush=True)
            from .media_encoding import engine_audio_tags
            tokens = text_encoder.tokenize(encoder, engine_audio_tags(prompt, vision_kwargs.get('minimax_ref_items')),
                                           images=vision_kwargs.get('images'),
                                           ref_items=vision_kwargs.get('minimax_ref_items'))
            release_mapped_pages([checkpoint])
            print(json.dumps(dict(event='encoder_phase', stage='encoder_compute')), flush=True)
            encoded = text_encoder.encode(encoder, tokens)
            backend.synchronize()
            value = to_cache(encoded, prompt, task=task)
            media_metrics = {}
            if early_reference is not None:
                # The loaded encoder and its weight reader are reused; tokens are made again because removing visual rows
                # alone would leave their features in the text.
                from .media_encoding import reference_options
                extra_started = time.monotonic()
                for step, stage_media in stages[1:]:
                    stage_options = reference_options(normalized, vision_kwargs, step)
                    stage_tokens = text_encoder.tokenize(encoder, engine_audio_tags(prompt, stage_options.get('minimax_ref_items')),
                                                         ref_items=stage_options.get('minimax_ref_items'))
                    release_mapped_pages([checkpoint])
                    print(json.dumps(dict(event='encoder_phase', stage='encoder_compute_reference')), flush=True)
                    stage_encoded = text_encoder.encode(encoder, stage_tokens)
                    backend.synchronize()
                    stage_task = task_for(stage_media)
                    stage_value = to_cache(stage_encoded, prompt, task=stage_task)
                    stage_value['task'] = stage_task
                    early_reference['conditions'].append(dict(start_step=step, value=stage_value))
                    del stage_encoded, stage_tokens, stage_options
                value['early_reference'] = early_reference
                media_metrics['early_reference_extra_encode_seconds'] = time.monotonic() - extra_started
            if normalized is not None:
                # Keep the same native vision/text contract, then release every
                # encoder reference before the independent input VAE is loaded.
                del encoded, tokens, vision_kwargs
                release_encoder()
                # Input VAEs have separate workspaces: re-admit after releasing
                # text weights, against the request's original capacity bound.
                # configure_budget also enforces live availability, the reserve
                # and Metal's recommendation; this never selects unlimited MPS.
                media_policy = backend.configure_budget(
                    budget_bytes if media_budget_bytes is None else media_budget_bytes,
                    reserve_bytes=reserve_bytes)
                from .macos_vdn import activate
                activate()
                from .media_encoding import encode_latents
                tick = time.monotonic()
                value.update(task=task, width=canvas['width'], height=canvas['height'])
                print(json.dumps(dict(event='encoder_phase', stage='media_vae', budget=media_policy)), flush=True)
                info = encode_latents(normalized, value, base, canvas, device='mps', first_pass=first_pass)
                backend.synchronize()
                media_metrics.update(conditioning_info=info, media_vae_seconds=time.monotonic() - tick,
                                     media_budget=media_policy,
                                     reference_trims=[row['trimmed'] for row in normalized if row.get('trimmed')])
            output.parent.mkdir(parents=True, exist_ok=True)
            temporary = output.with_suffix('.partial')
            print(json.dumps(dict(event='encoder_phase', stage='encoder_save')), flush=True)
            torch.save(value, temporary)
            temporary.replace(output)
            return dict(success=True, shape=list(value['prompt_embeds'].shape), output=str(output),
                elapsed_seconds=time.monotonic() - started, budget=policy, reader=stats,
                device_backend='mps', precision='NVFP4/AWQ storage; FP32 decoder and native FP32 H3 forward',
                weight_decoder=weight_decoder, **media_metrics,
                cpu_work=(('tokenization, selected embedding rows and scale layout' if weight_decoder == 'metal'
                           else 'tokenization, selected embedding rows, and explicit weight decoding')
                          + ('; media normalization and native vision position preparation' if normalized is not None else '')),
                cpu_operator_fallback=False)
    finally:
        release_encoder()

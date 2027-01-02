"""Shape-selected projection and token slices for the native Mac encoder.

Hooks the FreeVideo text encoder's own layers (``text_encoder.layers``: dense and NVFP4 linear layers, MLP).

No allocator queries or precision changes. The 3 GiB pool's explicit tensor
ledger reserves <1 GiB for surrounding H3 state, 256 MiB for MLP activations,
128 MiB for a projection (including its assembled output), and 256 MiB for
attention. These stages do not all overlap. The remaining space is headroom
for Metal; it is not a promise about undocumented kernel/driver allocations.
"""
import json
import math
import time
import types

FULL_LINEAR_MAX_BYTES = 128 * 2**20
LINEAR_WORKING_BYTES = 128 * 2**20
MLP_WORKING_BYTES = 256 * 2**20
# The limits above were sized for the 3 GiB trial pool. A larger live pool
# scales them by the same ratio; a smaller one keeps them as they are.
REFERENCE_POOL_BYTES = 3 * 2**30
# Released buffers the allocator may keep between two slices, so that the next slice takes the same ones: giving
# 128 MiB back to the system after every slice and asking for it again takes several times as long as the slice's own
# product. The MLP's share of the pool above (no more than one projection's buffers are kept while it is in use).
KEPT_BUFFER_BYTES = 256 * 2**20
# With less than this available in the system, nothing is kept: every slice gives its buffers back.
KEEP_ABOVE_AVAILABLE_BYTES = 2 * 2**30
# Output rows of one slice never drop below this, however large the assembled
# output is: one row per slice means one decode, fence and cache release each.
MIN_SLICE_ROWS = 256


def linear_bias(module, device=None, dtype=None):
    """A linear layer's bias, or None: the FreeVideo encoder's NVFP4 layers have no bias attribute at all (#1525)."""
    bias = getattr(module, 'bias', None)
    if bias is None:
        return None
    bias = getattr(bias, 'data', bias)
    return bias if device is None and dtype is None else bias.to(device=device, dtype=dtype)


def nvfp4_source(module):
    """The stored NVFP4 weight of a text encoder ``NVFP4Linear`` in the shape the host and Metal decoders read.

    ``_qdata`` is the packed [rows, columns / 2] uint8 weight, ``_params`` the block scales (cuBLAS tiled layout),
    the tensor scale and the logical shape. Nothing is copied."""
    from types import SimpleNamespace
    return SimpleNamespace(_qdata=module.weight.data, _params=SimpleNamespace(
        block_scale=module.weight_scale.data, scale=module.weight_scale_2.data,
        orig_shape=(module.out_features, module.in_features), transposed=False))


def smooth(module, input):
    """AWQ input smoothing: the layer's per-input-feature factor, applied in the activation's dtype."""
    factor = getattr(module, 'pre_quant_scale', None)
    return input if factor is None else input * factor.data.to(device=input.device, dtype=input.dtype)


def pool_scale(pool_bytes):
    if pool_bytes is None:
        return 1
    if type(pool_bytes) is not int or pool_bytes < 1:
        raise ValueError('Expected a positive encoder pool size')
    return max(1, pool_bytes // REFERENCE_POOL_BYTES)


def buffer_release(backend, pool, available, stats=None):
    """The call after a slice: gives the allocator's released buffers back when they are more than the share kept for the
    next slice, or when the system is short of memory. `available()`: the system's available bytes. `stats` counts the
    slices and the times all was given back: as many of both means that nothing was kept."""
    stats = {} if stats is None else stats
    stats.update(buffer_releases=0, buffers_given_back=0)
    def release():
        stats['buffer_releases'] += 1
        if backend.cached_bytes() > KEPT_BUFFER_BYTES * pool or available() < KEEP_ABOVE_AVAILABLE_BYTES:
            stats['buffers_given_back'] += 1
            backend.empty_cache()
    return release


def linear_plan(tokens, inputs, outputs, itemsize=4, *, packed_columns=None, packed_rows=None, pool=1):
    """Bound full output + decoded slab + packed/scales + slab result + bias.

    Packed geometry can include padding on the input axis. A result whose full
    output alone exceeds the budget still slices at least MIN_SLICE_ROWS output
    rows (or all outputs, if fewer) and reports the over-budget estimate in
    slice_working_bytes; minimum_slice_bytes is the theoretical one-row bound.
    """
    if min(tokens, inputs, outputs, itemsize) < 1:
        raise ValueError('Expected positive linear dimensions')
    columns = inputs if packed_columns is None else packed_columns
    if columns < inputs:
        raise ValueError('Packed columns cannot be smaller than the input')
    output = tokens * outputs * itemsize
    weight = (outputs if packed_rows is None else packed_rows) * columns * itemsize
    # NVFP4 upload: 1/2 byte per value + FP32 scale per 16 values.
    upload = 0 if packed_columns is None else columns // 2 + columns // 16 * 4
    per_row = columns * itemsize + upload + (tokens + 1) * itemsize
    scale = 4 if packed_columns is not None else 0
    floor = min(outputs, MIN_SLICE_ROWS)
    rows = min(outputs, max(floor, (LINEAR_WORKING_BYTES * pool - output - scale) // per_row))
    full = weight + output <= FULL_LINEAR_MAX_BYTES * pool
    return dict(tokens=tokens, inputs=inputs, outputs=outputs, itemsize=itemsize,
                decoded_weight_bytes=weight, output_bytes=output,
                full_weight_output_bytes=weight + output,
                mode='full' if full else 'sliced', output_rows=outputs if full else rows,
                slice_working_bytes=None if full else output + rows * per_row + scale,
                minimum_slice_bytes=output + per_row + scale)


def mlp_plan(tokens, hidden, intermediate, itemsize=4, pool=1):
    """Three simultaneous intermediate arrays plus two hidden-sized row arrays.

    The full assembled MLP output stays live across chunks. Linear workspace is
    counted separately, conservatively counting some output storage twice.
    """
    if min(tokens, hidden, intermediate, itemsize) < 1:
        raise ValueError('Expected positive MLP dimensions')
    output = tokens * hidden * itemsize
    per_row = (3 * intermediate + 2 * hidden) * itemsize
    budget = MLP_WORKING_BYTES * pool
    full = tokens * per_row <= budget
    rows = min(tokens, max(1, (budget - output) // per_row))
    return dict(tokens=tokens, hidden=hidden, intermediate=intermediate, itemsize=itemsize,
                mode='full' if full else 'sliced', token_rows=tokens if full else rows,
                full_activation_bytes=tokens * per_row,
                slice_activation_bytes=None if full else output + rows * per_row,
                minimum_slice_bytes=output + per_row)


def sliced_linear(input, outputs, rows, load_weight, bias=None, *, synchronize=lambda: None,
                  release=lambda: None):
    """Each output dot product uses ALL input channels; never sum partial dots."""
    import torch
    if torch.is_grad_enabled():
        raise RuntimeError('Bounded encoder linear requires inference without gradients')
    if rows < 1:
        raise ValueError('Expected positive output row slice')
    output = input.new_empty((*input.shape[:-1], outputs))
    for start in range(0, outputs, rows):
        stop = min(outputs, start + rows)
        weight = part = local_bias = None
        try:
            weight = load_weight(start, stop)
            if bias is not None:
                local_bias = bias[start:stop].to(device=input.device, dtype=input.dtype)
            part = torch.nn.functional.linear(input, weight, local_bias)
            output[..., start:stop].copy_(part)
            synchronize()
        finally:
            del weight, part, local_bias
            release()
    return output


def sliced_mlp(input, rows, original, *, synchronize=lambda: None, release=lambda: None):
    """Keep the native MLP/AWQ expression and dtype for each token row slice."""
    import torch
    if torch.is_grad_enabled():
        raise RuntimeError('Bounded encoder MLP requires inference without gradients')
    if input.ndim != 3 or input.shape[0] != 1 or rows < 1:
        raise ValueError('Expected batch-one H3 MLP input and positive token rows')
    output = torch.empty_like(input)
    for start in range(0, input.shape[1], rows):
        part = None
        try:
            part = original(input[:, start:start + rows])
            output[:, start:start + rows].copy_(part)
            synchronize()
        finally:
            del part
            release()
    return output


class _Restore:
    """Also restore an active override if execution aborts before its post hook."""
    def __init__(self, module, attribute):
        self.module, self.attribute = module, attribute
        self.original = module.__dict__.get(attribute)

    def remove(self):
        if self.original is None:
            self.module.__dict__.pop(self.attribute, None)
        else:
            setattr(self.module, self.attribute, self.original)


def install(linears, layers, *, decoder, quantized_type, backend, guard, release, reader_stats,
            pool_bytes=None, release_buffers=None):
    """Select before the layer's forward looks up its projection/MLP callable.

    Below the thresholds do not assign anything: the weight reader's forward
    and the MLP's own forward remain intact. `release_buffers` runs after every slice (default: give all back). MLP selection occurs at the
    parent layer because Module reads its own forward before pre-hooks.
    """
    pool = pool_scale(pool_bytes)
    release_buffers = release_buffers or backend.empty_cache
    stats = dict(pool_scale=pool, linear_sliced_calls=0, linear_slices=0, mlp_sliced_calls=0, mlp_slices=0,
                 plans=[], full_linear_max_bytes=FULL_LINEAR_MAX_BYTES * pool,
                 linear_working_bytes=LINEAR_WORKING_BYTES * pool,
                 mlp_working_bytes=MLP_WORKING_BYTES * pool)
    handles, seen = [], set()

    def record(kind, selected):
        key = (kind, tuple(selected.values()))
        if key not in seen:
            seen.add(key)
            stats['plans'].append(dict(kind=kind, **selected))
            print(json.dumps(dict(event='encoder_' + kind + '_slices', **selected)), flush=True)

    def install_linear(module):
        # A module's forward is read before its pre-hooks run, so the selector is the forward itself: it
        # runs the forward the module had (the weight reader's, or the layer's own) below the thresholds.
        restore = _Restore(module, 'forward')
        original = module.forward
        quantized = isinstance(module, quantized_type)

        def forward(module, input, *args, **kwargs):
            import torch
            columns = module.weight.shape[1] * 2 if quantized else None
            selected = linear_plan(math.prod(input.shape[:-1]), module.in_features,
                                   module.out_features, input.element_size(), packed_columns=columns,
                                   packed_rows=module.weight.shape[0] if quantized else None,
                                   pool=pool)
            record('linear', selected)
            if selected['mode'] == 'full':
                return original(input, *args, **kwargs)
            if input.device.type != 'mps' or input.dtype != torch.float32:
                raise ValueError('Native H3 encoder must execute FP32 operations on MPS')
            guard()
            source = nvfp4_source(module) if quantized else module.weight.data
            input = smooth(module, input)

            def load(start, stop):
                tick = time.monotonic()
                weight = (decoder(source, input.dtype, input.device, row_range=(start, stop))
                          if quantized else source[start:stop].to(device=input.device, dtype=input.dtype))
                reader_stats['weight_decode_seconds'] += time.monotonic() - tick
                reader_stats['largest_weight_bytes'] = max(reader_stats['largest_weight_bytes'],
                    weight.untyped_storage().nbytes())
                stats['linear_slices'] += 1
                return weight

            def cleanup():
                release_buffers()
                release()

            stats['linear_sliced_calls'] += 1
            bias = linear_bias(module)
            result = sliced_linear(input, module.out_features, selected['output_rows'], load,
                                   bias, synchronize=backend.synchronize, release=cleanup)
            reader_stats['linear_calls'] += 1
            return result

        module.forward = types.MethodType(forward, module)
        handles.append(restore)

    def install_mlp(layer):
        mlp = layer.mlp
        original = mlp.forward
        restore = _Restore(mlp, 'forward')
        active = False

        def before(module, args, kwargs):
            nonlocal active
            x = args[0] if args else kwargs['x']
            selected = mlp_plan(math.prod(x.shape[:-1]), mlp.down_proj.out_features,
                                mlp.down_proj.in_features, x.element_size(), pool)
            record('mlp', selected)
            if selected['mode'] == 'full':
                return None

            def forward(module, input, chunk=None):
                stats['mlp_sliced_calls'] += 1
                stats['mlp_slices'] += (input.shape[1] + selected['token_rows'] - 1) // selected['token_rows']
                return sliced_mlp(input, selected['token_rows'], original,
                                  synchronize=backend.synchronize, release=release_buffers)

            mlp.forward = types.MethodType(forward, mlp)
            active = True

        def after(module, args, kwargs, output):
            nonlocal active
            if active:
                restore.remove()
                active = False

        handles.append(restore)
        handles.append(layer.register_forward_pre_hook(before, with_kwargs=True))
        handles.append(layer.register_forward_hook(after, with_kwargs=True, always_call=True))

    try:
        for module in linears:
            install_linear(module)
        for layer in layers:
            install_mlp(layer)
    except BaseException:
        for handle in handles:
            handle.remove()
        raise
    return stats, handles

"""Independent low-rank branches whose buffers follow the layer offloader."""
import contextlib
import itertools
import types

import torch
import torch.nn.functional as F

# Row tile of the down projection and the cap on the projections one layer call
# keeps (a rank-r projection of n rows is n * r values per bundle of branches).
TILE_ROWS = 512
SHARED_LIMIT_BYTES = 256 * 2**20
# The largest rank the fused kernel takes in one block, and so the most a bundle of several branches holds.
FUSED_RANK = 256
# Of the float32 sum of several bundles, where their projections are there already: more rows per kernel call for the
# narrow slice of a head group.
SUM_BYTES = 16 * 2**20
_shared = None


def attach_block(block, index, cache, manifest, load, device='cpu'):
    """Put the manifest's branches on one block, or on the parts outside the blocks ('root'). `device` None: each
    branch goes where its layer's weights are."""
    spec = manifest.get('online_lora', {}).get('blocks', {}).get(str(index))
    if not spec:
        return
    values = load(cache / spec['file'])
    prefix = f'transformer_blocks.{index}.' if index != 'root' else ''
    for name, patches in spec['modules'].items():
        module = block.get_submodule(name.removeprefix(prefix))
        branches = torch.nn.ModuleList()
        place = next(itertools.chain(module.parameters(), module.buffers())).device if device is None else device
        for number, patch in enumerate(patches):
            factor = torch.nn.Module()
            key = name + '._freevideo_lora.' + str(number)
            factor.register_buffer('a', values.pop(key + '.a').to(device=place))
            factor.register_buffer('b', values.pop(key + '.b').to(device=place))
            factor.scale, factor.rank = patch['scale'], factor.a.shape[0]   # A streamed layer's tensors are empty.
            branches.append(factor)
        module.add_module('_freevideo_lora', branches)
        original = module.forward
        def forward(self, value, old=original):
            return apply(self, value, old(value))
        forward.lora_branches = True
        module.forward = types.MethodType(forward, module)
    if values:
        raise ValueError('Unbound LoRA tensors')


def detach_block(block, index, manifest):
    """Take off what attach_block put on: each layer computes as if it never had a branch."""
    prefix = f'transformer_blocks.{index}.' if index != 'root' else ''
    for name in manifest['online_lora']['blocks'][str(index)]['modules']:
        module = block.get_submodule(name.removeprefix(prefix))
        if not getattr(vars(module).get('forward'), 'lora_branches', False):
            raise ValueError('The layer computes through something put on after its LoRAs: ' + name)
        del module.forward
        del module._freevideo_lora


def branch_factors(model, manifest):
    """[(factor, its patch)] for every branch the manifest lists; raises where the model has others."""
    found, listed = [], {}
    for index, spec in manifest.get('online_lora', {}).get('blocks', {}).items():
        for name, patches in spec['modules'].items():
            branches = getattr(model.get_submodule(name), '_freevideo_lora', None)
            if branches is None or [branch.rank for branch in branches] != [patch['rank'] for patch in patches]:
                raise ValueError('The model carries other LoRA branches: ' + name)
            found += zip(branches, patches)
            listed[name] = True
    if any(name.endswith('._freevideo_lora') and name.removesuffix('._freevideo_lora') not in listed
           for name, _ in model.named_modules()):
        raise ValueError('The model carries more LoRA branches')
    return found


@contextlib.contextmanager
def shared_down():
    """Compute the branches' down projections of one input once for a layer call.

    The head groups of an attention block all project the same input rows, and
    each applied the branches to its own channel slice, repeating the
    rows-by-A product once per group. Inside this context the product is
    computed on its first use, in the same row tiles as before, and the other
    groups read it. Only for groups that run in order on one stream.
    """
    global _shared
    previous, _shared = _shared, {'bytes': 0}
    try:
        yield
    finally:
        _shared = previous


def _bundles(branches):
    """The branches in their order, those whose ranks fit one kernel call together; one of a larger rank is by itself."""
    bundles, held = [], 0
    for branch in branches:
        rank = branch.a.shape[0]
        if not bundles or held + rank > FUSED_RANK:
            bundles.append([])
            held = 0
        bundles[-1].append(branch)
        held += rank
    return bundles


def _strength(bundle):
    """What the sum of a bundle is multiplied by. The largest of its strengths: equal ones then round no factor, and
    none of the others grows."""
    return bundle[0].scale if len(bundle) == 1 else max((branch.scale for branch in bundle), key=abs) or 1.


def _side_a(bundle, strength):
    """The down factors of a bundle as one matrix, each at its strength relative to the bundle's. Scaled here rather
    than in the projections: one small product per call, and what it rounds averages out over the width."""
    if len(bundle) == 1:
        return bundle[0].a
    return torch.cat([branch.a if branch.scale == strength else branch.a * (branch.scale / strength) for branch in bundle])


def _side_b(bundle, channels):
    if len(bundle) == 1:
        return bundle[0].b if channels is None else bundle[0].b[channels].contiguous()
    return torch.cat([branch.b if channels is None else branch.b[channels] for branch in bundle], dim=1)


def _down(bundle, strength, rows):
    """rows @ A in bounded row tiles, kept for the other head groups when it fits; else None."""
    cache = _shared
    key = id(bundle[0])
    if cache is not None:
        entry = cache.get(key)
        if entry is not None and entry[0] == rows.data_ptr() and entry[1] == rows.shape:
            return entry[2]
    z = None
    if cache is not None and len(rows) and rows.is_cuda and rows.dtype in (torch.bfloat16, torch.float16):
        size = len(rows) * sum(branch.a.shape[0] for branch in bundle) * rows.element_size()
        if cache['bytes'] + size <= SHARED_LIMIT_BYTES:
            a = _side_a(bundle, strength)
            first = F.linear(rows[:TILE_ROWS], a)
            z = first.new_empty((len(rows), first.shape[1]))
            z[:TILE_ROWS].copy_(first)
            for start in range(TILE_ROWS, len(rows), TILE_ROWS):
                z[start:start + TILE_ROWS].copy_(F.linear(rows[start:start + TILE_ROWS], a))
            cache['bytes'] += size
            cache[key] = (rows.data_ptr(), rows.shape, z)
    return z


def apply(module, raw, output, channels=None):
    """Add the module's branches to `output`, which is rounded once however many they are.

    Added one after the other, each would round the 16-bit output again, and a change smaller than its step would be
    lost: forty branches at a fortieth of the strength left little more than a third of what one leaves at the whole.
    Their factors are put side by side instead, so one projection yields the sum; ranks too large for that are summed
    in float32 first. A branch by itself is added straight to the output, with its own factors."""
    branches = getattr(module, '_freevideo_lora', None)
    if branches is None:
        return output
    rows = raw.reshape(-1, raw.shape[-1])
    target = output.reshape(-1, output.shape[-1])
    if not target.is_contiguous():
        raise ValueError('LoRA projection output must be contiguous')
    parts = []
    for bundle in _bundles(branches):
        strength = _strength(bundle)
        whole = _down(bundle, strength, rows) if channels is not None else None
        parts.append((whole, _side_a(bundle, strength) if whole is None else None, _side_b(bundle, channels), strength))
    step = TILE_ROWS
    if parts and all(whole is not None and whole.shape[1] <= FUSED_RANK for whole, *_ in parts):
        if len(parts) == 1:
            from .lora_kernels import up_add
            whole, _, b, strength = parts[0]
            up_add(whole, b, target, strength)
            return output
        step = max(TILE_ROWS, SUM_BYTES // (4 * target.shape[1]))
    # Bound workspace independently of the video/reference token count.
    for start in range(0, len(rows), step):
        result = target[start:start + step]
        total = result if len(parts) == 1 else result.to(torch.promote_types(result.dtype, torch.float32))
        for whole, a, b, strength in parts:
            z = whole[start:start + step] if whole is not None else F.linear(rows[start:start + step], a)
            if z.is_cuda and z.dtype in (torch.bfloat16, torch.float16) and z.shape[1] <= FUSED_RANK:
                from .lora_kernels import up_add
                up_add(z, b, total, strength)
            else:
                total.add_(F.linear(z, b).to(total.dtype), alpha=strength)
        if total is not result:
            result.copy_(total)
    return output


def quantized(module, raw, xq, xs):
    return apply(module, raw, module.forward_quantized(xq, xs, out_dtype=raw.dtype))

"""LoRAs kept beside a picture model's weights: each adds ``scale * B(A x)`` to a projection's output.

They are never merged: an int8 row cannot take a delta, and a BF16 one would round most of a small one away. And they are
added before the projection's output is rounded to BF16, not after: what a LoRA adds is often smaller than that rounding
step, and a rounded output plus less than half a step rounds back to itself, so the LoRA would do nothing exactly where it
is subtle.

A model's own module gives the layers its files may name (``known``: name -> (in, out)) and where each one's rows go
(``place``). The names come under a ``diffusion_model.``, ``transformer.`` or ``base_model.model.`` prefix, or in kohya's
flat ``lora_unet_...`` form. LoKr files (``lokr_w1`` and ``lokr_w2``, a Kronecker product) are applied without being
multiplied out.
"""
import math
import types
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import torch
import torch.nn.functional as F

from .qwen_lora import _ALPHA, _DOWN, _PREFIXES, _UP, LoraSet

TRAINING_ONLY = 'crepa_projector.'   # a trainer's helper layers, saved beside the LoRA; no part of drawing
BESIDE = 16384                       # rows multiplied at once where the LoRAs stand beside the weight
_LOKR = ('lokr_w1', 'lokr_w2', 'lokr_w1_a', 'lokr_w1_b', 'lokr_w2_a', 'lokr_w2_b')


def _bare(name):
    return next((name[len(prefix):] for prefix in _PREFIXES if name.startswith(prefix)), name)


def _split(key, flat):
    """(layer, 'down' | 'up' | 'alpha' | a LoKr part) of a tensor's name, or None when it is no part of a LoRA."""
    for kind, endings in (('down', _DOWN), ('up', _UP), ('alpha', _ALPHA), *((part, ('.' + part,)) for part in _LOKR)):
        for ending in endings:
            if key.endswith(ending):
                name = _bare(key[:-len(ending)])
                return flat.get(name, name), kind
    return None


def _parts(keys, known):
    """layer -> its tensors' names, or None when the file holds anything this model has no place for: a LoRA that is only
    partly applied draws a wrong picture without saying so."""
    flat, groups = {'lora_unet_' + name.replace('.', '_'): name for name in known}, {}
    for key in keys:
        if _bare(key).startswith(TRAINING_ONLY):
            continue
        part = _split(key, flat)
        if part is None or part[0] not in known:
            return None
        group = groups.setdefault(part[0], {})
        if part[1] in group:
            return None   # the same part under two names: one of them would be left out
        group[part[1]] = key
    # A trainer that joined q, k and v leaves their alphas behind.
    return {name: group for name, group in groups.items() if set(group) != {'alpha'}} or None


def _whole(sizes, side):
    """The size of a LoKr factor, given whole (``lokr_w1``) or as two (``lokr_w1_a``, ``lokr_w1_b``); None when it is neither."""
    whole, a, b = (sizes.pop(side + end, None) for end in ('', '_a', '_b'))
    if a is not None and b is not None and whole is None:
        return [a[0], b[1]] if len(a) == len(b) == 2 and a[1] == b[0] else None
    return whole if a is None and b is None else None


def _fits(sizes, wanted):
    if sizes.pop('alpha', []) not in ([], [1]):
        return False
    if 'down' in sizes or 'up' in sizes:
        down, up = sizes.pop('down', []), sizes.pop('up', [])
        return not sizes and len(down) == len(up) == 2 and down[0] > 0 and down[0] == up[1] and (down[1], up[0]) == wanted
    first, second = _whole(sizes, 'lokr_w1'), _whole(sizes, 'lokr_w2')
    return (not sizes and first is not None and second is not None and len(first) == len(second) == 2
            and (first[1] * second[1], first[0] * second[0]) == wanted)


class Header:
    """The header of a file that is not here yet, asked like the file: name -> shape. Its numbers are not known, so an alpha
    counts as one."""

    def __init__(self, shapes):
        self.shapes = shapes

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def keys(self):
        return list(self.shapes)

    def get_slice(self, key):
        return SimpleNamespace(get_shape=lambda: list(self.shapes[key]))

    def get_tensor(self, key):
        return torch.ones(min(math.prod(self.shapes[key]), 2))      # never as large as a header may say


def _open(path):
    if isinstance(path, Header):
        return path
    from safetensors import safe_open
    return safe_open(str(path), framework='pt', device='cpu')


def groups(handle, known):
    """layer -> its tensors' names, after the names and shapes are checked; None when they are not all this model's."""
    found = _parts(handle.keys(), known)
    if found is None or not all(_fits({kind: list(handle.get_slice(key).get_shape()) for kind, key in group.items()}, known[name])
                                for name, group in found.items()):
        return None
    # An alpha that is no number would make every value it touches one that is none.
    if not all(torch.isfinite(handle.get_tensor(group['alpha']).float()).all() for group in found.values() if 'alpha' in group):
        return None
    return found


def inspect(path, known):
    """Header-only check: ``dict(ok, reason)`` as ``qwen_lora.inspect_file`` gives it."""
    try:
        with _open(path) as handle:
            keys = list(handle.keys())
            if not keys:
                return dict(ok=False, reason='empty')
            if _parts(keys, known) is None:
                return dict(ok=False, reason='other-model')
            return dict(ok=True, reason=None) if groups(handle, known) else dict(ok=False, reason='shape')
    except Exception:
        return dict(ok=False, reason='unreadable')


def check(loras, known, unusable):
    """Say that a LoRA cannot be used before anything is loaded for it; only the files' headers are read."""
    for item in loras:
        with _open(item['path']) as handle:
            if groups(handle, known) is None:
                raise ValueError(unusable)


def key(loras):
    """What tells one choice of LoRAs from another: the files as they are now, and their strengths."""
    found = []
    for item in loras:
        stat = Path(item['path']).stat()
        found.append((str(item['path']), stat.st_size, stat.st_mtime_ns, float(item.get('strength', 1.))))
    return tuple(found)


def card_gib(loras):
    """Room the branches may take on the card: the files' size (twice what an FP32 file takes once read), or what they come to
    in BF16 when that is more: a LoKr factor saved as two is multiplied out as it is read, to many times its size."""
    return sum(max(Path(item['path']).stat().st_size, 2 * _values(item['path'])) for item in loras) / 2**30


def _values(path):
    """How many values a file's tensors come to once read, from its header."""
    count = 0
    with _open(path) as handle:
        shapes = {key: list(handle.get_slice(key).get_shape()) for key in handle.keys()}
    for key, shape in shapes.items():
        half = next((side for side in ('.lokr_w1', '.lokr_w2') if key.endswith((side + '_a', side + '_b'))), None)
        other = shapes.get(key[:-1] + 'b') if half and key.endswith('_a') else None
        if half is None:
            count += math.prod(shape)
        elif other and len(shape) == len(other) == 2:
            count += shape[0] * other[1]
    return count


class Low:
    """``b(a x)``, added to the layer's output columns from ``at`` on."""

    __slots__ = ('a', 'b', 'scale', 'at')

    def __init__(self, a, b, scale, at=0):
        self.a, self.b, self.scale, self.at = a, b, scale, at

    def __call__(self, rows):
        return F.linear(F.linear(rows.to(self.a.dtype), self.a), self.b)


class Joined:
    """Several ``Low`` of one place as one: their ranks side by side, so that forty files cost the layer little more than one."""

    __slots__ = ('a', 'b', 'scales', 'at')
    scale = 1.

    def __init__(self, a, b, scales, at):
        self.a, self.b, self.scales, self.at = a, b, scales, at

    def __call__(self, rows):
        return F.linear((F.linear(rows.to(self.a.dtype), self.a) * self.scales).to(self.b.dtype), self.b)


def join(entries):
    """``entries`` (layer -> branches) with the ``Low`` of one place in a layer joined; the others stay as they are. A down
    matrix several layers share (a fused q, k and v) stays shared. ``entries`` is emptied on the way: a layer's own parts go as
    its joined ones are made, so the card never holds all of it twice."""
    plan, uses = [], Counter()
    while entries:
        layer, branches = entries.popitem()
        places = {}
        for branch in branches:
            places.setdefault((branch.at, branch.b.shape[0]) if isinstance(branch, Low) else id(branch), []).append(branch)
        plan.append((layer, list(places.values())))
        uses.update(tuple(id(part.a) for part in parts) for parts in places.values() if len(parts) > 1)
    branches = places = branch = None
    joined, shared = {}, {}
    while plan:
        layer, groups = plan.pop()
        joined[layer] = kept = []
        while groups:
            parts = groups.pop(0)
            if len(parts) == 1:
                kept.extend(parts)
                continue
            names = tuple(id(part.a) for part in parts)   # these stay alive in ``plan`` for as long as another layer needs them
            if names not in shared:
                shared[names] = torch.cat([part.a for part in parts])
            uses[names] -= 1
            down = shared[names] if uses[names] else shared.pop(names)
            scales = torch.cat([torch.full((part.a.shape[0],), float(part.scale), device=part.a.device) for part in parts])
            kept.append(Joined(down, torch.cat([part.b for part in parts], 1), scales, parts[0].at))
    return joined


class Kron:
    """``first`` x ``second`` as one matrix, of whose rows ``size`` from ``start`` on are added from column ``at`` on."""

    __slots__ = ('first', 'second', 'scale', 'at', 'start', 'size')

    def __init__(self, first, second, scale, start, size, at=0):
        self.first, self.second, self.scale, self.start, self.size, self.at = first, second, scale, start, size, at

    def __call__(self, rows):
        inner = F.linear(rows.to(self.second.dtype).reshape(len(rows), self.first.shape[1], -1), self.second)
        return (self.first @ inner).flatten(1)[:, self.start:self.start + self.size]


def read(path, strength, known, place, device, unusable):
    """[(layer, branch)] in BF16 on ``device``, and their bytes. ``place(name)`` lists (layer, first row, rows, column) for a
    name whose rows belong to several layers, or to a part of one."""
    found, size = [], 0
    with _open(path) as handle:
        named = groups(handle, known)
        if named is None:
            raise ValueError(unusable)
        for name, group in sorted(named.items()):
            tensor = lambda kind: handle.get_tensor(group[kind])
            alpha = float(tensor('alpha')) if 'alpha' in group else None
            targets = place(name) or [(name, 0, known[name][1], 0)]
            if 'down' in group:
                a, b = kept = [tensor(kind).bfloat16().contiguous().to(device) for kind in ('down', 'up')]
                scale = strength * (1. if alpha is None else alpha / a.shape[0])
                made = [(layer, Low(a, b[start:start + rows], scale, at)) for layer, start, rows, at in targets]
            else:
                rank, factors = None, []
                for side in ('lokr_w1', 'lokr_w2'):
                    if side in group:
                        factors.append(tensor(side))
                    else:
                        left, right = tensor(side + '_a').float(), tensor(side + '_b').float()
                        rank = right.shape[0]
                        factors.append(left @ right)
                # Two whole factors have no rank, and the trainers then leave alpha out.
                scale = strength * (1. if alpha is None or rank is None else alpha / rank)
                first, second = kept = [value.bfloat16().contiguous().to(device) for value in factors]
                made = [(layer, Kron(first, second, scale, start, rows, at)) for layer, start, rows, at in targets]
            size += sum(value.numel() for value in kept) * 2
            found.extend(made)
    return found, size


@contextmanager
def _short_factors():
    """FP32 products whose factors all came from BF16 need no more of them than TF32 reads (10 bits after the point, where BF16
    has 7), and the sums stay FP32: as close to the exact product, in a third of the time."""
    switch = torch.backends.cuda.matmul
    before = switch.allow_tf32
    switch.allow_tf32 = True
    try:
        yield
    finally:
        switch.allow_tf32 = before


def _unrounded(module, rows):
    """``(first, last) -> FP32 output`` of a projection for those of ``rows``."""
    if not hasattr(module, 'weight_int8'):
        full, bias = module.weight.float(), None if module.bias is None else module.bias.float()
        if module.weight.dtype != torch.bfloat16 or rows.dtype != torch.bfloat16:
            return lambda first, last: F.linear(rows[first:last].float(), full, bias)

        def exact(first, last):
            with _short_factors():
                return F.linear(rows[first:last].float(), full, bias)
        return exact
    scales = module.weight_scale.reshape(-1)
    if hasattr(module, 'quantized'):   # the CUDA kernels
        from .int8_linear import ops
        values, steps = module.quantized(rows)
        return lambda first, last: ops().matmul((values[first:last], steps[first:last]), module.weight_int8, scales,
                                                module.bias, out_dtype=torch.float32)
    # An Apple GPU, or none: the rows of int8_linear, multiplied in FP32.
    prepared, weight, bias = module.prepared(rows, False), module.weight_int8.float(), module.bias

    def product(first, last):
        output = F.linear(prepared[first:last].float(), weight).mul_(scales)
        return output if bias is None else output.add_(bias)
    return product


def _beside(module, rows):
    """The projection of BF16 ``rows`` with its LoRAs in one BF16 product: their up matrices stand beside the weight, and what
    their down matrices make of the rows beside the rows. Such a product is summed in FP32 and rounded once, at its end, so
    nothing a LoRA adds is lost, and it costs the ranks more than the projection alone. The rows go ``BESIDE`` at a time, so
    a large picture is never held a second time whole."""
    ups = []
    for branch in module._qwen_lora:
        up = branch.b
        if up.shape[0] != module.out_features:   # some of the columns only
            up = F.pad(up, (0, 0, branch.at, module.out_features - branch.at - up.shape[0]))
        ups.append(up)
    weight = torch.cat([module.weight, *ups], 1)
    output = rows.new_empty(len(rows), module.out_features)
    for first in range(0, len(rows), BESIDE):
        part = rows[first:first + BESIDE]
        lows = [(F.linear(part, branch.a).float() * (branch.scales if isinstance(branch, Joined) else branch.scale)).to(rows.dtype)
                for branch in module._qwen_lora]
        output[first:first + BESIDE] = F.linear(torch.cat([part, *lows], 1), weight, module.bias)
    return output


def _all_bf16(module, rows):
    # How an Apple GPU sums a BF16 product is not known here: there each layer goes on in FP32.
    return (rows.device.type != 'mps' and not hasattr(module, 'weight_int8') and rows.dtype == module.weight.dtype == torch.bfloat16
            and all(isinstance(branch, (Low, Joined)) and branch.a.dtype == branch.b.dtype == torch.bfloat16
                    for branch in module._qwen_lora))


def _forward(module, value):
    rows = value.reshape(-1, value.shape[-1])
    if _all_bf16(module, rows):
        return _beside(module, rows).reshape(*value.shape[:-1], module.out_features)
    output = rows.new_empty(len(rows), module.out_features)
    unrounded = _unrounded(module, rows)
    for first in range(0, len(rows), module._lora_rows):
        last = first + module._lora_rows
        part = unrounded(first, last)
        for branch in module._qwen_lora:
            added = branch(rows[first:last])
            part[:, branch.at:branch.at + added.shape[1]].add_(added, alpha=branch.scale)
        output[first:last] = part
    return output.reshape(*value.shape[:-1], module.out_features)


class Branches(LoraSet):
    """The branches of a choice of LoRAs, on the card; ``attach`` and ``detach`` are the picture's to call."""

    rows = 4096   # at a time in FP32
    unusable = ''

    def place(self, name):
        """Where the rows of ``name`` go when that is not the layer of that name; see ``read``."""
        return None

    def __init__(self, loras, known, device):
        self.entries, self.bytes, self._wrapped = {}, 0, []
        for item in loras:
            found, size = read(item['path'], float(item.get('strength', 1.)), known, self.place, device, self.unusable)
            self.bytes += size
            for name, branch in found:
                self.entries.setdefault(name, []).append(branch)
        if len(loras) > 1:
            del found, branch   # the last file's: ``join`` lets go of every part as it is taken over
            self.entries = join(self.entries)

    def attach(self, model):
        for name, branches in self.entries.items():
            module = model.get_submodule(name)
            module._qwen_lora, module._lora_rows = branches, self.rows
            module.forward = types.MethodType(_forward, module)
            self._wrapped.append(module)
        return self

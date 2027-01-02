"""Output heads for each stretch of the sampling time, which an acceleration LoRA made by parallel decoding brings.

Such a LoRA has, beside its low-rank part, whole weights for the two last layers of the model (proj_out for the picture,
audio_proj_out for the sound), one set for each of N equal stretches of the unshifted time from noise to picture. Every head
gives the direction in its own stretch. A step that covers `block` of them runs the model once and goes along the mean of
their directions, each weighted by how far its stretch reaches in the shifted time; the picture and the sound have shifts of
their own, and so weights of their own. As the heads are linear, the mean of their weights gives the mean of what they say.

With 32 stretches and blocks of 4 the LoRA makes a video in 8 evenly spaced steps: step i, from 0, takes the stretches 4i to
4i + 3. A second pass at the last three noise levels of the first takes those of steps 5, 6 and 7. The LoRA was made to start
from these levels alone, so a step that starts anywhere else is refused, not made with a head that only comes near.

The step is known by the time the model is given, not by counting: a pass that goes on after saved steps, and a second pass
that begins in the middle, take the right heads by themselves. Only the weights the two layers compute with are other ones
during a pass; afterwards they have their own again. A LoRA without such heads changes nothing here.

PyTorch is loaded only by what works on the weights: the process that starts a request has none."""
from contextlib import contextmanager
import math

from .lora_check import HEADS, LAYOUT

SHAPES = {name: tuple(LAYOUT[name]) for name in HEADS}     # (outputs, inputs) of each layer
KEYS = tuple(name + part for name in HEADS for part in ('.weight', '.bias'))
COUNTS = ('pdd_num_steps', 'pdd_block_size')               # what the file's header calls the stretches and those of one step
NEAR = 1e-5     # the time of a step is a float32; the steps that are nearest to each other are a hundredth apart


def described(path):
    """What the header of this file says of its heads: {intervals, block, alpha}; None for a file without any.

    A file that has some of them, or says that it was made with them, has to have all: ValueError says what is wrong."""
    from .long_paths import io_path
    from .lora_check import read_header
    try:
        shapes, metadata = read_header(io_path(path))
    except ValueError:
        return None         # not a LoRA at all: preparing it says so
    stacked = any(len(shapes.get(key, ())) > (1 if key.endswith('.bias') else 2) for key in KEYS)
    if not stacked and not any(name in metadata for name in COUNTS):
        return None
    try:
        intervals, block = (int(metadata[name]) for name in COUNTS)
    except (KeyError, TypeError, ValueError):
        raise ValueError('This acceleration LoRA has output heads for parts of the sampling time and does not say which') from None
    if block < 1 or intervals < block or intervals % block:
        raise ValueError('The output heads of this acceleration LoRA do not divide into steps: %d in blocks of %d' % (intervals, block))
    for key in KEYS:
        name, _, part = key.rpartition('.')
        wanted = (intervals, *(SHAPES[name] if part == 'weight' else SHAPES[name][:1]))
        if key not in shapes:
            raise ValueError('This acceleration LoRA lacks its output heads: ' + key)
        if tuple(shapes[key]) != wanted:
            raise ValueError('The output heads of this acceleration LoRA have another size: %s is %s, not %s'
                             % (key, list(shapes[key]), list(wanted)))
    alpha = metadata.get('lora_alpha')
    if alpha is not None:
        try:
            alpha = float(alpha)
        except (TypeError, ValueError):
            alpha = math.nan
        if not math.isfinite(alpha):
            raise ValueError('The strength this acceleration LoRA states is not a number')
    return dict(intervals=intervals, block=block, alpha=alpha)


def check(said, *, steps, points=None, renoise=None, step_cache=None, step_rule=None, own_levels=True):
    """Raise for a way of sampling these heads were not made for. `own_levels`: a second pass takes levels of the first."""
    if steps * said['block'] != said['intervals']:
        raise ValueError('This acceleration LoRA makes a video in %d steps, not in %d' % (said['intervals'] // said['block'], steps))
    if points is not None:
        raise ValueError('This acceleration LoRA was made for evenly spaced steps')
    if renoise:
        raise ValueError('This acceleration LoRA gives the way to the next step, not the finished picture that new noise is put on')
    if step_rule is not None:
        raise ValueError('This acceleration LoRA gives the way to the next step, not the finished picture that a step rule starts from')
    if step_cache is not None:
        raise ValueError('A step cache would use the output of one step in another; this acceleration LoRA has an output of its own for each')
    if not own_levels:
        raise ValueError('This acceleration LoRA has output heads only for the noise levels of its own steps; '
                         'a second pass with it has to take the last of these')


def factors(row, targets, skipped):
    """The low-rank part of a LoRA with heads, as lora_cache.index_adapter lists that of any other.

    Every layer it names has to be one of `targets` ({layer: {shape}}, the INT8 linear layers). Only the time modulation
    of the blocks is none of them; it is noted in `skipped`, as its sampling tables hold it."""
    from .lora_names import _targets, adapter_keys, int8_skip_reason, resolve_target
    from .tensor_io import open_tensors
    found = []
    with open_tensors(row['path']) as source:
        pairs, whole = adapter_keys([key for key in source.keys() if key not in KEYS])
        if whole:
            raise ValueError('Unsupported tensor beside the output heads: ' + whole[0][1])
        for name, pair in pairs.items():
            if set(pair) != {'A', 'B'}:
                raise ValueError('Incomplete LoRA pair: ' + name)
            a, b = (list(source.get_slice(pair[side]).get_shape()) for side in 'AB')
            if len(a) != 2 or len(b) != 2 or a[0] != b[1] or a[0] <= 0:
                raise ValueError('Expected matching 2-D LoRA factors: ' + name)
            (target, split, swap), *more = _targets(name)
            target = resolve_target(target, targets)
            reason = int8_skip_reason(target, targets)
            if reason == 'modulation':
                skipped.append((reason, target))
                continue
            if reason or more or split is not None or swap or list(targets[target]['shape']) != [b[0], a[1]]:
                raise ValueError('LoRA target/shape incompatible with this model: ' + target)
            alpha = a[0] if row.get('alpha') is None else row['alpha']
            found.append(dict(pair, target=target, split=None, swap=False, scale=float(row['strength']) * alpha / a[0], file=row['path']))
    if len({patch['target'] for patch in found}) != len(found):
        raise ValueError('Adapter has overlapping patches for the same target; merge intent is ambiguous')
    return found


def tensors(row):
    """The heads of the file of this row, for the folder its low-rank part is prepared in."""
    import torch
    from .tensor_io import open_tensors
    said = described(row['path'])
    if said is None or any(said[name] != row['heads'][name] for name in row['heads']):
        raise ValueError('The output heads of this acceleration LoRA changed')
    if row['strength'] != 1:
        raise ValueError('An acceleration LoRA with output heads of its own is used at full strength')
    with open_tensors(row['path']) as source:
        found = {key: source.get_tensor(key).contiguous().clone() for key in KEYS}
    if not all(value.is_floating_point() and bool(torch.isfinite(value).all()) for value in found.values()):
        raise ValueError('The output heads of this acceleration LoRA have values that are not finite numbers')
    return found


def load(folder, manifest, read):
    """The heads a prepared LoRA folder holds, or None. `read` gives the tensors of a file."""
    said = manifest.get('online_lora', {}).get('heads')
    return None if said is None else Heads(read(folder / said['file']), said['intervals'], said['block'])


class Heads:
    def __init__(self, values, intervals, block):
        if set(values) != set(KEYS) or any(len(value) != intervals for value in values.values()):
            raise ValueError('Incomplete output heads of an acceleration LoRA')
        self.values, self.intervals, self.block = values, intervals, block

    def times(self, shift):
        """Where the stretches begin and end in the shifted time, from 0 (noise) to 1."""
        levels = [1 - n / self.intervals for n in range(self.intervals + 1)]
        return [1 - shift * level / (1 + (shift - 1) * level) for level in levels]

    def shares(self, step, shift):
        """{stretch: its part of this step}: how far each reaches in the shifted time, of what the step covers."""
        begin, times = step * self.block, self.times(shift)
        whole = times[begin + self.block] - times[begin]
        return {n: (times[n + 1] - times[n]) / whole for n in range(begin, begin + self.block)}

    def step_at(self, time, shifts):
        """The step that begins where the model is given `time`, the lowest it is asked about: that of the picture or of the
        sound, whichever lags behind. Held references, a kept sound and the like are all nearer to the finished picture."""
        each = [self.times(shift)[:-1:self.block] for shift in shifts.values()]
        found = [step for step, begins in enumerate(zip(*each)) if abs(min(begins) - time) < NEAR]
        if len(found) != 1:
            raise ValueError('This acceleration LoRA has no output head for a step that begins at noise level %.4f' % (1 - time))
        return found[0]

    def of_step(self, step, shifts):
        """{layer: (weight, bias)} of this step."""
        import torch
        made = {}
        for name, shift in zip(HEADS, (shifts['video_shift'], shifts['audio_shift'])):
            shares = self.shares(step, shift)
            part = torch.tensor(list(shares.values()), dtype=torch.float64)
            made[name] = tuple(torch.tensordot(part, self.values[name + kind][min(shares):max(shares) + 1].double(), dims=1).float()
                               for kind in ('.weight', '.bias'))
        return made


@contextmanager
def sampling(engine, refine_schedule=None):
    """Compute each step of a pass with the heads of its stretches; gives the list of the steps they were taken for.

    None, and nothing done, for an engine whose LoRA has none."""
    heads = getattr(engine, 'interval_heads', None)
    if heads is None:
        yield None
        return
    from .step_cache import requested
    check(dict(intervals=heads.intervals, block=heads.block), steps=engine.steps, points=engine.raw_grid, renoise=engine.renoise,
          step_cache=requested(engine.config.get('step_cache')), step_rule=engine.step_rule, own_levels=refine_schedule is None)
    model, shifts, taken = engine.transformer, dict(engine.shifts), []
    layers = {name: getattr(model, name) for name in HEADS}
    own = {name: (layer.weight.data, layer.bias.data) for name, layer in layers.items()}
    for name, held in own.items():
        for value, kind in zip(held, ('.weight', '.bias')):
            if value.shape != heads.values[name + kind].shape[1:]:
                raise ValueError('The output heads of this acceleration LoRA do not fit this model: ' + name + kind)

    def before(_model, _args, kwargs):
        step = heads.step_at(float(kwargs['timestep'].min()), shifts)
        for name, made in heads.of_step(step, shifts).items():
            for tensor, value, held in zip((layers[name].weight, layers[name].bias), made, own[name]):
                tensor.data = value.to(held.device, held.dtype)
        taken.append(step)

    hook = model.register_forward_pre_hook(before, with_kwargs=True)
    try:
        yield taken
    finally:
        hook.remove()
        for name, layer in layers.items():
            layer.weight.data, layer.bias.data = own[name]

"""The fastest mode's output heads, modulation and replaced matrices, installed on one Engine's model.

Only that Engine's in-memory modules change; the weight files and every other
Engine are untouched. Modulation follows the 8-dimensional form of the pruned H3:
a time coordinate interpolated from a 1025-row table, a projection and a bias.
The adapter also replaces three whole matrices in each of the last four blocks, and
on the last step its features are kept for the pixel head (dwd_head), which runs
after the transformer is released.
"""
import hashlib
import json
import re
import types

import torch

from .fast_tier import ADAPTER, CONSTANTS, FILES, files
from .paths import installed_model_root
from .residual import locked_copy
from .tensor_io import open_tensors


class Clock(torch.nn.Module):
    """The time coordinates of the current forward, shared by every block."""

    def __init__(self, table):
        super().__init__()
        self.register_buffer('table', table)
        self.coordinates = None
        self.output = None

    def set(self, timestep):
        table = self.table
        position = timestep.to(table.device).float().clamp(0., 1.) * (len(table) - 1)
        lower = position.floor().long().clamp(max=len(table) - 2)
        self.coordinates = torch.lerp(table[lower], table[lower + 1], (position - lower).unsqueeze(1))
        self.output = None


class Modulation(torch.nn.Module):
    """One block's six modulation vectors. Buffers are named like the table steps they replace."""

    def __init__(self, clock, weight, bias):
        super().__init__()
        object.__setattr__(self, 'clock', clock)  # shared: owned by the model, not by each block
        self.register_buffer('step_weight', weight)
        self.register_buffer('step_bias', bias)

    def forward(self, temb):
        values = (self.clock.coordinates @ self.step_weight.t() + self.step_bias).to(torch.bfloat16)
        return values.view(-1, values.shape[-1] // 3).chunk(6, dim=-1)


def _rotate256(x):
    """The group-256 Hadamard of the ConvRot files (its own inverse): kron(H4, H4) / 4 on each 16x16 group."""
    h4 = torch.tensor([[1, 1, 1, -1], [1, 1, -1, 1], [1, -1, 1, 1], [-1, 1, 1, 1]], dtype=torch.float32)
    h = torch.kron(h4, h4) / 4
    groups = x.reshape(x.shape[0], -1, 16, 16)
    return (h @ groups @ h).reshape(x.shape)


def _diffusers_name(key):
    key = re.sub(r'^blocks\.(\d+)\.attn\.out_proj\.', r'transformer_blocks.\1.attn.to_out.0.', key)
    key = re.sub(r'^blocks\.(\d+)\.mlp\.fc1\.', r'transformer_blocks.\1.ff.net.0.proj.', key)
    key = re.sub(r'^blocks\.(\d+)\.mlp\.fc2\.', r'transformer_blocks.\1.ff.net.2.', key)
    key = re.sub(r'^blocks\.(\d+)\.adaln_proj\.', r'transformer_blocks.\1.adaln_proj.', key)
    return (key.replace('final_layer.adaln_proj.linear.', 'norm_out.linear.').replace('final_layer.norm.weight', 'norm_out.norm.weight')
               .replace('final_layer.video_out.', 'proj_out.').replace('final_layer.audio_out.', 'audio_proj_out.'))


def adapter_tensors(path, wanted, kept=None, derived=None):
    """{diffusers name: tensor} of the adapter file for the names wanted(name) accepts.

    The INT8 ConvRot file names layers the original way and stores 44 matrices as int8
    with a per-row scale after the group-256 rotation; they come back as float16 (rows
    rotated back, fc1's halves in the diffusers [value; gate] order). Every other tensor
    in it is the BF16 file's, byte for byte. The low-rank factors are not read here.

    kept: the turned matrices an earlier call left on disk (fast_adapter_cache), by name, used instead of turning
    them again; derived, when given, collects those this call turned.
    """
    out = {}
    with open_tensors(path) as source:
        for key in source.keys():
            if key.endswith('.comfy_quant') or key.endswith('.weight_scale') or '.lora_' in key:
                continue
            name = _diffusers_name(key)
            if not wanted(name):
                continue
            if kept and name in kept:
                out[name] = kept[name]
                continue
            value = source.get_tensor(key)
            if value.dtype == torch.int8:
                value = _rotate256(value.float() * source.get_tensor(key + '_scale').float().reshape(-1, 1)).to(torch.float16)
                if '.mlp.fc1.' in key:
                    half = value.shape[0] // 2
                    value = torch.cat((value[half:], value[:half]))
                if derived is not None:
                    derived[name] = value
            out[name] = value
    return out


# A patch of the first picture this many times as large as those beside it after the last block may be drawn as an even square (left_large).
LEFT_LARGE = 1.2
TURNED_ROWS = 1024      # turned at a time where a matrix is read alone: some 100 MB beside it, not three times the matrix in float32


def turned_matrix(path, name):
    """One matrix as adapter_tensors gives it, turned some rows at a time: every row is turned by itself, so the bits
    are the same."""
    with open_tensors(path) as source:
        key = next(key for key in source.keys() if key.endswith('.weight') and '.lora_' not in key and _diffusers_name(key) == name)
        value = source.get_tensor(key)
        if value.dtype != torch.int8:
            return value
        scale = source.get_tensor(key + '_scale').float().reshape(-1, 1)
    out = torch.empty(value.shape, dtype=torch.float16)
    count = value.shape[0]
    half = count // 2 if '.mlp.fc1.' in key else 0      # its halves change places
    for start, end, to in ((half, count, 0), (0, half, count - half)):
        for at in range(start, end, TURNED_ROWS):
            rows = slice(at, min(end, at + TURNED_ROWS))
            turned = _rotate256(value[rows].float() * scale[rows]).to(torch.float16)
            out[to + at - start:to + at - start + turned.shape[0]] = turned
    return out


def as_bf16(value):
    """The matrix in BF16 in the memory it lies in: a second one of that size may be what is not there."""
    if value.dtype != torch.float16 or not value.is_contiguous():
        return value.to(torch.bfloat16)
    out = value.view(torch.bfloat16)
    for at in range(0, value.shape[0], TURNED_ROWS):
        out[at:at + TURNED_ROWS] = value[at:at + TURNED_ROWS].to(torch.bfloat16)
    return out


class TurnedOneByOne:
    """The named matrices for fast_adapter_cache.write, each turned as it is asked for and not kept."""

    def __init__(self, path, names):
        self.path, self.names = path, names

    def __iter__(self):
        return iter(self.names)

    def __getitem__(self, name):
        return turned_matrix(self.path, name)


def matrix_layout(path, names):
    """{name: a tensor without values} of these matrices when all of them are stored in INT8, or None."""
    with open_tensors(path) as source:
        found = {_diffusers_name(key): (source.get_slice(key).get_shape(), key + '_scale' in source.keys()) for key in source.keys()
                 if key.endswith('.weight') and '.lora_' not in key}
    if not names or any(name not in found or not found[name][1] for name in names):
        return None
    return {name: torch.empty(found[name][0], dtype=torch.float16, device='meta') for name in names}


# Whole matrices the adapter replaces: (its name, the module in a hybrid block).
REPLACED = (('attn.to_out.0', 'attn.orig.to_out.0'), ('ff.net.0.proj', 'ff.net.0.proj'), ('ff.net.2', 'ff.net.2'))


def left_large(sizes, grid):
    """The patches of the first picture, (row, column), that are far larger than those beside them after the last block.

    From the middle blocks on, a few patches of every video grow far larger than the rest and are back among them a few blocks later.
    One that is not back at the end is drawn as an even grey square of 32 x 32, for no later step is left to put it right. Squares
    were seen in the first picture only, which is one frame and not four; those that could be seen were 1.23 to 1.46 times the
    median of the patches beside them. A little that belongs in the picture comes to 1.2 as well: dwd_head.filled changes only
    what looks better for it. `sizes`: of each patch, before it is normed.
    """
    _, height, width = grid
    size = sizes[:height * width].view(height, width).float()
    around = size.new_full((height + 2, width + 2), float('nan'))
    around[1:-1, 1:-1] = size
    beside = torch.stack((around[:-2, 1:-1], around[2:, 1:-1], around[1:-1, :-2], around[1:-1, 2:])).nanquantile(.5, dim=0)
    return [tuple(at) for at in (size > LEFT_LARGE * beside).nonzero().tolist()]


class Features:
    """The last step's features for the pixel head: the final block's video rows, layer-normed and modulated."""
    ROWS = 4096         # normed at a time: 84 MiB in float32

    def __init__(self, clock, weight, bias, steps):
        self.clock, self.weight, self.bias, self.steps = clock, weight, bias, steps
        self.grid, self.count, self.hidden, self.value = None, 0, None, None
        self.large = []     # of the features kept last (left_large)

    def begin(self, grid):
        self.grid, self.count, self.hidden, self.value = grid, 0, None, None
        self.large = []

    def continued(self, steps):
        """The pass goes on after this many saved steps: the last step is still its last."""
        self.count = steps

    def keep_hidden(self, _module, _args, output):
        # With residual offload the block hands back its ResidualState; the model
        # takes the stream out of it and closes it before after_forward runs, so
        # keep the device tensor it holds now.
        from .residual import ResidualState
        self.hidden = output.tensor if isinstance(output, ResidualState) else output

    def after_forward(self, _module, _args, kwargs, _output):
        self.count += 1
        hidden, self.hidden = self.hidden, None
        if self.count < self.steps or self.grid is None:
            return
        hidden = hidden if torch.is_tensor(hidden) else hidden[0]
        hidden = hidden[0] if hidden.dim() == 3 else hidden
        rows = kwargs['video_indices']
        rows = rows[-self.grid[0] * self.grid[1] * self.grid[2]:]  # conditioning rows come first
        # The DWD norm takes the SiLU of the time coordinate, as in the measured runs.
        scale, shift = (torch.nn.functional.silu(self.clock.coordinates) @ self.weight.t() + self.bias).to(
            torch.bfloat16).chunk(2, dim=-1)
        # Off the GPU, so the transformer can be released before the head runs. Some rows at a time, each normed by itself:
        # the whole of a long video twice over in float32 is more than what is left of a small card beside the last block.
        value = torch.empty((rows.shape[0], hidden.shape[-1]), dtype=torch.bfloat16)
        sizes = torch.empty(rows.shape[0])
        for at in range(0, rows.shape[0], self.ROWS):
            some = rows[at:at + self.ROWS]
            steps = kwargs['timestep_indices'][some]
            stream = hidden[some].float()
            sizes[at:at + self.ROWS] = torch.linalg.vector_norm(stream, dim=-1)
            normed = torch.nn.functional.layer_norm(stream, (hidden.shape[-1],), None, None, 1e-5)
            del stream      # or it stands beside the two copies of what is normed
            normed = normed.to(torch.bfloat16)
            value[at:at + self.ROWS] = normed * (1. + scale[steps]) + shift[steps]
        self.value, self.large = value, left_large(sizes, self.grid)
        self.count = 0

    def take(self):
        value, grid, self.value = self.value, self.grid, None
        if value is None:
            raise RuntimeError('The fastest mode kept no features for its pixel head')
        return value, grid


class ReplacedLinear(torch.nn.Module):
    """One of the adapter's whole matrices, held outside the module's parameters and buffers.

    The block's own weights may be pinned, uploaded or streamed from the prepared files;
    these matrices are not in those files, so the offloader must not see them. On a
    resident block the weight lives on the GPU; on a streamed block it stays in host memory
    (pinned where there is room, room_to_lock) and goes up for each call, one matrix at a time.
    """

    def __init__(self, weight):
        super().__init__()
        self.in_features, self.out_features = weight.shape[1], weight.shape[0]
        object.__setattr__(self, 'held', weight)

    def forward(self, x):
        weight = self.held if self.held.device == x.device else self.held.to(x.device, non_blocking=True)
        return torch.nn.functional.linear(x, weight)


# Locked memory cannot be given back. With less than this free the matrices of streamed blocks stay in ordinary memory: the
# same values, copied to the card more slowly.
LOCK_SPARE_BYTES = 2 * 2**30


# All of them together once turned, and what the rest of the load and the steps need beside them.
MATRICES_BYTES, BESIDE_BYTES = 2.16e9, 1.5 * 2**30


def free_memory():
    """What is free now, inside this process's own limit; None when it cannot be read."""
    from .hardware import cgroup_capacity
    from .system import system_memory
    try:
        free = [system_memory()['available_bytes'], cgroup_capacity(include_reclaimable=True)[1]]
    except (OSError, RuntimeError, KeyError, ValueError):
        return None
    return min(value for value in free if value is not None)


def room_to_lock():
    """Whether the matrices, which lie in memory already, may be locked."""
    free = free_memory()
    return free is None or free >= LOCK_SPARE_BYTES


def room_to_hold():
    """Whether the matrices can lie in memory for the whole run. Where they cannot the load itself ran out of memory."""
    free = free_memory()
    return free is None or free >= MATRICES_BYTES + BESIDE_BYTES


def left_on_disk(device):
    """Whether the matrices are read for each use because this computer has no room to hold them. Said in the engine's log."""
    if not str(device).startswith('cuda') or room_to_hold():
        return False
    print(json.dumps(dict(event='fast_matrices_on_disk', available_bytes=free_memory())), flush=True)
    return True


class Runtime:
    lock = None         # room_to_lock(), asked once, at the first matrix that waits in host memory
    streamed = frozenset()          # names of the matrices that stay on the disk
    kept = None         # the file they are read from; without one they are turned for each use

    def __init__(self, device, *, stream_matrices=False):
        """stream_matrices: the whole matrices are read from the adapter for each use of their block (stream_block) and
        not held between, which replace_matrices then has none of. On an NVIDIA card that is so by itself where there is no
        room to hold them (room_to_hold); a block that stays on the card then keeps its own there."""
        # Resolved here so that requests and reports carry the mode and no local path.
        paths = files(installed_model_root())
        self.device, self.adapter = device, paths[ADAPTER]
        constants = paths[CONSTANTS]
        from . import fast_pack
        if not fast_pack.verified(constants, FILES[CONSTANTS][1]) and hashlib.sha256(constants.read_bytes()).hexdigest() != FILES[CONSTANTS][1]:
            raise ValueError('The fastest mode constants file changed')
        with open_tensors(constants) as source:
            self.bias = {key: source.get_tensor(key).float() for key in source.keys() if key.endswith('folded_bias')}
            table = source.get_tensor('time_embedder.table').float()
        self.clock = Clock(table.to(device))
        # Read once: opening the file for each of the fifty blocks is slow on Windows.
        names = self.names = {f'transformer_blocks.{index}.{name}.weight' for index in range(50) for name, _ in REPLACED}
        root = {'proj_out.weight', 'proj_out.bias', 'audio_proj_out.weight', 'audio_proj_out.bias', 'norm_out.norm.weight',
                'norm_out.linear.weight', 'norm_out.linear.bias', 'dwd_norm_out.linear.weight', 'dwd_norm_out.linear.bias'}
        self.streamed = set()
        stream_matrices = stream_matrices or left_on_disk(device)

        def wanted(name):
            if stream_matrices and name in names:
                self.streamed.add(name)
                return False
            return name in names or name in root or (
                name.startswith('transformer_blocks.') and '.adaln_proj.linear.' in name)
        # The turned matrices are kept on disk after the first time (not on a Mac: that path is left as it was).
        use_cache = str(device).startswith('cuda')
        name_key = kept = None
        if use_cache:
            # Only ever a speed-up: any failure here leaves the matrices to be turned as before.
            try:
                from . import fast_adapter_cache
                name_key = fast_adapter_cache.key(FILES[ADAPTER][1], (adapter_tensors, _rotate256, _diffusers_name),
                                                  self.adapter)
                if stream_matrices:
                    self.kept = self._kept_file(name_key)
                else:
                    kept = fast_adapter_cache.read(name_key) if name_key else None
            except Exception:
                name_key = kept = None
            use_cache = name_key is not None
        derived = {}
        tensors = adapter_tensors(self.adapter, wanted, kept, derived)
        if use_cache and derived:
            try:
                fast_adapter_cache.write_later(name_key, {**(kept or {}), **derived})
            except Exception:
                pass
        self.weights = {key: value.float().to(device) for key, value in tensors.items() if key.endswith('.adaln_proj.linear.weight')}
        # The two-step adapter brings its own modulation bias for its last four blocks; it wins over the folded one.
        self.own_bias = {key: value.float() for key, value in tensors.items()
                         if key.startswith('transformer_blocks.') and key.endswith('.adaln_proj.linear.bias')}
        self.matrices = {key: value for key, value in tensors.items() if key in names}
        self.root = {key: value for key, value in tensors.items() if key in root}
        self.features = Features(self.clock, self.root['dwd_norm_out.linear.weight'].float().to(device),
                                 self.root['dwd_norm_out.linear.bias'].float().to(device), None)

    def _kept_file(self, name_key):
        """The file with the turned matrices, made one by one where there is none yet; None when it cannot be kept."""
        from . import fast_adapter_cache
        if name_key is None:
            return None
        path = fast_adapter_cache.place(name_key)
        if path is None:
            with open_tensors(self.adapter) as source:
                names = {_diffusers_name(key) for key in source.keys()} & self.names
            layout = matrix_layout(self.adapter, names)
            if layout and fast_adapter_cache.write(name_key, TurnedOneByOne(self.adapter, names), layout=layout):
                path = fast_adapter_cache.place(name_key)
        return path

    def matrix(self, name):
        """One of the matrices that stay on the disk, in BF16."""
        if self.kept is not None:
            try:
                with open_tensors(self.kept) as source:
                    return as_bf16(source.get_tensor(name))
            except Exception:       # gone or damaged meanwhile: turned again
                self.kept = None
        return as_bf16(turned_matrix(self.adapter, name))

    def modulation(self, index):
        prefix = f'transformer_blocks.{index}.adaln_proj.'
        folded = self.bias.pop(prefix + 'folded_bias')
        bias = self.own_bias.pop(prefix + 'linear.bias', folded)
        return Modulation(self.clock, self.weights.pop(prefix + 'linear.weight'), bias.to(self.device))

    def replace_matrices(self, index, block, resident):
        """This block's whole matrices from the adapter (BF16, no bias, as in H3). None for most blocks.

        resident: the block is uploaded to the GPU (the matrices go there too); otherwise
        they wait in host memory, pinned where there is room, or on the disk (stream_block).
        """
        if self.streamed and not resident:
            return self.stream_block(index, block, 'cpu')
        replaced = 0
        for name, module_name in REPLACED:
            weight = self.matrices.pop(f'transformer_blocks.{index}.{name}.weight', None)
            if f'transformer_blocks.{index}.{name}.weight' in self.streamed:
                weight = self.matrix(f'transformer_blocks.{index}.{name}.weight')
            if weight is None:
                continue
            parent, _, leaf = module_name.rpartition('.')
            weight = weight.to(torch.bfloat16)
            if resident:
                weight = weight.to(self.device)
            elif torch.cuda.is_available():
                self.lock = room_to_lock() if self.lock is None else self.lock
                weight = locked_copy(weight) if self.lock else weight
            layer = ReplacedLinear(weight)
            owner = block.get_submodule(parent)
            if leaf.isdigit():
                owner[int(leaf)] = layer
            else:
                setattr(owner, leaf, layer)
            replaced += 1
        return replaced

    def stream_block(self, index, block, place=None):
        """replace_matrices for matrices that are only there while the block runs: read, turned and placed one after
        the other as at the start of a run, so their values are the same, and let go when the block is done.
        `place`: where they lie meanwhile, this device unless named; from host memory each goes up for its call, so the
        card holds no more than it did."""
        layers = {}
        for name, module_name in REPLACED:
            name = f'transformer_blocks.{index}.{name}.weight'
            if name not in self.streamed:
                continue
            parent, _, leaf = module_name.rpartition('.')
            owner = block.get_submodule(parent)
            old = owner.get_submodule(leaf)
            layers[name] = ReplacedLinear(torch.empty(old.out_features, old.in_features, device='meta'))
            if leaf.isdigit():
                owner[int(leaf)] = layers[name]
            else:
                setattr(owner, leaf, layers[name])

        def take(_module, _args):
            for name, layer in layers.items():
                weight = self.matrix(name)
                if weight.shape != (layer.out_features, layer.in_features):
                    raise ValueError('A matrix of the fastest mode has another shape: ' + name)
                object.__setattr__(layer, 'held', weight.to(place or self.device))

        def let_go(_module, _args, _output):
            for layer in layers.values():
                object.__setattr__(layer, 'held', None)
        if layers:
            block.register_forward_pre_hook(take)
            block.register_forward_hook(let_go, always_call=True)       # also when the block ends in an error
        return len(layers)

    def install_root(self, model):
        device = self.device
        source = self.root
        for name in ('proj_out', 'audio_proj_out'):
            module = getattr(model, name)
            for part in ('weight', 'bias'):
                parameter = getattr(module, part)
                parameter.data = source[f'{name}.{part}'].to(device, parameter.dtype)
        norm = model.norm_out
        norm.norm.weight.data = source['norm_out.norm.weight'].to(device, norm.norm.weight.dtype)
        norm.register_buffer('fast_weight', source['norm_out.linear.weight'].float().to(device))
        norm.register_buffer('fast_bias', source['norm_out.linear.bias'].float().to(device))
        self.root = None
        norm.linear = torch.nn.Identity()  # the 2688-dimensional projection this replaces
        clock = self.clock

        def forward(module, hidden, temb, indices):
            if clock.output is None:
                clock.output = (clock.coordinates @ module.fast_weight.t() + module.fast_bias).to(
                    torch.bfloat16).chunk(2, dim=-1)
            shift, scale = clock.output
            hidden = module.norm(hidden)
            return hidden * (1. + scale.index_select(0, indices)) + shift.index_select(0, indices)
        norm.forward = types.MethodType(forward, norm)
        model.add_module('fast_clock', clock)
        model.register_forward_pre_hook(lambda _, args, kwargs: clock.set(kwargs['timestep']), with_kwargs=True)

    def install_features(self, model, steps):
        """Keep the last step's features; registered after the root so the clock is set first."""
        self.features.steps = steps
        model.transformer_blocks[-1].register_forward_hook(self.features.keep_hidden)
        model.register_forward_hook(self.features.after_forward, with_kwargs=True)

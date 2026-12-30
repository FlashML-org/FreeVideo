"""What an acceleration LoRA changes in the prepared INT8 weights, as a file of its own.

The weights of the model stay on the drive and in memory as they are. What a LoRA makes of them was worked out beforehand
from the published BF16 weights, rounded to INT8 once, and only the difference is kept: added to a block when it arrives
on the card it gives the very bytes of the weights with the LoRA merged. INT8 wraps, so it can be taken away again.

The file is safetensors. For an INT8 tensor NAME:
  NAME.code   uint8, one byte a change of one, in the order of the tensor. byte >> 1 is the step from the place before
              (1 to 126; the first counts from -1), bit 0 says minus. 254 is a step of 126 without a change.
  NAME.at, NAME.by   int32 places and int8 values of the changes of more than one.
No place occurs twice, so the order in which a card writes them does not matter.
Any other tensor that differs (scales, some in BF16) is there whole under its own name.
It reaches the blocks, the text refiner and the layers around them (ROOT), so a whole other training of the model fits.

A LoRA that also changes the time modulation of the blocks names itself in the metadata (`modulation`): its sampling
tables are other ones, kept beside those of the prepared weights and found by that name (tables_manifest).
"""
import json
from pathlib import Path
import re

# PyTorch is loaded only by what works on the weights: every request reads `beside`, and the process that starts one has none.

FORMAT = 'freevideo-int8-delta-2'
SKIP, STEP = 254, 126
# The layers around the blocks. Their weights lie in root.safetensors, and they are always on the card.
ROOT = ('time_embedder', 'context_embedder', 'token_refiner.final_norm', 'proj_in', 'audio_proj_in', 'norm_out', 'proj_out', 'audio_proj_out')
NO_TABLE = 'This acceleration LoRA brings no sampling table for these steps'
# Bytes of code worked on at a time: what a card needs beside the block is about ten times this.
PART = 1 << 21
# Bytes a processor looks at in one go: they stay in its cache.
LOOK = 1 << 17


def encode(change):
    """The tensors of one changed INT8 tensor by suffix. `change`: new minus old, wrapped to int8."""
    import torch
    change = change.flatten()
    places = change.nonzero().squeeze(1)
    values = change[places]
    single = (values == 1) | (values == -1)
    many = ~single
    found = dict()
    if bool(many.any()):
        found['at'], found['by'] = places[many].int(), values[many].clone()
    places, values = places[single], values[single]
    del single, many
    if len(places):
        steps = torch.diff(places.int(), prepend=torch.full((1,), -1, dtype=torch.int32))
        skips = (steps - 1) // STEP
        ends = (skips + 1).cumsum(0) - 1
        code = torch.full((int(ends[-1]) + 1,), SKIP, dtype=torch.uint8)
        code[ends] = ((steps - skips * STEP) * 2 + (values < 0)).to(torch.uint8)
        found['code'] = code
    return found


def _reach(code):
    """How far one part of the code goes, on this thread alone.

    The changes of a model are some hundred tensors of a megabyte. PyTorch shares every step on them among its threads, and on a
    computer that does other work these wait for one another many times as long as one thread needs for all of it.
    """
    import numpy
    found = 0
    for begin in range(0, len(code), LOOK):
        part = code[begin:begin + LOOK]
        found += int((part >> 1).sum(dtype=numpy.uint32)) - int(numpy.count_nonzero(part >= SKIP))    # those count as STEP
    return found


def starts(code):
    """The place before each part of the code, so that parts can be worked on one at a time."""
    found, code = [-1] if len(code) else [], code.numpy()
    for begin in range(PART, len(code), PART):      # not the last part: nothing begins after it
        found.append(found[-1] + _reach(code[begin - PART:begin]))
    return found


def furthest(tensors, begins):
    """The last place a change reaches; raises for one before the tensor."""
    found = -1
    if 'code' in tensors:
        code = tensors['code'].numpy()
        found = begins[-1] + _reach(code[(len(begins) - 1) * PART:])
        if code.min() < 2:
            raise ValueError('Not a change of INT8 weights this version reads')
    if 'at' in tensors:
        places = tensors['at'].numpy()
        if places.min() < 0 or len(places) != len(tensors['by']):
            raise ValueError('Not a change of INT8 weights this version reads')
        found = max(found, int(places.max()))
    return found


def add(weight, tensors, begins, sign=1):
    """Add the change to the flat INT8 `weight` in place, or take it away with sign -1. Host tensors are copied over."""
    import torch
    code = tensors.get('code')
    if code is not None:
        for begin, part in zip(begins, code.split(PART)):
            part = part.to(weight.device, non_blocking=True)
            places = (part >> 1).clamp_(max=STEP).cumsum(0, dtype=torch.int32).add_(begin)
            one = ((part & 1).to(torch.int8) * -2 + 1).mul_(part != SKIP).mul_(sign)
            weight[places] = weight[places] + one
    if 'at' in tensors:
        places = tensors['at'].to(weight.device, non_blocking=True)
        weight[places] = weight[places] + tensors['by'].to(weight.device, non_blocking=True) * sign
    return weight


def base_of(metadata):
    """{group file: sha256} of the weights this change belongs to; the change added to any others would be noise."""
    if (metadata or {}).get('format') != FORMAT:
        raise ValueError('Not a change of INT8 weights this version reads')
    return json.loads(metadata['base'])


def for_weights(file, sha256, cache, tables=None):
    """The settings of an engine for this change: its file and hash. Raises before anything is loaded.

    `tables` names other sampling tables to run it with (tables_manifest), such as those of a mix of two sets of weights
    that differ in nothing else. They are a choice beside the change, so its file is the same with every one of them.

    A damaged file would add wrong numbers to the weights and nothing later could tell, so it must be the one with this
    hash."""
    from safetensors import safe_open
    from .long_paths import io_path
    from .media_request import digest_receipt
    file = io_path(Path(file).resolve())
    if not file.is_file():
        raise ValueError('The weight change is missing: ' + file.name)
    if digest_receipt(file) != sha256:
        raise ValueError('The weight change is damaged or another one: ' + file.name)
    with safe_open(str(file), framework='numpy') as opened:
        base, modulation = base_of(opened.metadata()), opened.metadata().get('modulation')
        if not modulation and any(name.startswith('time_embedder.') for name in opened.keys()):
            # The sampling tables of the blocks were made with the other one.
            raise ValueError('This change of the time embedding names no sampling tables')
    if base != _groups(json.loads(io_path(Path(cache) / 'manifest.json').read_text(encoding='utf-8'))):
        raise ValueError('This change belongs to other weights')
    if tables is None:
        return dict(path=str(file), sha256=sha256, **(dict(modulation=modulation) if modulation else {}))
    if not re.fullmatch('[0-9a-f]{64}', tables):
        raise ValueError('Sampling tables are named by a SHA-256')
    return dict(path=str(file), sha256=sha256, tables=tables, modulation=tables_name(tables, modulation))


def modulation(file, tables=None):
    """The name for_weights gives the sampling tables of this change, from its header alone; None where they are the model's own,
    or the file is not there: the video itself says so."""
    from .long_paths import io_path
    from .lora_check import read_header
    try:
        own = (read_header(io_path(file))[1] or {}).get('modulation')
    except (OSError, ValueError):
        own = None
    return tables_name(tables, own) if tables else own


def tables_name(tables, modulation=None):
    """What the tables of a mix are filed under. With a change that has a modulation of its own they must have been made
    for both, so they are named by both: a pair nobody made has no tables, and is refused instead of taking others."""
    from .adaln_assets import digest
    return digest([modulation, tables]) if modulation else tables


def same(one, other):
    """Whether two settings give the same weights and sampling tables, wherever the file lies."""
    return all((one or {}).get(name) == (other or {}).get(name) for name in ('sha256', 'modulation'))


def host_bytes(file):
    """What this change takes in host memory: it is read whole. 0 for a file that is not there, which for_weights reports."""
    from .long_paths import io_path
    try:
        return io_path(Path(file)).stat().st_size
    except OSError:
        return 0


def beside(manifest, settings):
    """The manifest as continuation.identity reads it: with this change the weights are other ones."""
    return manifest if settings is None else dict(manifest, weight_delta=':'.join(filter(None, (settings['sha256'], settings.get('tables')))))


def tables_manifest(manifest, settings):
    """The manifest as the sampling tables read it: with a change of the modulation they are those of other weights."""
    name = (settings or {}).get('modulation')
    if not name:
        return manifest
    from .adaln_assets import digest, projection_groups
    groups = [dict(row, sha256=digest([row['sha256'], name])) for row in projection_groups(manifest)]
    return dict(manifest, adaln_tables=[], adaln_sources=dict(manifest['adaln_sources'], groups=groups))


def _groups(manifest):
    return {row['file']: row['sha256'] for row in manifest['groups'] if not row['group'].startswith('lora/')}


class LayerChange:
    """What one layer's tensors become on the card, by their names in the layer."""

    def __init__(self, changes, whole):
        self.changes, self.whole = changes, whole
        self.sizes, self.reach, self._halves = {}, {}, None     # `reach`: the last place of each change, where it is known

    def bytes(self):
        return sum(part.nbytes for tensors, _ in self.changes.values() for part in tensors.values()) + sum(v.nbytes for v in self.whole.values())

    def half(self, names, second):
        """The part for the tensors whose names begin with one of `names` (`second`), or for all others."""
        if self._halves is None or self._halves[0] != names:
            self._halves = names, *(LayerChange(*({name: value for name, value in rows.items() if name.startswith(names) == part}
                                                  for rows in (self.changes, self.whole))) for part in (False, True))
        half = self._halves[1 + second]
        half.reach = self.reach
        if self.sizes and not half.sizes:       # checked as a whole, so its halves need not be
            half.sizes = {name: count for name, count in self.sizes.items() if name.startswith(names) == second}
        return half

    def _parts(self):
        for name, (tensors, _) in self.changes.items():
            for part, value in tensors.items():
                yield (name, part), value
        for name, value in self.whole.items():
            yield (name, None), value

    def room(self):
        """The bytes `staged` needs: every tensor starts at a multiple of 8."""
        return sum(-(-value.nbytes // 8) * 8 for _, value in self._parts())

    def staged(self, buffer):
        """The same change with its tensors copied into `buffer`, flat bytes that a card can read while this thread goes on.

        By this thread alone: torch shares a copy of a few megabytes among its threads, and on a computer that does other
        work they wait for one another, some 30 ms for what one thread does in 1; the first pass has no such time to spare.
        """
        import torch
        placed, at = {}, 0
        for key, value in self._parts():
            room = buffer[at:at + value.nbytes]
            room.numpy()[:] = value.contiguous().view(-1).view(torch.uint8).numpy()
            placed[key] = room.view(value.dtype)
            at += -(-value.nbytes // 8) * 8
        copy = LayerChange({name: ({part: placed[name, part] for part in tensors}, begins) for name, (tensors, begins) in self.changes.items()},
                           {name: placed[name, None] for name in self.whole})
        copy.sizes, copy.reach = self.sizes, self.reach
        return copy

    def check(self, flat):
        """No place outside of its tensor: on a card that would write into other memory, or stop the whole process."""
        if self.sizes == {name: value.numel() for name, value in flat.items()}:
            return
        for name, (tensors, begins) in self.changes.items():
            if (self.reach[name] if name in self.reach else furthest(tensors, begins)) >= flat[name].numel():
                raise ValueError('This change belongs to other weights')
        if any(flat[name].numel() != value.numel() for name, value in self.whole.items()):
            raise ValueError('This change belongs to other weights')
        self.sizes = {name: value.numel() for name, value in flat.items()}

    def put(self, flat):
        """`flat`: the layer's tensors by name as they are in the prepared weights, each a flat view; changed in place."""
        self.check(flat)
        for name, (tensors, begins) in self.changes.items():
            add(flat[name], tensors, begins)
        for name, value in self.whole.items():
            flat[name].copy_(value, non_blocking=True)

    def take(self, flat, original):
        """Back to the prepared weights; `original(name)` reads a tensor that was replaced whole."""
        for name, (tensors, begins) in self.changes.items():
            add(flat[name], tensors, begins, sign=-1)
        for name in self.whole:
            flat[name].copy_(original(name).view(-1), non_blocking=True)


def flat(layer, change):
    """The flat views of the tensors of a layer that this change reaches."""
    from itertools import chain
    found = {name: value.detach().view(-1) for name, value in chain(layer.named_parameters(), layer.named_buffers())
             if name in change.changes or name in change.whole}
    if len(found) != len(change.changes) + len(change.whole):
        raise ValueError('This change belongs to other weights')
    return found


class _Coming(LayerChange):
    """The change of a layer that another thread reads: whoever looks at it waits for this one, not for the file."""

    def __init__(self, found, reader):
        self.found, self.reader, self.sizes, self._halves = found, reader, {}, None

    changes = property(lambda self: self.found.result()[0])
    whole = property(lambda self: self.found.result()[1])
    reach = property(lambda self: self.found.result()[2])


class _Reader:
    """Threads that read ahead. They stop when nobody waits for a layer any more, such as after a load that was given up."""

    def __init__(self):
        from concurrent.futures import ThreadPoolExecutor
        import weakref
        self.threads = ThreadPoolExecutor(2, thread_name_prefix='freevideo-change')
        weakref.finalize(self, self.threads.shutdown, wait=False, cancel_futures=True)


class WeightDelta:
    """The file, read into host memory: it is small, and every block that streams needs its part at every step.

    Layer by layer, in the order a load brings them to the card. `ahead`: the caller goes on meanwhile and calls `read` before
    it counts on the memory that is left, or on the file being sound."""

    def __init__(self, path, ahead=False):
        from safetensors import safe_open
        from .long_paths import io_path
        path = io_path(Path(path))
        with safe_open(str(path), framework='numpy') as opened:      # also looks whether the file is as long as it says
            base_of(opened.metadata())
        with open(path, 'rb') as stream:
            start = int.from_bytes(stream.read(8), 'little')
            head = json.loads(stream.read(start))
        head.pop('__metadata__', None)
        rows = {}
        for key, about in sorted(head.items(), key=lambda row: row[1]['data_offsets']):
            begin, end = about['data_offsets']
            name, _, part = key.rpartition('.')
            code = name.endswith('.weight_int8') and part in ('code', 'at', 'by')
            layer, inner = self._split(name if code else key)
            rows.setdefault(layer, []).append((inner, part if code else None, about['dtype'], start + 8 + begin, end - begin))
        reader = _Reader()
        self.layers = {layer: _Coming(reader.threads.submit(self._layer, path, rows[layer]), reader)
                       for layer in sorted(rows, key=self._place)}
        if not ahead:
            self.read()

    @staticmethod
    def _place(layer):
        kind, _, index = layer.rpartition('.')
        order = {'token_refiner.refiner_blocks': 1, 'transformer_blocks': 2}
        return order.get(kind, 0), int(index) if kind in order else 0

    @staticmethod
    def _layer(path, rows):
        """Everything of one layer in one piece of memory, every tensor at a multiple of 8, flat."""
        import torch
        from .streamed_weights import _TORCH_DTYPES
        buffer = torch.empty(sum(-(-size // 8) * 8 for *_, size in rows), dtype=torch.uint8)
        room, at, parts, whole = memoryview(buffer.numpy()), 0, {}, {}
        with open(path, 'rb', buffering=0) as stream:
            for name, part, kind, begin, size in rows:
                stream.seek(begin)
                done = 0
                while done < size:
                    got = stream.readinto(room[at + done:at + size])
                    if not got:
                        raise ValueError('The weight change is cut short')
                    done += got
                value = buffer[at:at + size].view(getattr(torch, _TORCH_DTYPES[kind]))
                if part is None:
                    whole[name] = value
                else:
                    parts.setdefault(name, {})[part] = value
                at += -(-size // 8) * 8
        changes = {name: (tensors, starts(tensors['code']) if 'code' in tensors else []) for name, tensors in parts.items()}
        return changes, whole, {name: furthest(*change) for name, change in changes.items()}

    def read(self):
        """Waits until all of it is in memory; raises what went wrong with any layer."""
        for layer in self.layers.values():
            layer.found.result()

    @staticmethod
    def _split(key):
        found = re.match(r'((?:transformer_blocks|token_refiner\.refiner_blocks)\.\d+|' + '|'.join(map(re.escape, ROOT)) + r')\.(.+)$', key)
        if found is None:
            raise ValueError('A weight change does not reach this layer: ' + key)
        return found.groups()

    def bind(self, model):
        """Every layer carries its own part; whoever brings its weights to the card adds it (LayerOffloader, the engine)."""
        for name, layer in self.places(model):
            layer._freevideo_change = self.layers.get(name)

    def places(self, model):
        """blocks(model), after a look that it has every layer this reaches."""
        found = list(blocks(model))
        if not self.layers.keys() <= dict(found).keys():
            raise ValueError('This change belongs to other weights')
        return found


def blocks(model):
    for prefix, layers in (('token_refiner.refiner_blocks.', model.token_refiner.refiner_blocks),
                           ('transformer_blocks.', model.transformer_blocks)):
        for index, layer in enumerate(layers):
            yield prefix + str(index), layer
    held = dict(model.named_modules())
    for name in ROOT:
        if name in held:
            yield name, held[name]


def on_card(layer):
    """Give a layer that has just come to the card, with the prepared weights, its change."""
    change = getattr(layer, '_freevideo_change', None)
    if change is not None:
        change.put(flat(layer, change))


def layer_file(name):
    """The weight file that has the tensors of this layer."""
    kind, _, index = name.rpartition('.')
    return 'blocks/%02d.safetensors' % int(index) if kind == 'transformer_blocks' else 'root.safetensors'


def off_card(layer, name, places):
    """Take the change of a layer away again, on the card or off it."""
    change = getattr(layer, '_freevideo_change', None)
    if change is None:
        return
    change.take(flat(layer, change), lambda inner: places.tensor(layer_file(name), name + '.' + inner))

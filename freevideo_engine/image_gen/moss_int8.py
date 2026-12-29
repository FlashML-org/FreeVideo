"""The int8 ConvRot weights of MOSS-Image: Comfy-Org's DiT file and our own of the text encoder, read as they are.

The file keeps every matrix of the 42 blocks as int8 rows with one FP32 scale each (the q, k and v projections as one
fused ``qkv``) and the small parts (text blocks, modulation, embedders, norms) in BF16. A row carries its own scale, so
taking ``qkv`` apart by rows changes no value: ``FusedIndex`` names the bytes of each part inside the file, and the same
index serves a whole load and ``DiskLayerStream``.

The encoder's file holds the language model alone (no picture part, no output head). Its vocabulary, a gigabyte, never
goes to the card: ``FileVocabulary`` reads the rows of a prompt's words when it is encoded.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import torch

from .int8_linear import forget_activation  # noqa: F401  (moss_pipeline calls it here)
from .layer_stream import SafetensorsIndex, read_into, stored_tensors
from .qwen_weights import COMFY_ATTENTION_HINT, CONVROT_METADATA

FILE = 'moss_image_sft_int8_convrot.safetensors'
ENCODER_FILE = 'moss_qwen3.5_9b_text_int8_convrot.safetensors'
ENCODER_PREFIX = 'model.language_model.'
GROUP = 256
DTYPES = {torch.int8: 'I8', torch.float32: 'F32', torch.bfloat16: 'BF16'}
FUSED = ('q', 'k', 'v')


def find(folder):
    """The int8 file beside the transformer's configuration, or None when only the BF16 files are installed."""
    path = Path(folder) / 'transformer' / FILE
    return path if path.is_file() else None


def find_encoder(folder):
    """The int8 text encoder beside its configuration, or None."""
    path = Path(folder) / 'text_encoder' / ENCODER_FILE
    return path if path.is_file() else None


class FusedIndex(SafetensorsIndex):
    """Where each tensor of the prepared transformer lies in the int8 file: ``locate(name) -> (path, offset, length)``."""

    def __init__(self, path):
        path = Path(path)
        super().__init__(path.parent, {})
        with open(path, 'rb') as handle:
            size = int.from_bytes(handle.read(8), 'little')
            if not 2 <= size <= 100 << 20:
                raise ValueError('MOSS-Image int8: not a safetensors file: %s' % path)
            self.header = json.loads(handle.read(size))
            self.base = 8 + size
        self.header.pop('__metadata__', None)
        self.path = str(path)
        self.places = {}

    def text(self, key):
        begin, end = self.header[key]['data_offsets']
        if self.header[key]['dtype'] != 'U8' or not 0 < end - begin <= 4096:
            raise ValueError('MOSS-Image int8: %s is not a marker' % key)
        with open(self.path, 'rb') as handle:
            handle.seek(self.base + begin)
            return json.loads(handle.read(end - begin).decode('utf-8'))

    def place(self, name, key, shape, dtype, first=0):
        """``name`` is ``shape`` of ``dtype``, from row ``first`` of the file's ``key`` on."""
        entry = self.header.get(key)
        if entry is None:
            raise ValueError('MOSS-Image int8: %s is missing' % key)
        whole, shape = list(entry['shape']), list(shape)
        if entry['dtype'] != DTYPES[dtype] or whole[1:] != shape[1:] or first + shape[0] > whole[0]:
            raise ValueError('MOSS-Image int8: %s is %s %s, expected %s %s' % (key, entry['dtype'], whole, DTYPES[dtype], shape))
        row = dtype.itemsize
        for size in shape[1:]:
            row *= size
        begin, end = entry['data_offsets']
        if end - begin != row * whole[0]:
            raise ValueError('MOSS-Image int8: %s has the wrong length' % key)
        self.places[name] = self.path, self.base + begin + first * row, shape[0] * row

    def locate(self, key):
        return self.places[key]


def _sources(layers):
    """The file's quantized matrices: name -> the Linears its rows belong to, in the file's order."""
    for i in range(layers):
        prefix = 'layers.%d.proj.' % i
        yield prefix + 'qkv', [prefix + part for part in FUSED]
        for part in ('o', 'ffn_up_gate', 'ffn_down'):
            yield prefix + part, [prefix + part]


def prepare(transformer, path):
    """Put int8 projections in the place of the blocks' Linears (on meta) and return the file's index.

    A missing, extra or differently shaped tensor, or another quantization, is an error before anything is read."""
    from .int8_linear import ops
    index = FusedIndex(path)
    used, specs = set(), {}
    for source, targets in _sources(len(transformer.layers)):
        if source + '.comfy_quant' not in index.header or index.text(source + '.comfy_quant') != CONVROT_METADATA:
            raise ValueError('MOSS-Image int8: %s is not int8 ConvRot' % source)
        used.update(source + part for part in ('.comfy_quant', '.weight', '.weight_scale'))
        first = 0
        for target in targets:
            rows, width = transformer.get_submodule(target).weight.shape
            index.place(target + '.weight_int8', source + '.weight', (rows, width), torch.int8, first)
            index.place(target + '.weight_scale', source + '.weight_scale', (rows, 1), torch.float32, first)
            specs[target] = dict(storage='int8', convrot_group=GROUP, weight_shape=[rows, width], scale_shape=[rows, 1])
            first += rows
        if index.header[source + '.weight']['shape'][0] != first or index.header[source + '.weight_scale']['shape'][0] != first:
            raise ValueError('MOSS-Image int8: %s has more rows than its projections' % source)
    for i in range(len(transformer.layers)):
        # Comfy names the attention kernel it uses; the engine's own attention runs here.
        hint = 'layers.%d.comfy_attention.config' % i
        if hint in index.header:
            if index.text(hint) != COMFY_ATTENTION_HINT:
                raise ValueError('MOSS-Image int8: %s is not known' % hint)
            used.add(hint)
    ops().install_cached_linears(transformer, specs, dict(kind='convrot', group=GROUP))
    for target in specs:
        # The model's own file asks a projection's weight for the dtype its input goes in.
        transformer.get_submodule(target).weight = SimpleNamespace(dtype=torch.bfloat16)
    for name, tensor in transformer.state_dict().items():
        if name not in index.places:
            index.place(name, name, tensor.shape, torch.float32 if name == 'rope.bands' else torch.bfloat16)
            used.add(name)
    extra = set(index.header) - used
    if extra:
        raise ValueError('MOSS-Image int8: unexpected tensors: %s' % sorted(extra)[:5])
    return index


class FileVocabulary(torch.nn.Module):
    """An embedding whose int8 rows stay in the file: a prompt's own words are read, scaled and turned back."""

    def __init__(self, index, name, rows, width, device):
        super().__init__()
        index.place(name + '.weight_int8', ENCODER_PREFIX + name + '.weight', (rows, width), torch.int8)
        index.place(name + '.weight_scale', ENCODER_PREFIX + name + '.weight_scale', (rows, 1), torch.float32)
        self.index, self.name, self.rows, self.width, self.device = index, name, rows, width, torch.device(device)

    def forward(self, ids):
        from .int8_linear import rotate
        words, place = torch.unique(ids.cpu(), return_inverse=True)
        if len(words) and not 0 <= int(words[0]) <= int(words[-1]) < self.rows:
            raise IndexError('MOSS-Image int8: a word outside the vocabulary')
        found = torch.empty(len(words), self.width, dtype=torch.int8)
        scales = torch.empty(self.rows, 1)
        path, offset, length = self.index.locate(self.name + '.weight_scale')
        read_into(path, offset, length, scales.view(torch.uint8).reshape(-1))
        path, offset, _ = self.index.locate(self.name + '.weight_int8')
        with open(path, 'rb') as handle:
            for row, word in enumerate(words.tolist()):
                handle.seek(offset + word * self.width)
                if handle.readinto(memoryview(found[row].numpy())) != self.width:
                    raise EOFError('short read from %s' % path)
        # The rotation is its own inverse.
        return rotate(found.float() * scales[words]).bfloat16()[place].to(self.device)


def prepare_encoder(language, path, device):
    """``prepare`` for the encoder's language model (on meta): its projections, its vocabulary, its norm. The rotary
    table is not in the file and stays the caller's."""
    from .int8_linear import ops
    index = FusedIndex(path)
    used, specs = set(), {}
    for key in sorted(index.header):
        if not key.endswith('.comfy_quant'):
            continue
        source = key[:-len('.comfy_quant')]
        if not source.startswith(ENCODER_PREFIX) or index.text(key) != CONVROT_METADATA:
            raise ValueError('MOSS-Image int8: %s is not int8 ConvRot' % source)
        used.update(source + part for part in ('.comfy_quant', '.weight', '.weight_scale'))
        target = source[len(ENCODER_PREFIX):]
        if target == 'embed_tokens':
            language.embed_tokens = FileVocabulary(index, target, *language.embed_tokens.weight.shape, device)
            continue
        try:
            rows, width = language.get_submodule(target).weight.shape
        except AttributeError:
            raise ValueError('MOSS-Image int8: unexpected tensors: %s' % source) from None
        index.place(target + '.weight_int8', source + '.weight', (rows, width), torch.int8)
        index.place(target + '.weight_scale', source + '.weight_scale', (rows, 1), torch.float32)
        specs[target] = dict(storage='int8', convrot_group=GROUP, weight_shape=[rows, width], scale_shape=[rows, 1])
    if not isinstance(language.embed_tokens, FileVocabulary):
        raise ValueError('MOSS-Image int8: the vocabulary is missing')
    ops().install_cached_linears(language, specs, dict(kind='convrot', group=GROUP))
    for name, tensor in language.state_dict().items():
        if name not in index.places:
            index.place(name, ENCODER_PREFIX + name, tensor.shape, torch.bfloat16)
            used.add(ENCODER_PREFIX + name)
    extra = set(index.header) - used
    if extra:
        raise ValueError('MOSS-Image int8: unexpected tensors: %s' % sorted(extra)[:5])
    return index


def read(index, name, like, device):
    """One tensor of ``like``'s shape and dtype, from the file to ``device``."""
    path, offset, length = index.locate(name)
    host = torch.empty(like.shape, dtype=torch.float32 if name == 'rope.bands' else like.dtype)
    read_into(path, offset, length, host.view(torch.uint8).reshape(-1))
    return host.to(device)


def load_small(transformer, index, device):
    """Everything outside the blocks, onto the card."""
    small = {name: read(index, name, tensor, device) for name, tensor in transformer.state_dict().items()
             if not name.startswith('layers.')}
    transformer.load_state_dict(small, strict=False, assign=True)


def load_layers(transformer, index, device, progress=None):
    """Every block, onto the card and to stay there."""
    count = len(transformer.layers)
    for i, layer in enumerate(transformer.layers):
        for name, tensor in stored_tensors(layer).items():
            owner, _, leaf = name.rpartition('.')
            module = layer.get_submodule(owner)
            value = read(index, 'layers.%d.%s' % (i, name), tensor, device)
            if leaf in module._buffers:
                module._buffers[leaf] = value
            else:
                module._parameters[leaf] = torch.nn.Parameter(value, requires_grad=False)
        if progress is not None:
            progress(i + 1, count)

"""Text encoder for the video model: structure, weight reading and tokenizing.

No ComfyUI code lives here (GPL-3.0 is not compatible with our Apache-2.0); the model structure and
tokenizer are written from Apache-2.0 upstreams. It holds no memory or device scheduling and no loaded-model table: where the weights live is decided by the
caller (the planner and resident-model manager) through `Encoder.place`.
"""

VERSION = 1  # bump when arithmetic or weight layout changes; resident keys use it
VISION_START = None  # filled when the tokenizer is written
VISION_END = None


def _bytes(tensor):
    import torch
    return tensor.reshape(-1).view(torch.uint8)


class Reader:
    """The weights one pass streams, read from the drive ahead of it (encoder_upload)."""

    def __init__(self, encoder, units, going, upload, target):
        self.encoder, self.units, self.going, self.upload, self.target = encoder, units, going, upload, target
        self.next = 0

    def arrive(self, unit, params):
        """Copies of `params` on the card, or None: copy them from host memory. The caller's stream makes the copies."""
        import torch
        if self.next >= len(self.units) or self.units[self.next] is not unit:
            return None
        index, self.next = self.next, self.next + 1
        if [id(p) for p in params] != [id(p) for p in self.going[index]]:
            return None
        sources = self.encoder._sources
        made = [torch.empty_like(sources[id(p)][1], device=self.target) for p in params]
        if not self.upload.take(index, {key: _bytes(tensor) for key, tensor in enumerate(made)}):
            return None
        if not self.encoder._arrived(self.upload, index, params, made):
            self.upload.failed = 'other bytes'          # this unit and the rest from host memory
            return None
        return made

    def close(self):
        self.upload.close()
        return dict(read_bytes=self.upload.read_bytes, cached_bytes=self.upload.cached_bytes, failed=self.upload.failed)


class Encoder:
    module = None      # torch.nn.Module (was clip.cond_stage_model)
    tokenizer = None   # was clip.tokenizer
    path = None
    _device = None     # where place() last put weights: 'cpu' or a cuda device string
    _sources = None    # {id(param): (param, tensor it had at load)}; the host copy place('cpu') re-points to
    _units = None
    streamed = None    # what the last pass read from the drive beside its work (Reader.close), None where it read nothing so
    file_kept = False   # weights since the last place() came through the file cache, as memory can hold the whole file

    # -- structure ------------------------------------------------------
    def _unit_list(self):
        """Placement units in the order they are filled: decoder layers, vision blocks, the remaining small
        parameters (vision stem and mergers), then the token embedding last. The embedding is looked up where
        it sits (a few rows per prompt), so keeping it in host memory costs nothing."""
        if self._units is None:
            model = self.module
            units = list(model.model.layers) + list(model.visual.blocks)
            embed = model.model.embed_tokens
            seen = {id(p) for u in units + [embed] for p in u.parameters()}
            rest = [p for p in model.parameters() if id(p) not in seen]
            self._units = units + ([rest] if rest else []) + [embed]
            self._sources = {id(p): (p, p.data) for p in model.parameters()}
        return self._units

    @staticmethod
    def _params(unit):
        return unit if isinstance(unit, list) else list(unit.parameters())

    def _size(self, params):
        return sum(int(p.data.nbytes) for p in params)

    def compute_device(self):
        import torch
        return torch.device(self._device or 'cpu')

    def model_bytes(self):
        return self._size(self.module.parameters())

    def device_bytes(self, device='cuda'):
        return sum(int(p.data.nbytes) for p in self.module.parameters() if p.data.device.type == str(device).split(':')[0])

    def on_device(self, device='cuda'):
        return self.device_bytes(device) >= self.model_bytes() > 0

    def pinned_bytes(self):
        return sum(int(p.data.nbytes) for p in self.module.parameters()
                   if p.data.device.type == 'cpu' and p.data.is_pinned())

    def host_bytes(self):
        """Private (non-mapped) host bytes this encoder holds."""
        from ..encoder_checkpoint import owns_readonly_tensor
        return sum(int(p.data.nbytes) for p in self.module.parameters()
                   if p.data.device.type == 'cpu' and not owns_readonly_tensor(p.data))

    def workspace_bytes(self, tokens, mode='whole'):
        """Activation memory this encode needs (short-text rule and block formula live here)."""
        from .. import encoder_workspace as ws
        size = tokens.input_size() if hasattr(tokens, 'input_size') else ws.input_size(tokens)
        return int(ws.formula(mode, size))

    # -- placement ------------------------------------------------------
    def place(self, device, *, budget_bytes=None, pin_bytes=None, check=None):
        """`device` may be 'cuda', 'cpu' or 'mps'. Idempotent, can grow or shrink. Moving down to CPU re-points parameters at their read-only
        source tensors and drops the device copies (no device-to-host copy). Stops on a layer boundary
        if `check` raises or on OOM, with device_bytes() true to the state reached. Returns a dict
        {placed, pinned, unreusable} in bytes; `unreusable` = parameters converted at load that have no
        reusable source tensor."""
        import torch
        from ..encoder_checkpoint import owns_readonly_tensor
        units = self._unit_list()
        kind = str(device).split(':')[0]
        if kind == 'cpu':
            for unit in units:
                if check is not None:
                    check()
                for p in self._params(unit):
                    src = self._sources[id(p)][1]
                    if p.data.device.type != 'cpu':
                        p.data = src
            self._device = 'cpu'
            drive = None
        else:
            target = torch.device(device)
            self._device, self.file_kept = str(target), False
            if budget_bytes is not None:
                # Shrink first: later units (the embedding, then the last layers) go back to their host source,
                # re-pointed with no copy, until the placed weights fit the budget.
                over = self.device_bytes(kind) - budget_bytes
                for unit in reversed(units):
                    if over <= 0:
                        break
                    for p in self._params(unit):
                        if p.data.device.type == kind:
                            over -= int(p.data.nbytes)
                            p.data = self._sources[id(p)][1]
            used = self.device_bytes(kind)
            going = []
            for unit in units:
                params = [p for p in self._params(unit) if p.data.device.type != kind]
                need = sum(int(self._sources[id(p)][1].nbytes) for p in params)
                if not params or budget_bytes is not None and used + need > budget_bytes:
                    continue            # keep filling with later, smaller units; stays on host
                going.append(params)
                used += need
            drive = self._put(going, target, check)
        pinned = 0
        if pin_bytes and kind != 'cpu':
            from ..residual import locked_copy
            for unit in units:
                for p in self._params(unit):
                    src = self._sources[id(p)][1]
                    if p.data.device.type == 'cpu' and not src.is_pinned() and pinned + src.nbytes <= pin_bytes:
                        if check is not None:
                            check()
                        try:
                            p.data = self._sources[id(p)][1] = locked_copy(src)
                        except RuntimeError:
                            break
                        pinned += int(src.nbytes)
        unreusable = sum(int(self._sources[id(p)][1].nbytes) for p in self.module.parameters()
                         if not owns_readonly_tensor(self._sources[id(p)][1]))
        return dict(placed=self.device_bytes(kind) if kind != 'cpu' else 0,
                    pinned=self.pinned_bytes(), unreusable=unreusable, **(dict(drive=drive) if drive else {}))

    def _put(self, going, target, check):
        """The parameters of these units go to `target`, in order, as far as there is room. Returns what came around the file
        cache, or None where every weight was copied from its view (encoder_upload)."""
        import torch
        ahead = self._ahead(going, target)
        try:
            for index, params in enumerate(going):
                if check is not None:
                    check()
                try:
                    made = None
                    if ahead is not None:
                        made = [torch.empty_like(self._sources[id(p)][1], device=target) for p in params]
                        if not ahead.take(index, {key: _bytes(tensor) for key, tensor in enumerate(made)}):
                            made = None
                        elif not self._arrived(ahead, index, params, made):
                            ahead.failed, made = 'other bytes', None        # this unit and the rest as before
                    if made is None:
                        made = [self._sources[id(p)][1].to(target) for p in params]
                except torch.OutOfMemoryError:
                    break
                for p, tensor in zip(params, made):
                    p.data = tensor
        finally:
            if ahead is not None:
                ahead.close()
        return None if ahead is None else dict(read_bytes=ahead.read_bytes, cached_bytes=ahead.cached_bytes, failed=ahead.failed)

    def _ahead(self, going, target):
        if target.type != 'cuda':
            return None
        from ..encoder_checkpoint import file_position
        from ..encoder_upload import upload
        units = []
        for params in going:
            sources = [self._sources[id(p)][1] for p in params]
            units.append([(key, file_position(self.path, source), int(source.nbytes)) for key, source in enumerate(sources)]
                         if self.path else [])
        if not units or any(position is None for unit in units for _, position, _ in unit):
            return None

        def kept():
            self.file_kept = True
        return upload(self.path, units, kept)

    def reader(self, inputs):
        """A Reader for the weights a pass over these inputs finds in host memory, or None (encoder_upload.upload says when)."""
        target = self.compute_device()
        if target.type != 'cuda':
            return None
        self._unit_list()
        units, going = [], []
        for unit in self.module.pass_units(inputs):
            params = [p for p in unit.parameters() if p.data.device.type != target.type]
            if params:
                units.append(unit)
                going.append(params)
        ahead = self._ahead(going, target)
        return None if ahead is None else Reader(self, units, going, ahead, target)

    def _arrived(self, ahead, index, params, made):
        """A few bytes of every read are the file's own, asked of the card."""
        import torch
        rows = ahead.samples(index)
        if not rows:
            return True
        there = torch.cat([_bytes(made[key])[start:start + size] for key, start, size in rows]).cpu()
        return torch.equal(there, torch.cat([_bytes(self._sources[id(params[key])][1])[start:start + size] for key, start, size in rows]))

    def trim(self):
        """Release staging buffers and temporary device memory; placed weights stay."""
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


def load(path, *, progress=None, check=None):
    """Build the encoder on the CPU from a safetensors file; weights stay mapped read-only."""
    from .loader import load_model
    encoder = Encoder()
    encoder.path = path
    encoder.module = load_model(path, progress=progress, check=check)
    return encoder


def tokenize(encoder, prompt, *, images=None, ref_items=None, image_edit=None):
    """Tokens of one request (``tokenizer.tokenize``); the encoder's own tokenizer when it has one."""
    from .tokenizer import tokenize as build
    return build(prompt, images=images, ref_items=ref_items, image_edit=image_edit, tokenizer=encoder.tokenizer)


def encode(encoder, tokens, *, mode='whole', chunk=None):
    """The layer-50 conditioning of ``tokens`` (the tokenizer's ``Tokens``, or a ready ``ModelInputs``): [(hidden [1, L, 5120], extra)].

    mode 'whole' runs the sequence at once; 'blocks' runs attention and MLPs in blocks of ``chunk`` tokens.
    The caller placed the encoder first (``place``); a layer left in host memory is streamed in during the
    pass. The output is BF16 on the compute device."""
    import torch
    if mode not in ('whole', 'blocks'):
        raise ValueError('mode must be whole or blocks')
    if mode == 'blocks':
        from ..encoder_workspace import LOW_MEMORY_CHUNK
        chunk = chunk or LOW_MEMORY_CHUNK
    else:
        chunk = None
    from .inputs import to_inputs
    inputs = to_inputs(tokens, encoder.module.config)
    encoder.streamed, source = None, encoder.reader(inputs)
    try:
        with torch.inference_mode():
            hidden = encoder.module(inputs, encoder.compute_device(), chunk=chunk, source=source)
    finally:
        if source is not None:
            encoder.streamed = source.close()
    extra = {} if inputs.tags is None else {'minimax_token_tags': inputs.tags}
    return [(hidden, extra)]


def release(encoder):
    """Implies trim; drops all references."""
    encoder.trim()
    encoder.module = None
    encoder.tokenizer = None
    encoder._units = encoder._sources = None

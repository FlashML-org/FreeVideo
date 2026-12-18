"""Text encoder for the video model: structure, weight reading and tokenizing.

No ComfyUI code lives here (GPL-3.0 is not compatible with our Apache-2.0); the model structure and
tokenizer are written from Apache-2.0 upstreams. It holds no memory or device scheduling and no loaded-model table: where the weights live is decided by the
caller (the planner and resident-model manager) through `Encoder.place`.
"""

VERSION = 1  # bump when arithmetic or weight layout changes; resident keys use it
VISION_START = None  # filled when the tokenizer is written
VISION_END = None


class Encoder:
    module = None      # torch.nn.Module (was clip.cond_stage_model)
    tokenizer = None   # was clip.tokenizer
    path = None
    _device = None     # where place() last put weights: 'cpu' or a cuda device string
    _sources = None    # {id(param): (param, tensor it had at load)}; the host copy place('cpu') re-points to
    _units = None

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
        else:
            target = torch.device(device)
            self._device = str(target)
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
            pinned = 0
            for unit in units:
                params = self._params(unit)
                if all(p.data.device.type == kind for p in params):
                    continue
                need = sum(int(self._sources[id(p)][1].nbytes) for p in params if p.data.device.type != kind)
                if budget_bytes is not None and used + need > budget_bytes:
                    continue            # keep filling with later, smaller units; stays on host
                if check is not None:
                    check()
                moved = []
                try:
                    for p in params:
                        if p.data.device.type != kind:
                            p.data = self._sources[id(p)][1].to(target)
                            moved.append(p)
                except torch.OutOfMemoryError:
                    for p in moved:
                        p.data = self._sources[id(p)][1]
                    break
                used += need
        pinned = 0
        if pin_bytes and kind != 'cpu':
            for unit in units:
                for p in self._params(unit):
                    src = self._sources[id(p)][1]
                    if p.data.device.type == 'cpu' and not src.is_pinned() and pinned + src.nbytes <= pin_bytes:
                        if check is not None:
                            check()
                        try:
                            p.data = self._sources[id(p)][1] = src.pin_memory()
                        except RuntimeError:
                            break
                        pinned += int(src.nbytes)
        unreusable = sum(int(self._sources[id(p)][1].nbytes) for p in self.module.parameters()
                         if not owns_readonly_tensor(self._sources[id(p)][1]))
        return dict(placed=self.device_bytes(kind) if kind != 'cpu' else 0,
                    pinned=self.pinned_bytes(), unreusable=unreusable)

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
    with torch.inference_mode():
        hidden = encoder.module(inputs, encoder.compute_device(), chunk=chunk)
    extra = {} if inputs.tags is None else {'minimax_token_tags': inputs.tags}
    return [(hidden, extra)]


def release(encoder):
    """Implies trim; drops all references."""
    encoder.trim()
    encoder.module = None
    encoder.tokenizer = None
    encoder._units = encoder._sources = None

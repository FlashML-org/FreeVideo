"""MOSS-Image sampling for the image worker: prompt -> text encoder -> DiT (50 steps, guided) -> VAE -> picture.

The model code is the file the model's repository ships (``pipeline_moss_image.py``, pinned by hash in the
install pack); this module only places the weights. Placement follows the card:

* DiT: Comfy-Org's int8 ConvRot file where it is installed (``moss_int8``), else the repository's BF16 files. Kept
  on the card when it fits (``plan``), else its 42 layers are read from the files per use
  (``layer_stream.DiskLayerStream``) and each layer serves the positive and the negative branch at once, so a
  guided step reads the weights once. Card use stays near 4 GiB, host memory near 4 GiB.
* Text encoder: the int8 file where it is installed, else the BF16 ones; loaded to the card for the prompt and dropped after it; read from disk per layer below
  ``ENCODER_RESIDENT_GIB``. (Keeping it between requests on a very large card is not done yet.) What it made of the
  last ``PROMPTS_KEPT`` prompts stays, so making more pictures of one prompt loads it once.
* VAE: float32, tiled decode.

Both placements give the same picture (layer streaming only changes where a layer lives while it runs).
"""
import importlib.util
import itertools
import json
import math
import sys
import time
from collections import OrderedDict
from pathlib import Path

DIT_RESIDENT_GIB = 16.
ENCODER_RESIDENT_GIB = 24.
STEPS = 50
GUIDANCE = 3.
SKIP_LAYERS = (22,)
LAYERS = 42
LAYER_GIB = 0.225   # one bf16 DiT layer
INT8_LAYER_GIB = 0.106
INT8_GIB = 5.05     # the whole int8 DiT, its bf16 parts included
INT8_ENCODER_GIB = 6.5   # the int8 encoder's layers; its vocabulary stays in the file
ENCODING_GIB = 1.5       # beside them while a prompt is encoded: more than it takes (0.4 with the BF16 files and a long prompt)
DECODING_GIB = 3.5       # the most the tiled decoding holds, what the allocator keeps for it included
KEEP_MARGIN_GIB = 1.5
PROMPTS_KEPT = 16   # encoded prompts a worker holds in host memory (a few MB each)
SIDE_MULTIPLE = 16
MIN_SIDE = 256


class Cancelled(Exception):
    pass


def fit_size(width, height):
    """The nearest sizes MOSS can draw: multiples of 16, each side at least MIN_SIDE, up to its most pixels."""
    from .image_model import MOSS, within_most
    return within_most(MOSS, *(max(MIN_SIDE, round(value / SIDE_MULTIPLE) * SIDE_MULTIPLE) for value in (width, height)))


def load_module(folder):
    """The model's own pipeline file, imported once under its repository name."""
    name = 'pipeline_moss_image'
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, str(Path(folder) / 'pipeline_moss_image.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def folder_key(folder):
    """Identity of the installed files: names, sizes and times of the weight files."""
    parts = []
    for path in sorted(Path(folder).rglob('*.safetensors')):
        stat = path.stat()
        parts.append((str(path.relative_to(folder)), stat.st_size, int(stat.st_mtime)))
    return tuple(parts)


def working_gib(width, height):
    """Card memory a picture's own values take beside the weights (measured with the BF16 files at 1, 4, 6 and 9 MP). The
    decoding takes the most, and stops growing at the size of one tile; the sampling is far below it at 4 MP, 1.9 GiB, and
    above it from about 6 MP on."""
    pixels = width * height / 1e6
    return min(max(DECODING_GIB, 1. + 0.45 * pixels), 0.3 + 2.4 * pixels)


def keep_layers(vram_gib, width, height, layers=LAYERS, layer_gib=LAYER_GIB):
    """How many DiT layers a streamed run keeps on the card: what the budget leaves after the picture's own working
    memory and a margin for the driver."""
    spare = float(vram_gib or 0) - working_gib(width, height) - KEEP_MARGIN_GIB
    return max(0, min(layers - 1, int(spare / layer_gib)))


def kept_indices(count, layers=LAYERS):
    """``count`` layer indices spread evenly, so the next streamed layer is read while kept ones run."""
    if count <= 0:
        return ()
    return tuple(sorted({int((k + 0.5) * layers / count) for k in range(count)}))


def encoder_place(vram_gib, int8=False, held=0.):
    """'resident' or 'stream' for a card budget in GiB; ``held`` is what a waiting transformer keeps of it. The BF16
    rule already leaves room for one."""
    if int8:
        return 'resident' if vram_gib - held >= INT8_ENCODER_GIB + ENCODING_GIB + KEEP_MARGIN_GIB else 'stream'
    return 'resident' if vram_gib >= ENCODER_RESIDENT_GIB else 'stream'


def plan(vram_gib, width=1024, height=1024, int8=False, beside=0., int8_encoder=False, held=0.):
    """Where each part goes for a card budget in GiB: {'dit': 'resident'|'stream', 'encoder': ..., 'keep': n}.
    ``beside`` is what LoRAs take on the card next to the transformer, ``held`` what is on it while the encoder runs."""
    card = float(vram_gib or 0)
    vram = card - beside
    whole = vram >= DIT_RESIDENT_GIB or int8 and vram >= INT8_GIB + working_gib(width, height) + KEEP_MARGIN_GIB
    dit = 'resident' if whole else 'stream'
    return dict(dit=dit, encoder=encoder_place(card, int8_encoder, held),
                keep=0 if whole else keep_layers(vram, width, height, layer_gib=INT8_LAYER_GIB if int8 else LAYER_GIB))


class PairedForward:
    """Replace the DiT's forward by one that runs the positive and the negative branch layer by layer, so a
    streamed layer is read once for both. Returns the positive prediction and holds the negative one for the
    pipeline's second call of the step."""

    def __init__(self, transformer, negative, negative_mask, skip, device):
        self.tr, self.neg, self.nmask, self.skip, self.device = transformer, negative, negative_mask, skip, device
        self.pending = None
        transformer.forward = self.forward

    def _prepare(self, hidden, timestep, encoder, mask):
        import torch
        tr = self.tr
        batch, _, h, w = hidden.shape
        times = torch.as_tensor(timestep, device=hidden.device, dtype=torch.float32).reshape(-1).expand(batch)
        half = tr.config.freq_dim // 2
        freq = 10000 ** (-torch.arange(half, device=times.device, dtype=torch.float64) / half)
        phase = times.double()[:, None] * freq
        emb = torch.cat((phase.cos(), phase.sin()), -1).float()
        time_emb = tr.time_embedding(emb.to(tr.time_embedding[0].weight.dtype)).float()
        mod = tr.shared_block_modulation(time_emb.to(tr.shared_block_modulation.weight.dtype)).view(batch, 6, -1)
        head = tr.video_head_modulation(time_emb.to(tr.video_head_modulation.weight.dtype)).view(batch, 2, -1)
        context = encoder[0:1, mask[0].bool()]
        video = hidden[0:1].flatten(2).transpose(1, 2)
        video = tr.video_embedder(video.to(tr.video_embedder.weight.dtype).contiguous())
        rope = tr.rope(h, w, context.shape[1], hidden.device).to(video.dtype)
        text = tr.text_embedder(context, rope[:, h * w:])
        return torch.cat((video, text), 1), rope, mod[0:1], head[0:1], h, w

    def _finish(self, x, head, h, w):
        tr = self.tr
        x = tr.final_norm_video(x[:, :h * w].to(tr.final_norm_video.weight.dtype))
        x = x * (1 + head[:, 1, None]) + head[:, 0, None]
        x = tr.final_linear_video(x.to(tr.final_linear_video.weight.dtype))
        return x.transpose(1, 2).reshape(1, -1, h, w)

    def forward(self, hidden_states, timestep, encoder_hidden_states, encoder_attention_mask=None,
                return_dict=True, skip_layers=None):
        from diffusers.models.modeling_outputs import Transformer2DModelOutput
        from .layer_stream import run_layers_paired
        if self.pending is not None:
            out, self.pending = self.pending, None
            return Transformer2DModelOutput(sample=out)
        xp, rp, mp, hp, h, w = self._prepare(hidden_states, timestep, encoder_hidden_states, encoder_attention_mask)
        xn, rn, mn, hn, _, _ = self._prepare(hidden_states, timestep, self.neg, self.nmask)
        xp, xn = run_layers_paired(self.tr.layers, (xp, rp, mp), (xn, rn, mn), skip_second=self.skip)
        self.pending = self._finish(xn, hn, h, w)
        return Transformer2DModelOutput(sample=self._finish(xp, hp, h, w))

    def close(self):
        # The model's own forward shows again. Written back onto the model it would hold the model itself: let go of, the
        # gigabytes it keeps on the card would then stay until Python next looks for such rings.
        self.tr.__dict__.pop('forward', None)


class CardLayers:
    """The transformer's layers as ``card_steps`` asks for them: how many stay on the card, and fewer of them between two steps.

    One that is whole on the card is read from its files from then on, all but the layers that still fit; the next picture
    with room for it loads it whole again. ``reader(indices)`` opens those files for a transformer that lies on the card."""

    class offloader:
        at_boundary = True      # asked between two steps only, when no layer is being read or run

    def __init__(self, kept, reader):
        from .layer_stream import stored_tensors
        self.kept, self.reader, self.layers = kept, reader, list(kept.dit.layers)
        self.sizes = [sum(t.numel() * t.element_size() for t in stored_tensors(layer).values()) for layer in self.layers]
        self.layer_bytes = max([1, *self.sizes])

    def _here(self):
        stream = self.kept.stream
        return range(len(self.layers)) if stream is None else stream.keep

    @property
    def resident(self):
        return len(self._here())

    @property
    def coming_bytes(self):
        """What a step will take, once layers are read from their files, that no step so far did: the layer that runs and the one
        before it, on the card for a moment."""
        return 2 * self.layer_bytes if self.kept.stream is None else 0

    def stats(self):
        return dict(cached_bytes=sum(self.sizes[i] for i in self._here()))

    def set_resident(self, count):
        kept = self.kept
        if count >= self.resident:
            return
        if kept.stream is None:
            try:
                kept.stream = self.reader(kept_indices(count, len(self.layers)))
            except (OSError, RuntimeError, MemoryError):
                return      # no buffers to read through: the layers stay, and the card says itself when it is short
        else:
            kept.stream.keep_only(count)
        kept.layers = len(kept.stream.keep)


def card_reader(folder, transformer, device):
    """For CardLayers: reads the layers of a transformer that is whole on the card from the files it came from."""
    from .layer_stream import DiskLayerStream
    from .staged_weights import layer_key, open_index

    def reader(indices):
        index = getattr(transformer, 'layer_files', None) or open_index(
            Path(folder) / 'transformer', 'diffusion_pytorch_model.safetensors.index.json')
        return DiskLayerStream(transformer.layers, index, layer_key(''), device, keep=indices, placed=True)
    return reader


class Kept:
    """What stays loaded between requests of one worker."""

    def __init__(self):
        self.key = None
        self.dit = None          # the transformer: whole on the card (or parked in host memory), or streamed
        self.stream = None       # its DiskLayerStream when it is streamed
        self.layers = 0          # how many layers the stream keeps on the card
        self.loras = None        # (key, MossLoras) of the last picture that used any, beside the transformer
        self.parked = False      # a whole transformer another program made leave the card, in host memory
        self.vae = None
        self.negative = None     # (embeds, mask) of the empty prompt, cached on the card
        self.prompts = OrderedDict()   # prompt -> (embeds, mask, cut) on the CPU, the latest last

    def remember(self, prompt, embeds, mask, cut):
        self.prompts[prompt] = embeds, mask, cut
        self.prompts.move_to_end(prompt)
        while len(self.prompts) > PROMPTS_KEPT:
            self.prompts.popitem(last=False)

    def lora_gib(self):
        return self.loras[1].bytes / 2**30 if self.loras is not None else 0.

    def drop_dit(self):
        """Let the transformer go; the decoder and the encoded prompts stay."""
        stream, self.dit, self.stream, self.layers, self.parked = self.stream, None, None, 0, False
        self.loras = None
        if stream is not None:
            stream.close()

    def give_back(self, card=0, host=0):
        """Give other programs the transformer's room: a whole one waits in host memory where that has room for it,
        a streamed one closes (it is read from its files anyway). False when there is nothing of it to give."""
        if self.dit is None or (host <= 0 and self.parked):
            return False
        if card > 0 and host <= 0 and self.stream is None:
            from . import keep
            size = sum(t.numel() * t.element_size() for part in (self.dit.parameters(), self.dit.buffers()) for t in part)
            free = keep.host_available_bytes()
            if free is not None and free >= size + keep.HOST_LEAST_BYTES + keep.HOST_EASY_BYTES:
                self.dit.to('cpu')
                self.loras = None
                self.parked = True
                return True
        self.drop_dit()
        return True

    def give_waiting(self, size):
        """The transformer's room while a prompt is read; -> bytes."""
        if self.dit is None or self.parked:
            return 0
        size = sum(t.numel() * t.element_size() for part in (self.dit.parameters(), self.dit.buffers()) for t in part)
        return size if self.give_back(card=size) else 0

    def close(self):
        self.drop_dit()
        self.vae = self.negative = None
        self.prompts.clear()
        try:
            import torch
            torch.cuda.empty_cache()
        except Exception:
            pass


def _encode(module, folder, prompts, device, placement, stats, progress=None, check=None):
    """Encode ``prompts`` with the text encoder; returns a list of (embeds, mask) on the CPU. ``check()`` is called before each
    of its layers and may raise."""
    import torch
    from transformers import AutoConfig, AutoModel, AutoTokenizer
    from .layer_stream import DiskLayerStream
    from .moss_layout import MAX_TOKENS, fit_prompt
    from .staged_weights import layer_key, open_index
    folder = Path(folder)
    encoder_dir = folder / 'text_encoder'
    tokenizer = AutoTokenizer.from_pretrained(str(folder / 'tokenizer'), local_files_only=True)
    from . import moss_int8
    int8 = moss_int8.find_encoder(folder)
    stream = None
    if int8 is not None:
        if progress and placement == 'resident':
            progress('text_load', 0, 1)
        config = AutoConfig.from_pretrained(str(encoder_dir), local_files_only=True)
        with torch.device('meta'):
            text_encoder = AutoModel.from_config(config, dtype=torch.bfloat16).eval()
        text_encoder.visual = None
        language = text_encoder.language_model
        index = moss_int8.prepare_encoder(language, int8, device)
        moss_int8.load_small(language, index, device)
        language.rotary_emb = type(language.rotary_emb)(config=language.config, device=device)
        if placement == 'resident':
            moss_int8.load_layers(language, index, device)
            if progress:
                progress('encode', 0, 1)
        else:
            stream = DiskLayerStream(language.layers, index, layer_key(''), device)
    elif placement == 'resident':
        # Loaded whole before the first prompt; a streamed encoder reads its layers while it encodes.
        if progress:
            progress('text_load', 0, 1)
        text_encoder = AutoModel.from_pretrained(str(encoder_dir), dtype=torch.bfloat16, local_files_only=True)
        text_encoder = text_encoder.eval().to(device)
        if progress:
            progress('encode', 0, 1)
    else:
        config = AutoConfig.from_pretrained(str(encoder_dir), local_files_only=True)
        with torch.device('meta'):
            text_encoder = AutoModel.from_config(config, dtype=torch.bfloat16).eval()
        language = text_encoder.language_model if hasattr(text_encoder, 'language_model') else text_encoder.model.language_model
        index = open_index(encoder_dir)
        language.embed_tokens.weight = torch.nn.Parameter(
            _one(index, 'language_model.embed_tokens.weight', device), requires_grad=False)
        language.norm.weight = torch.nn.Parameter(_one(index, 'language_model.norm.weight', device), requires_grad=False)
        language.rotary_emb = type(language.rotary_emb)(config=language.config, device=device)
        stream = DiskLayerStream(language.layers, index, layer_key('language_model.'), device)
    pipe = module.MOSSImagePipeline(None, module.MOSSImageScheduler(), text_encoder, tokenizer, None)
    pipe.__class__._execution_device = property(lambda self: torch.device(device))
    out = []
    started = time.time()
    from .image_stream import asked_between
    layers = (text_encoder if hasattr(text_encoder, 'language_model') else text_encoder.model).language_model.layers if check else ()
    try:
        with torch.no_grad(), asked_between(layers, check):
            for prompt in prompts:
                prompt, cut = fit_prompt(prompt, lambda text: len(tokenizer(tokenizer.apply_chat_template(
                    [{'role': 'user', 'content': text}], tokenize=False, add_generation_prompt=True,
                    enable_thinking=True))['input_ids']))
                if cut:
                    stats['prompt_cut'] = cut
                embeds, mask = pipe.encode_prompt(prompt, MAX_TOKENS)
                out.append((embeds.cpu(), mask.cpu()))
        stats['encode_s'] = round(time.time() - started, 2)
        if stream is not None:
            stats['encoder_read_gib'] = round(stream.bytes_read / 2**30, 2)
            stats['encoder_pinned'] = stream.pinned
    finally:
        if stream is not None:
            stream.close()
        if int8 is not None:
            moss_int8.forget_activation()
    return out


def _one(index, key, device):
    from safetensors import safe_open
    with safe_open(str(index.folder / index.weight_map[key]), 'pt', device='cpu') as handle:
        return handle.get_tensor(key).to(device)


def _build_dit(module, folder, device, placement, keep=0):
    """The DiT with its non-layer weights on the card; returns (transformer, stream or None)."""
    import torch
    from .layer_stream import DiskLayerStream
    from .staged_weights import layer_key, open_index
    from . import moss_int8
    int8 = moss_int8.find(folder)
    folder = Path(folder) / 'transformer'
    if int8 is not None:
        with torch.device('meta'):
            transformer = module.MOSSImageTransformer.from_config(
                module.MOSSImageTransformer.load_config(str(folder))).to(torch.bfloat16).eval()
        index = moss_int8.prepare(transformer, int8)
        moss_int8.load_small(transformer, index, device)
        if placement == 'resident':
            moss_int8.load_layers(transformer, index, device)
            transformer.layer_files = index     # for CardLayers: a block's tensors are parts of the file's
            return transformer, None
        return transformer, DiskLayerStream(transformer.layers, index, layer_key(''), device,
                                             keep=kept_indices(keep, len(transformer.layers)))
    if placement == 'resident':
        transformer = module.MOSSImageTransformer.from_pretrained(
            str(folder), torch_dtype=torch.bfloat16, local_files_only=True).eval().to(device)
        return transformer, None
    config = module.MOSSImageTransformer.load_config(str(folder))
    with torch.device('meta'):
        transformer = module.MOSSImageTransformer.from_config(config).to(torch.bfloat16).eval()
    index = open_index(folder, 'diffusion_pytorch_model.safetensors.index.json')
    small = {key: _one(index, key, device) for key in index.weight_map if not key.startswith('layers.')}
    transformer.load_state_dict(small, strict=False, assign=True)
    for name, buffer in transformer.named_buffers():
        if buffer.is_meta:
            raise RuntimeError('MOSS-Image: buffer %s was not loaded from the files' % name)
    return transformer, DiskLayerStream(transformer.layers, index, layer_key(''), device,
                                         keep=kept_indices(keep, len(transformer.layers)))


def use_sigmas(scheduler, sigmas):
    """Have ``scheduler`` walk these noise levels (the last, 0, left out) instead of the model's own table."""
    from diffusers import FlowMatchEulerDiscreteScheduler

    def set_timesteps(num_inference_steps=None, device=None):
        scheduler._shift = 1.0   # the levels are final: no shift on top
        FlowMatchEulerDiscreteScheduler.set_timesteps(scheduler, device=device, sigmas=list(sigmas))
    scheduler.set_timesteps = set_timesteps


def generate(prompt, width, height, seed, progress=None, cancel=None, *, folder, vram_gib=None, kept=None,
             stats=None, steps=STEPS, guidance=GUIDANCE, enter=None, loras=(), sigmas=None):
    """Return a PIL image. ``progress(stage, done, total)`` stages are encode, load, denoise, decode.

    ``loras`` are ``{'path', 'strength'}`` entries; a few-step one comes with its ``steps``, ``guidance`` 1 (one pass a
    step, the empty prompt unused) and, where it was trained on fixed noise levels, ``sigmas`` (one per step)."""
    import torch
    from . import moss_lora
    if sigmas is not None:
        steps = len(sigmas)
    progress = progress or (lambda *a: None)
    stats = stats if stats is not None else {}
    kept = kept if kept is not None else Kept()
    device = torch.device('cuda')
    width, height = fit_size(width, height)
    stats['canvas'] = [width, height]

    def check():
        if cancel is not None and cancel():
            raise Cancelled()

    if loras:
        moss_lora.check(loras, folder)
    module = load_module(folder)
    key = folder_key(folder)
    if kept.key != key:
        kept.close()
        kept.key = key
    from .. import room as account
    from . import card_room, card_steps
    room, ceiling = card_room.readings(torch)
    free_gib = room / 2**30
    budget = min(float(vram_gib), free_gib) if vram_gib else free_gib
    from . import moss_int8
    int8 = moss_int8.find(folder) is not None
    int8_encoder = moss_int8.find_encoder(folder) is not None
    waiting = kept.dit is not None and kept.stream is None and not kept.parked
    held = (INT8_GIB if int8 else LAYERS * LAYER_GIB) + kept.lora_gib() if waiting else 0.
    placement = plan(budget, width, height, int8, moss_lora.card_gib(loras), int8_encoder, held)
    stats['weights'] = 'int8' if int8 else 'bf16'
    stats['encoder_weights'] = 'int8' if int8_encoder else 'bf16'
    if ceiling is not None:
        # Windows. A shortage makes the next try keep fewer layers on the card. With none kept and no smaller size there is
        # nothing to try next: it may use its share of the card to the end, without the headroom. Set either way: another
        # model's picture may have left its own limit in this process.
        least = placement['keep'] == 0 and 'resident' not in (placement['dit'], placement['encoder'])
        ceiling = None if least else ceiling
        card_room.hold(torch, ceiling)
    stats['placement'] = placement
    check()
    progress('encode', 0, 1)
    if enter is not None:
        enter('encode')
    known = kept.prompts.get(prompt)
    guided = guidance != 1.
    prompts = ([] if known is not None else [prompt]) + ([''] if guided and kept.negative is None else [])
    if prompts:
        if kept.stream is not None:
            # The layers it keeps on the card were planned for the picture alone, not beside the encoder.
            kept.drop_dit()
            torch.cuda.empty_cache()
        layers_read = itertools.count()

        def between():
            check()
            account.beat('encode', next(layers_read), 'layer')
        with card_steps.watched(torch, kept.give_waiting):
            encoded = _encode(module, folder, prompts, device, placement['encoder'], stats, progress, between)
        if guided and kept.negative is None:
            kept.negative = tuple(t.to(device) for t in encoded.pop())
        if known is None:
            known = (*encoded[0], stats.get('prompt_cut'))
    kept.remember(prompt, *known)
    if known[2]:
        stats['prompt_cut'] = known[2]
    stats['prompt_kept'] = not prompts
    embeds, mask = (e.to(device) for e in known[:2])
    negative, negative_mask = kept.negative if guided else (None, None)
    torch.cuda.empty_cache()
    progress('encode', 1, 1)
    check()
    started = time.time()
    resident = placement['dit'] == 'resident'
    layers = placement.get('keep', 0)
    # A streamed one is used again when it keeps no more layers on the card than this picture leaves room for.
    if kept.dit is not None and (kept.stream is None) != resident or kept.stream is not None and not layers - 2 <= kept.layers <= layers:
        kept.drop_dit()
        torch.cuda.empty_cache()
    stats['dit_kept'] = kept.dit is not None and not kept.parked
    if kept.dit is not None:
        if kept.parked:
            progress('load', 0, 1)
            kept.dit.to(device)
            kept.parked = False
        elif enter is not None:
            enter('denoise')
    else:
        progress('load', 0, 1)  # a stage of its own, not part of the text
        kept.dit, kept.stream = _build_dit(module, folder, device, placement['dit'], layers)
        kept.layers = layers
    transformer, stream = kept.dit, kept.stream
    read_before = stream.bytes_read if stats['dit_kept'] and stream is not None else 0
    stats['dit_load_s'] = round(time.time() - started, 2)
    if kept.vae is None:
        from diffusers import AutoencoderKLFlux2
        kept.vae = AutoencoderKLFlux2.from_pretrained(str(Path(folder) / 'vae'), torch_dtype=torch.float32,
                                                      local_files_only=True).eval().to(device)
        kept.vae.enable_tiling()
    branches = None
    if loras:
        chosen = moss_lora.key(loras)
        if kept.loras is None or kept.loras[0] != chosen:
            kept.loras = None
            kept.loras = chosen, moss_lora.MossLoras(loras, transformer, device)
        branches = kept.loras[1]
        stats['lora_mib'] = round(branches.bytes / 2**20)
    else:
        kept.loras = None
    scheduler = module.MOSSImageScheduler()  # the repository's scheduler_config.json holds exactly these defaults
    pipe = module.MOSSImagePipeline(transformer, scheduler, None, None, kept.vae)
    pipe.__class__._execution_device = property(lambda self: device)
    pipe.set_progress_bar_config(disable=True)
    paired = None
    if stream is not None and guided:
        paired = PairedForward(transformer, negative, negative_mask, SKIP_LAYERS, device)
    if sigmas is not None:
        use_sigmas(scheduler, sigmas)
    done = [0]
    layers_here = CardLayers(kept, card_reader(folder, transformer, device)) if ceiling is not None or card_room.lifted() else None
    giving = card_steps.begin(torch, layers_here, ceiling) if ceiling is not None else None
    original_step = scheduler.step

    def give(size):
        # Between two steps, or once they are over, when the transformer only waits for the next picture.
        if layers_here is None:
            return 0
        before = layers_here.stats()['cached_bytes']
        layers_here.set_resident(max(0, before - size) // layers_here.layer_bytes)
        return before - layers_here.stats()['cached_bytes']

    def step(*args, **kwargs):
        nonlocal paired
        result = original_step(*args, **kwargs)
        done[0] += 1
        progress('denoise', done[0], steps)
        check()
        if giving is not None:
            giving.step()
            if done[0] == steps:
                layers_here.set_resident(giving.most(layers_here.resident))     # the decoding takes more than a step
        card_steps.stepped(done[0], steps)
        if layers_here is not None and done[0] < steps and paired is None and guided and kept.stream is not None:
            # Read from its files from now on: once a step for both branches.
            paired = PairedForward(transformer, negative, negative_mask, SKIP_LAYERS, device)
        return result
    scheduler.step = step
    progress('denoise', 0, steps)
    made = False
    try:
        if branches is not None:
            branches.attach(transformer)
        generator = torch.Generator(device=device).manual_seed(int(seed))
        started = time.time()
        torch.cuda.reset_peak_memory_stats()
        if giving is not None:
            giving.step()
        with card_steps.watched(torch, give), card_steps.pieces(decode=[getattr(kept.vae, 'decoder', None)]):
            card_steps.stepped(0, steps)
            result = pipe(prompt_embeds=embeds, prompt_attention_mask=mask, negative_prompt_embeds=negative,
                          negative_prompt_attention_mask=negative_mask, height=height, width=width,
                          num_inference_steps=steps, generator=generator, output_type='pil', guidance_scale=guidance)
        stats['denoise_decode_s'] = round(time.time() - started, 1)
        peak = torch.cuda.max_memory_allocated()
        stats['peak_gib'] = round(max(peak, giving.peak if giving is not None else 0) / 2**30, 2)
        made = True
    finally:
        stream = kept.stream    # another one than at the beginning when the card was cut meanwhile
        if giving is not None:
            giving.close()
            if giving.given:
                stats['given_layers'] = giving.given
        if branches is not None:
            branches.detach()
        if paired is not None:
            paired.close()
        if stream is not None:
            stats['dit_read_gib'] = round((stream.bytes_read - read_before) / 2**30, 2)
            stats['dit_pinned'] = stream.pinned
            if not made:
                kept.drop_dit()   # stopped inside a pass: its reader is part-way through the layers
        scheduler.step = original_step
        if int8:
            moss_int8.forget_activation()
        torch.cuda.empty_cache()
    progress('decode', 1, 1)
    return result.images[0]

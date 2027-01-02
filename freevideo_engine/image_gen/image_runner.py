"""One process's loaded image model and the per-request placement.

``QwenImageGenerator`` (qwen_pipeline) knows the model; this module decides
where the parts live. The DiT blocks and the text-encoder layers are frozen
CPU weights streamed through ``StreamedStack`` (the engine's LayerOffloader);
what stays on the card between uses comes from ``plan_image``. The vocabulary
table is looked up on the CPU, the VAE and the vision tower visit the card
only for the stage that needs them.
"""
import itertools
import math
import secrets
import time
from pathlib import Path

import torch

from . import card_room, card_steps, image_policy
from .image_stream import ResidentStack, StreamedStack
from .runner import PictureRunner

GiB = 2**30
COMMIT_FLOOR = 2 * GiB   # commit that must remain after private copies of the weights
_DIT_FILE = 'diffusion_models/qwen_image_2.1_turbo_int8_convrot.safetensors'
_TE_FILE = 'text_encoders/qwen3vl_8b_int8_convrot.safetensors'
_VAE_FILE = 'vae/qwen_image_2.1_vae_bf16.safetensors'
# Rounded mean stage times from the local cold/hot constructor comparison.
# See benchmarks/image_load_progress_045afix/summary.txt (small-model fallback).
_LOAD_SHARES = dict(dit=.42, vae=.03, text=.18, pin=.37)


class _LoadProgress:
    def __init__(self, callback):
        self.callback = callback
        self.fraction = self.emitted = 0.
        self.callback('load', 0.)
        self.last_time = time.monotonic()

    def report(self, stage, done, total):
        offset = 0.
        for name, share in _LOAD_SHARES.items():
            if name == stage:
                fraction = offset + share * (done / total if total else 0.)
                break
            offset += share
        self.fraction = max(self.fraction, min(fraction, math.nextafter(1., 0.)))
        now = time.monotonic()
        if self.fraction > self.emitted and now - self.last_time >= .25:
            self.callback('load', self.fraction)
            self.emitted, self.last_time = self.fraction, now

    def complete(self, stage):
        self.report(stage, 1, 1)

    def finish(self):
        self.callback('load', 1.)


def _non_block_children(module, skip):
    for name, child in module.named_children():
        if name != skip:
            yield child


def _kept(plan):
    kept = getattr(plan, 'dit_kept_layers', None)
    return plan.dit_resident_layers if kept is None else kept


class _Placement:
    """Stage hooks for QwenImageGenerator: nothing but moves between host and card."""

    def __init__(self, runner):
        self.runner = runner

    def enter(self, stage):
        runner = self.runner
        runner.beside = runner._beside({'encode': 'reference_encode'}.get(stage, stage)) if stage in ('encode', 'decode') else 0
        if stage == 'denoise':
            runner.dit_stack.set_resident(runner.last_plan.dit_resident_layers)
        elif stage == 'text':
            visual = getattr(runner.text_model.model, 'visual', None)
            if visual is not None:
                visual.to(runner.device)
        elif stage in ('encode', 'decode'):
            runner.vae.to(runner.device)

    def leave(self, stage):
        runner = self.runner
        if stage == 'text':
            visual = getattr(runner.text_model.model, 'visual', None)
            if visual is not None:
                visual.to('cpu')
            self._trim()
        elif stage in ('encode', 'decode'):
            runner.beside = 0
            runner.vae.to('cpu')
            self._trim()
        elif stage == 'denoise':
            # Blocks the other stages have no room for go back; the next denoise fills them again.
            # A pass that failed between layers is left as it is (the runner is not reused).
            if runner.dit_stack.offloader.at_boundary:
                count = _kept(runner.last_plan)
                runner.dit_stack.set_resident(count if runner.giving is None else runner.giving.most(count))
            self._trim()

    def _trim(self):
        # Stage peaks are planned on allocated bytes; give the cached blocks back so the
        # next stage's workspace is not fragmented by the previous one's.
        if self.runner.device.type == 'mps':
            torch.mps.empty_cache()
        elif torch.cuda.is_available():
            torch.cuda.empty_cache()


class ImageRunner(PictureRunner):
    """Load the pack once, then ``generate`` repeatedly.

    ``gpu_budget_bytes`` caps what a request may plan against (None reads the
    card: free memory plus what this process already holds). Residency and VAE
    tiling are chosen per request by ``image_policy.plan_image``.

    ``full_card`` is set when the whole model sits on the card with no host copy; the first request
    that no longer plans everything resident puts the weights back on the host and streams them.
    """

    full_card = False
    mapped = False
    ceiling = None          # Windows: the most this process may hold on the card, read with the budget
    room = None             # Windows: what may stay on the card, less than that where other programs hold some
    beside = 0              # what the picture coder under way is estimated to take beside the weights
    giving = None           # Windows: gives blocks back between two steps (card_steps)
    # Decode in tiles even where the plan decodes the whole image at once (a picture's second try after the system
    # ended its worker); the plan's tile size, 512 pixels where it planned no tiles.
    tiled_only = False
    last_seed = None

    def __init__(self, pack_dir, *, device='cuda', gpu_budget_bytes=None, log=None, progress=None, mapped=None,
                 tiled_only=False):
        from .qwen_pipeline import QwenImageGenerator
        from .qwen_te_weights import load_text_encoder
        from .qwen_weights import load_dit, load_vae

        self.pack_dir = Path(pack_dir)
        self.device = torch.device(device)
        self.gpu_budget_bytes = gpu_budget_bytes
        self.tiled_only = bool(tiled_only)
        self.log = log or (lambda *args, **kwargs: None)
        self.load_seconds = {}

        def path(directory, name):
            nested = self.pack_dir / directory / name
            return nested if nested.exists() else self.pack_dir / name

        loading = _LoadProgress(progress or (lambda stage, fraction: None))
        started = time.monotonic()
        # A card that holds every weight plus a request's working memory keeps no host copy.
        # An Apple GPU shares the host's memory: its layers stay views of the mapped files (mapped.py).
        self.mapped = self.device.type == 'mps'
        self.full_card = not self.mapped and self._fits_whole_model()
        # The weights are read from read-only mappings of the files, not copied into private memory,
        # on a Mac and on a Windows machine whose commit cannot hold the copies. Such a machine pins
        # nothing: the commit left after the weights is what the card's own allocations are charged to.
        # mapped=True: the caller's RAM budget cannot hold private copies (a video removal's keyframes on a
        # small-memory machine); None decides from the system's commit as before.
        low_commit = not self.mapped and (bool(mapped) if mapped is not None else self._copies_exceed_commit())
        mapped_files = {'mapped': True} if self.mapped or low_commit else {}
        self.low_commit = low_commit
        self.transformer = load_dit(self.pack_dir / _DIT_FILE, device=self.device if self.full_card else 'cpu',
                                    progress=lambda done, total: loading.report('dit', done, total),
                                    **mapped_files)
        self.load_seconds['dit'] = time.monotonic() - started
        loading.complete('dit')
        started = time.monotonic()
        self.vae = load_vae(self.pack_dir / _VAE_FILE, device='cpu',
                            progress=lambda done, total: loading.report('vae', done, total))
        self.load_seconds['vae'] = time.monotonic() - started
        loading.complete('vae')
        started = time.monotonic()
        config_dir = self.pack_dir / 'text_encoder'
        processor_dir = self.pack_dir / 'processor'
        text = load_text_encoder(self.pack_dir / _TE_FILE, config_path=config_dir / 'config.json', device='cpu',
                                 progress=lambda done, total: loading.report('text', done, total),
                                 **mapped_files)
        from transformers import Qwen3VLProcessor
        processor = Qwen3VLProcessor.from_pretrained(str(processor_dir), local_files_only=True)
        self.load_seconds['text'] = time.monotonic() - started
        self.text_model = text
        loading.complete('text')

        # Parts that always sit on the card: everything of the DiT except its blocks, and the
        # encoder's final norm and rotary table. The 1.2 GB vocabulary stays on the host and is
        # looked up there (a token id list is tiny), which keeps it out of the encode peak.
        for child in _non_block_children(self.transformer, 'transformer_blocks'):
            child.to(self.device)
        for parameter in self.transformer.parameters(recurse=False):
            parameter.data = parameter.data.to(self.device)
        language = text.model.language_model
        for name, child in language.named_children():
            if name not in ('layers', 'embed_tokens'):
                child.to(self.device)
        self._embed_hooks = self._lookup_on_host(language.embed_tokens)

        started = time.monotonic()
        from ..offload import cpu_weights
        stacks = [self.transformer.transformer_blocks, language.layers]
        stack_bytes = [sum(value.numel() * value.element_size() for layer in layers
                           for _, value in (list(layer.named_parameters()) + list(layer.named_buffers())
                                            if self.full_card else cpu_weights(layer))) for layers in stacks]
        pin_total = sum(stack_bytes)

        def pin_progress(index):
            offset = sum(stack_bytes[:index])
            return lambda done, total: loading.report(
                'pin', offset + stack_bytes[index] * (done / total if total else 0.), pin_total)

        if self.mapped:
            from .mapped import MappedStack
            self.dit_stack = MappedStack(stacks[0], name='dit', device=self.device)
            self.te_stack = MappedStack(stacks[1], name='text_encoder', device=self.device)
            from . import mlx_attention, qwen_dit
            if mlx_attention.available() and not getattr(qwen_dit.attention, 'mlx', False):
                qwen_dit.attention = mlx_attention.routed(qwen_dit.attention)
                qwen_dit.attention.mlx = True
        elif self.full_card:
            # Move the encoder layers over one at a time so the host copy is freed as it goes.
            for layer in stacks[1]:
                layer.to(self.device)
            self.dit_stack = ResidentStack(stacks[0], name='dit', device=self.device)
            self.te_stack = ResidentStack(stacks[1], name='text_encoder', device=self.device)
        else:
            with torch.no_grad():   # LayerOffloader refuses to be built with autograd on
                self.dit_stack = StreamedStack(stacks[0], name='dit', device=self.device,
                                               pin=not low_commit, progress=pin_progress(0))
                loading.report('pin', stack_bytes[0], pin_total)
                self.te_stack = StreamedStack(stacks[1], name='text_encoder', device=self.device,
                                              pin=not low_commit, progress=pin_progress(1))
        self.load_seconds['pin'] = time.monotonic() - started
        loading.complete('pin')

        self.shape = image_policy.ImageShape.measure(
            list(self.transformer.transformer_blocks), list(language.layers),
            total_weight_bytes=sum(stack_bytes))
        self.generator = QwenImageGenerator(
            None, placement=_Placement(self), device=self.device, transformer=self.transformer, vae=self.vae,
            text_encoder=text, processor=processor, sample_sigmas=None, vae_tile=True)
        from .qwen_pipeline import load_sample_sigmas
        self.generator.sample_sigmas = load_sample_sigmas(self.pack_dir / _DIT_FILE)
        self.last_plan = None
        loading.finish()

    def _copies_exceed_commit(self):
        """True on Windows when private copies of the DiT and encoder would leave too little commit.

        System commit is charged for every private byte: with 15.8 GB of RAM, 11.7 GB of commit free
        and 16.5 GB of weights, the encoder's read failed with an access violation. A read-only
        mapping costs no commit; the pages are re-read from the file when the system needs the
        memory, and pinning (which checks live commit itself) still locks what fits.
        """
        from ..system import windows
        if not windows():
            return False
        try:
            from ..system import system_memory
            commit = system_memory().get('commit_available_bytes')
            copies = sum((self.pack_dir / name).stat().st_size for name in (_DIT_FILE, _TE_FILE, _VAE_FILE))
        except Exception:
            return False
        return commit is not None and commit < copies + COMMIT_FLOOR

    def _lookup_on_host(self, embedding):
        device = self.device

        def to_host(module, args):
            return (args[0].to('cpu'),) + tuple(args[1:])

        def to_card(module, args, output):
            return output.to(device)

        return [embedding.register_forward_pre_hook(to_host), embedding.register_forward_hook(to_card)]

    def _fits_whole_model(self):
        """True when a 1024x1024 request plans every DiT block and encoder layer on the card."""
        try:
            plan = image_policy.plan_image(gpu_budget_bytes=self.budget(), resident_budget_bytes=self.room, width=1024, height=1024)
        except Exception:
            return False
        shape = image_policy.ImageShape()
        return plan.feasible and plan.dit_resident_layers == shape.dit_blocks == plan.dit_kept_layers \
            and plan.te_resident_layers == shape.te_layers

    def _to_streamed(self):
        """A request no longer fits the whole model on the card: put the host copy back and stream."""
        try:
            with torch.no_grad():
                if hasattr(self.dit_stack, 'to_streamed'):
                    self.dit_stack = self.dit_stack.to_streamed()
                if hasattr(self.te_stack, 'to_streamed'):
                    self.te_stack = self.te_stack.to_streamed()
        finally:
            torch.cuda.empty_cache()
        # Only now: a stack that stopped is still whole-model, so the next request tries again.
        self.full_card = False
    def budget(self):
        if self.gpu_budget_bytes is not None:
            return int(self.gpu_budget_bytes)
        if self.device.type == 'mps':
            from ..system import system_memory
            return image_policy.unified_budget(system_memory()['total_bytes'])
        planned, self.ceiling = card_room.readings(torch)
        if self.ceiling is None:
            self.room = None
            return planned
        self.room = planned
        return self.ceiling

    def plan(self, width, height, reference_images=None, tiled_only=False):
        width, height = width // 32 * 32, height // 32 * 32
        reference_pixels = 0
        resolution = self.generator.reference_resolution
        for image in reference_images or []:
            scale = (resolution * resolution / (image.width * image.height)) ** 0.5
            reference_pixels += round(image.width * scale) * round(image.height * scale)
        try:
            # The weights are loaded by now, so what is left to find is the request's
            # working memory. Credit what the weights already hold, locked or not, and
            # read free RAM itself: the locked-page budget (half of RAM on Windows)
            # and its headroom only limit pinning, which happened at load. Gating on
            # them refused every request on a 28 GB Windows machine, the second one
            # after a first had just been made at the same size.
            from ..system import system_memory
            memory = system_memory()
            free = memory.get('physical_available_bytes') or memory['available_bytes']
            host_available = free + self.dit_stack.host_bytes + self.te_stack.host_bytes
            if self.full_card or self.mapped:
                host_available = None
        except Exception:
            host_available = None
        return image_policy.plan_image(
            gpu_budget_bytes=self.budget(), resident_budget_bytes=self.room, host_available_bytes=host_available, width=width, height=height,
            reference_pixels=reference_pixels, shape=self.shape,
            floor_margin_bytes=None if getattr(getattr(self, 'device', None), 'type', None) == 'mps' else image_policy.FLOOR_MARGIN,
            untiled_decode_margin_bytes=None if getattr(getattr(self, 'device', None), 'type', None) == 'mps'
            else image_policy.windows_decode_margin(), **(dict(tiled_only=True) if tiled_only else {}))

    def _placed(self, width, height, reference_images=None):
        """The request's plan. A model that is whole on the card and cannot stay so for it goes back to host memory here."""
        plan = self.plan(width, height, reference_images)
        if not self.full_card or self._all_on_card(plan):
            return plan
        if self._host_holds_copy() is False:
            # Decoding the whole image at once is what most often has no room beside the model: in tiles it may stay.
            tiled = self.plan(width, height, reference_images, tiled_only=True)
            if self._all_on_card(tiled):
                return tiled
        self._to_streamed()
        return self.plan(width, height, reference_images)

    def generate(self, prompt, *, width, height, seed=None, reference_images=None, edit_mask=None,
                 loras=None, progress=None, cancel=None, reference_resolution=None):
        """``reference_resolution``: read the pictures at this side squared instead of the usual one, for this picture only."""
        if reference_resolution is not None:
            usual, self.generator.reference_resolution = self.generator.reference_resolution, reference_resolution
            try:
                return self.generate(prompt, width=width, height=height, seed=seed, reference_images=reference_images,
                                     edit_mask=edit_mask, loras=loras, progress=progress, cancel=cancel)
            finally:
                self.generator.reference_resolution = usual
        from .qwen_pipeline import ImageGenerationCancelled
        # A request without a seed draws one here, and stats() reports it: the picture can be made again.
        self.last_seed = seed = secrets.randbits(32) if seed is None else seed
        plan = self._placed(width, height, reference_images)
        self.last_plan = plan
        if not plan.feasible and (plan.host_mode == 'insufficient' or getattr(getattr(self, 'device', None), 'type', 'cuda') == 'cpu'):
            raise MemoryError('; '.join(plan.reasons) or 'the image model does not fit this machine')
        capped = self.ceiling is not None
        if capped:
            card_room.hold(torch, None)
        else:
            self.hold_to_free(plan)
        self.dit_stack.set_resident(_kept(plan))
        self.te_stack.set_resident(plan.te_resident_layers)
        if capped:
            # Whether the picture is estimated to fit or not: past this Windows goes on in system memory and says nothing.
            card_room.hold(torch, self.ceiling)
        self.generator.vae_tile = plan.vae_tiling or self.tiled_only
        self.generator.vae_tile_size = plan.vae_tile_size
        extra = dict(loras=loras) if loras else {}
        self.giving = card_steps.begin(torch, self.dit_stack, self.ceiling, need=lambda: self._beside('denoise') + self.te_stack.stats()['cached_bytes'])
        done = itertools.count()

        def told(stage, fraction):
            if stage == 'denoise':      # as the steps begin, and after each
                step = next(done)
                if self.giving is not None and step:
                    self.giving.step()
                card_steps.stepped(step, round(step / fraction) if fraction else None)
                if self.giving is not None and not step:
                    self.giving.step()      # once what only waits, as the text encoder does now, has made its room
            if progress is not None:
                progress(stage, fraction)
        vae = getattr(self, 'vae', None)
        try:
            with card_steps.watched(torch, self._give_waiting), card_steps.pieces(
                    encode=getattr(self.te_stack, 'layers', ()), references=[getattr(vae, 'encoder', None)], decode=[getattr(vae, 'decoder', None)]):
                return self.generator.generate(prompt, width=width, height=height, seed=seed,
                                               reference_images=reference_images, edit_mask=edit_mask,
                                               progress=told, cancel=cancel, **extra)
        except ImageGenerationCancelled:
            self.te_stack.end_between()     # stopped while the words were read: the model stays as it is for the next picture
            raise
        finally:
            if self.giving is not None:
                self.giving.close()

    def _give_waiting(self, size):
        """``size`` bytes of blocks that wait on the card for their turn, while another part of the model works. The picture coder is
        one piece and is asked before it runs: what it is about to take is made free with them."""
        given, size = 0, size + self.beside
        for stack in (self.te_stack, self.dit_stack):
            if given < size and hasattr(stack, 'release_card') and stack.offloader.at_boundary:
                given += stack.release_card(size - given)
        return given

    def _beside(self, stage):
        """What ``stage`` is estimated to take beside the weights the plan keeps on the card for it."""
        plan, shape = self.last_plan, self.shape or image_policy.ImageShape()
        blocks = plan.dit_resident_layers if stage == 'denoise' else _kept(plan)
        return max(0, plan.stage_peaks.get(stage, 0) - blocks * shape.dit_block_bytes - plan.te_resident_layers * shape.te_layer_bytes)

    def hold_to_free(self, plan):
        """A picture estimated not to fit is tried with nothing kept on the card, held to what is free: a real shortage then
        says so and a smaller one follows. Left alone, Windows would go on in system memory, about a thousand times slower,
        with no error. The next picture that fits has the whole card again."""
        if plan.feasible and not card_room.tight():
            card_room.held(None)
            return
        if self.device.type == 'mps':
            # No more than the Metal device recommends, instead of the default 1.7 times that: beyond it a Mac swaps.
            torch.mps.set_per_process_memory_fraction(1.7 if plan.feasible else 1.)
            card_room.tight(not plan.feasible)
            return
        free = plan.feasible or card_room.lifted()
        card_room.hold(torch, None if free else plan.budget_bytes)
        card_room.tight(not free)

    def _all_on_card(self, plan):
        return (plan.feasible and _kept(plan) == len(self.dit_stack.layers)
                and plan.te_resident_layers == len(self.te_stack.layers))

    def _host_holds_copy(self, beyond=0):
        """Whether the model that is whole on the card can be written to host memory with HOST_LEAST_BYTES and ``beyond`` left;
        None when free memory cannot be read."""
        from . import keep
        free = keep.host_available_bytes()
        size = sum(stack.layer_bytes * len(stack.layers) for stack in (self.dit_stack, self.te_stack))
        return None if free is None else free >= size + keep.HOST_LEAST_BYTES + beyond

    @property
    def copies_to_leave(self):
        """True while leaving the card means writing the whole model to host memory first."""
        return bool(self.full_card)

    def give_back(self, card=0, host=0):
        """Take about ``card`` bytes of the waiting model off the card; its host copy stays, so the next picture puts
        the blocks back without reading a file. False when it has to go whole: the host copy is all the model has,
        and a model whole on the card with no host copy leaves it only where the host has room for one."""
        if host > 0 or not self.at_boundary():
            return False
        if self.full_card:
            from . import keep
            if not self._host_holds_copy(beyond=keep.HOST_EASY_BYTES):
                return False
            self._to_streamed()
            return True
        given = 0
        for stack in (self.te_stack, self.dit_stack):
            if given < card and hasattr(stack, 'release_card'):
                given += stack.release_card(card - given)
        return given > 0

    def slim(self):
        """False: it has no part that is loaded again on its own."""
        return False

    def at_boundary(self):
        """False when a failure left a weights streamer inside a layer pass; the next request cannot use it."""
        return self.dit_stack.offloader.at_boundary and self.te_stack.offloader.at_boundary

    def stats(self):
        plan = self.last_plan.to_dict() if self.last_plan else None
        # The model was given only the start of the description: the page says so on the picture.
        cut = getattr(self.generator, 'prompt_cut', None)
        if plan is not None and cut:
            plan['prompt_cut'] = cut
        if plan is not None and self.last_seed is not None:
            plan['seed'] = self.last_seed
        return dict(dit=self.dit_stack.stats(), text_encoder=self.te_stack.stats(),
                    plan=plan, load_seconds=self.load_seconds,
                    low_commit_load=self.low_commit, tiled_only=self.tiled_only)

    def close(self):
        for hook in self._embed_hooks:
            hook.remove()
        self.generator.close()
        self.dit_stack.close()
        self.te_stack.close()
        self.transformer = self.vae = self.text_model = None

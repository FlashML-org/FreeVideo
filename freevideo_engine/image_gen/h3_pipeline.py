"""In-process H3 Image pipeline: text encoding, residency planning, denoising, tiled decoding.

Text goes through the video model's text encoder in its short-lived worker
(``freevideo_engine encode``), so that encoder is gone from the card and the
host before the DiT is loaded. The DiT streams its int8 blocks through the
engine's ``StreamedStack``; how many stay resident comes from ``plan_image``
against the card's budget. Requests below the 4 MP floor are generated at 4 MP
with the same proportions and are not scaled back.
"""
import argparse
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

import torch

from .. import room as account
from . import card_room, card_steps, h3_dit, int8_linear, reference_fit
from .. import picture_size
from ..resident_process import placed_encoder_bytes  # noqa: F401  (kept here: this module's callers and tests use the name)
from ..log_tail import tail as log_tail
from .h3_weights import load_h3_dit
from .reference_fit import (ENCODER_MIN_FREE, PICTURE_CONTEXT, PICTURE_SHARE, RESIDENT_CONTEXT, RESIDENT_ENCODE_MIN_FREE,  # noqa: F401
                            REFERENCE_SHORT_EDGE, FIT_ALLOWANCE, SIDE_MULTIPLE,  # noqa: F401
                            VISION_SHORT_EDGE, bound_short_edge)

MAX_REFERENCES = 16
REFERENCE_CACHE_RECIPE = 'h3-image-reference-moments-v1'


def free_host_memory():
    """Return the request's weights to the host: the hooks make a stack a reference cycle, and torch keeps freed locked pages cached, so the next request in the same process would find them still charged."""
    import gc
    from ..torch_compat import empty_host_cache
    gc.collect()
    torch.cuda.empty_cache()
    empty_host_cache(torch)


class KeptModels:
    """The DiT stack and the VAE between requests of one worker.

    Keeping them saves loading the 21 GB of weights and the pinned planes again, so the next request starts
    sampling after its encoding. A model is kept only while the host can still hold it without squeezing the
    shared encoder and the video model: the cgroup (or the machine) must keep ``HOST_MARGIN`` free after the
    weights, and at least the floor the next picture asks for (``host_floor``). A host short of that gets back as
    many locked blocks as it lacks (``ease_host``), not the whole model: blocks on the card stay there, and the ones
    given back are read from the file again when they are used. On the card the blocks stay too, on a small one as
    well: what needs their room takes it (an encoding, ``make_card_room``; another program, ``give_back``). A card
    below ``MIN_KEEP_VRAM`` does not keep the decoder.
    """
    HOST_MARGIN = 10 * 2**30
    MIN_KEEP_VRAM = 12 * 2**30
    budget = None
    small = False   # the last picture's card, as ``keep`` judged it

    def __init__(self):
        self.items = {}

    def take(self, role, key, host_free=None):
        """The kept model of ``role`` for this request, or None (it is closed when it does not match).

        ``host_free`` is the host memory available now, with the kept planes still locked. When it no longer covers
        the working headroom and the staging reserve, the locked planes it lacks are given back (``ease_host``); the
        model is closed, and the caller loads again, only where that is not possible.
        """
        entry = self.items.pop(role, None)
        if entry is None:
            return None
        if entry[0] != key:
            self.close_entry(entry)
            return None
        if role == 'dit' and host_free is not None and not self.ease_host(entry[2], host_floor(), host_free):
            self.close_entry(entry)
            return None
        return entry[1]

    @staticmethod
    def ease_host(stack, floor, free):
        """Bring the host's ``free`` memory up to ``floor`` by giving locked blocks of ``stack`` back, no more than it
        lacks; False when the model has to go instead: its locked copies cannot be read again from the file, or the
        host is short even of what an idle picture worker needs (``keep.HOST_LEAST_BYTES``)."""
        short = floor - free
        if short <= 0:
            return True
        stack.eased = True   # ``slim``
        try:
            freed = stack.release_host(short) if getattr(stack, 'pinned_bytes', 0) else 0
        except (RuntimeError, MemoryError):
            return False        # not even a staging block: the model goes, a picture just sampled does not
        if freed:
            free_host_memory()
        return (freed >= short or not getattr(stack, 'pinned_bytes', 0)) and free + freed >= HOST_LEAST_BYTES

    @staticmethod
    def close_entry(entry):
        stack = entry[2]
        if stack is not None:
            stack.close()

    def host_room(self):
        from .image_stream import cgroup_pin_cap
        cap = cgroup_pin_cap(reserve=0)
        if cap is not None:
            return cap
        try:
            import psutil
            return psutil.virtual_memory().available
        except ImportError:
            return 0

    def keep(self, role, key, value, stack):
        """Hold ``value`` for the next request; False when it does not fit (the caller closes it)."""
        total = torch.cuda.get_device_properties(0).total_memory
        # A card that is small, or has only a small part free to this request, does not keep the decoder.
        small = self.small = min(total, self.budget or total) < self.MIN_KEEP_VRAM
        if role == 'vae' and small:
            return False
        # The same floor take() applies: a model the next picture would give back anyway is not kept.
        if role == 'dit' and not self.ease_host(stack, max(self.HOST_MARGIN, host_floor()), self.host_room()):
            return False
        old = self.items.pop(role, None)
        if old is not None:
            self.close_entry(old)
        self.items[role] = (key, value, stack)
        return True

    def give_back(self, card=0, host=0):
        """Give other programs about ``card`` and ``host`` bytes and keep the rest: blocks first, then the decoder,
        then the small parts. False when there is not enough to give and the whole model has to go."""
        dit, given = self.items.get('dit'), 0
        if card > 0:
            if dit is not None:
                given += dit[2].release_card(card)
            if given < card and 'vae' in self.items:
                entry = self.items.pop('vae')
                given += _tensor_bytes(entry[1])
                self.close_entry(entry)
            if given < card and dit is not None:
                before = torch.cuda.memory_allocated()
                small_parts_to_host(dit[1][0])
                given += max(0, before - torch.cuda.memory_allocated())
            torch.cuda.empty_cache()
            if not given:
                return False
        if host > 0:
            free = self.host_room()
            return dit is not None and bool(getattr(dit[2], 'pinned_bytes', 0)) and self.ease_host(dit[2], free + host, free)
        return True

    def slim(self):
        """Leave only what fits beside a video more often: a stack that had to give locked blocks back goes whole, one
        on a small card keeps its host copy alone. Anything else is held as it is."""
        dit = self.items.get('dit')
        if dit is None:
            return
        if getattr(dit[2], 'eased', False):
            self.close_entry(self.items.pop('dit'))
        elif self.small:
            dit[2].set_resident(0)
            small_parts_to_host(dit[1][0])

    def card_bytes(self):
        """What the kept blocks and decoder hold on the card and can leave (``make_card_room``)."""
        dit, vae = self.items.get('dit'), self.items.get('vae')
        blocks = getattr(getattr(dit[2], 'offloader', None), 'cached_bytes', None) if dit is not None else None
        return (blocks() if blocks is not None else 0) + (_tensor_bytes(vae[1]) if vae is not None else 0)

    def make_card_room(self, wanted, free):
        """Take as many kept blocks off the card as leave ``wanted`` bytes free where ``free`` are free now, and no
        more: those the encoding does not need stay for the picture after it."""
        short = wanted - free
        if short > 0:
            self.give_back(card=short)

    def give_blocks(self, size):
        """``size`` bytes of the waiting model's blocks off the card; their host copy stays."""
        stack = self.items['dit'][2] if 'dit' in self.items else None
        return stack.release_card(size) if hasattr(stack, 'release_card') else 0

    def give_back_device(self):
        """Hand the card back before a stage that was not planned beside the kept models (the reference encoder):
        the kept DiT stack keeps its host copy with no block on the card, and the kept decoder is let go."""
        dit = self.items.get('dit')
        if dit is not None:
            dit[2].set_resident(0)
        vae = self.items.pop('vae', None)
        if vae is not None:
            self.close_entry(vae)
        if dit is not None or vae is not None:
            torch.cuda.empty_cache()

    def close(self):
        for entry in list(self.items.values()):
            self.close_entry(entry)
        self.items.clear()


def resident_encode_decision(free_now, placed=0):
    """(use the resident encoder?, reason) from the free memory the driver reports, plus ``placed``: the bytes of the
    encoder the resident worker already holds on the card (kept there after the last picture, or put there while the
    page was being set up), which the encoding uses where they are."""
    if free_now is None:
        return True, dict(reason='free memory unreadable; resident kept')
    parts = dict(free_gib=round(free_now / 2**30, 2), need_gib=round(RESIDENT_ENCODE_MIN_FREE / 2**30, 2),
                 encoder_gib=round(ENCODER_MIN_FREE / 2**30, 2), context_gib=round(RESIDENT_CONTEXT / 2**30, 2),
                 picture_gib=round(PICTURE_SHARE / 2**30, 2))
    if placed:
        parts['placed_gib'] = round(placed / 2**30, 2)
    if free_now + placed < RESIDENT_ENCODE_MIN_FREE:
        return False, dict(parts, reason='free memory below the resident encoder, its context and the picture share')
    return True, dict(parts, reason='free memory covers the resident encoder, its context and the picture share')


# The text encoder's bytes on the card when all of it is there (15.2 GiB measured for the 32B encoder, rounded up):
# what a keep decision counts for an encoder that is not on the card yet.
ENCODER_CARD_ESTIMATE = 16 * 2**30
# Room a kept encoder leaves beyond the picture's plan, for free memory that moves between the decision and the plan.
ENCODER_KEEP_MARGIN = 2**30
# The DiT's shape from the last load in this process, by file: the keep decision is made before the DiT loads.
_SHAPES = {}


def keep_encoder_decision(*, free_now, placed, shape, budget_cap, reserved, vae_held, width, height, sequence_rows,
                          context=0, host_free=None):
    """(keep the text encoder on the card after this picture's encoding?, facts).

    The encoder stays only when the picture's planned placement (layers on the card, host mode, decoder tiling) is
    the same with the encoder on the card as without it, so the picture is made exactly as it would be after the
    encoder left; a saved conditioning is then used and the next encoding needs no load. ``free_now`` is the card's
    free memory now, ``placed`` the encoder bytes on the card now, ``reserved`` what this process holds,
    ``context`` the CUDA context this process has yet to create; ``budget_cap`` is the request's card limit."""
    if free_now is None or shape is None:
        return False, dict(reason='free memory or the picture model\'s shape unknown')
    from .image_policy import plan_image
    canvas_h, canvas_w = h3_dit.canvas_size(height, width)
    encoder_bytes = placed or ENCODER_CARD_ESTIMATE

    def placement(free):
        budget = max(0, min(budget_cap, free + reserved) - vae_held)
        plan = plan_image(gpu_budget_bytes=budget, host_available_bytes=host_free, width=canvas_w, height=canvas_h,
                          shape=shape, sequence_rows=sequence_rows)
        # What this picture runs with. Not part of it: the plan's own text-encoder layers (H3 encodes in the
        # resident worker, never from this plan) and the DiT blocks left on the card after the picture
        # (dit_kept_layers: a block fewer costs the next picture well under a second, against seconds of encoder load).
        return (plan.dit_resident_layers, plan.vae_tiling, plan.vae_tile_size, plan.host_mode,
                plan.feasible), plan.dit_kept_layers

    released, released_after = placement(free_now + placed - context)
    kept, kept_after = placement(free_now - (0 if placed else encoder_bytes) - context - ENCODER_KEEP_MARGIN)
    facts = dict(free_gib=round(free_now / 2**30, 2), encoder_gib=round(encoder_bytes / 2**30, 2),
                 placed=bool(placed), resident_layers_kept=kept[0], resident_layers_released=released[0],
                 kept_after_kept=kept_after, kept_after_released=released_after)
    if kept != released:
        return False, dict(facts, reason='the picture would be placed differently with the encoder on the card')
    return True, dict(facts, reason='the picture is placed the same with the encoder on the card')


def _driver_free_bytes():
    """Free memory of this process's card from the driver's tool; reading it with CUDA would put this process's context on the
    card before the encoder asks for its 5 GiB. None when it cannot be read, or when it is not known which of several cards
    this one is: the tool lists every card, whatever CUDA_VISIBLE_DEVICES says."""
    import subprocess
    from ..current_card import single
    card = single()
    try:
        out = subprocess.run(['nvidia-smi', '--query-gpu=memory.free', '--format=csv,noheader,nounits',
                              *(['-i', card] if card else [])], capture_output=True, text=True, timeout=10, check=True).stdout
        free, = out.split()
        return int(float(free) * 2**20)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def give_back_resident(endpoint, leave=False):
    """Have the resident worker give back every model it holds; whether it did. Its process and context stay, or go too
    with ``leave``."""
    from ..locking import runtime_lock
    from ..resident_process import ENV, SessionRestarted, release_idle_cache
    try:
        with runtime_lock() as descriptor:
            release_idle_cache(dict(os.environ, **{ENV: str(endpoint)}), descriptor, trim=not leave)
        return True
    except SessionRestarted:
        return True  # the worker left, and with it all it held
    except Exception as error:  # the picture is tried with what is free
        print('The text encoder on the card was not given back: %s: %s' % (type(error).__name__, error), file=sys.stderr, flush=True)
        return False


def hold_to_free(floor, *, budget, free, limit, total):
    """What is estimated not to fit, or barely, is tried all the same, held to what is free (this process's own memory
    included): a real shortage then says so and the picture steps down. Left alone, Windows would go on in system memory, about
    a thousand times slower, with no error. ``budget`` is what the plan has, a kept decoder left out. Whether it is held."""
    tight = floor + FIT_ALLOWANCE > budget and not card_room.lifted()
    if tight or card_room.tight():
        card_room.hold(torch, min(limit, free) if tight else None)
        if not tight and limit < total:
            account.hold(card_room.CARD, cap=limit)
        card_room.tight(tight)      # the next picture that fits has the whole card again
    return tight


class Cancelled(Exception):
    pass


def upright_size(image):
    """(width, height) of a PIL picture as it is read: EXIF orientations 5 to 8 turn it on its side."""
    return image.size[::-1] if image.getexif().get(0x0112) in (5, 6, 7, 8) else image.size


def reference_copies(references, edge=REFERENCE_SHORT_EDGE[1]):
    """[(vae copy, vision copy)] of PIL references: read upright, RGB, each copy sized for its consumer. ``edge`` is
    the upper bound of the VAE copy's short edge."""
    from PIL import Image, ImageOps
    copies = []
    for image in references:
        image = ImageOps.exif_transpose(image).convert('RGB')
        if min(image.size) < SIDE_MULTIPLE:
            raise ValueError(f'A reference image needs at least {SIDE_MULTIPLE} pixels on each side, got {image.size}.')

        def fit(low, high):
            size = bound_short_edge(*image.size, low, high)
            return image if image.size == size else picture_size.resize(image, size, Image.LANCZOS)
        copies.append((fit(REFERENCE_SHORT_EDGE[0], edge), fit(VISION_SHORT_EDGE, VISION_SHORT_EDGE)))
    return copies


def reference_sequence_rows(copies):
    """Rows the references add to the transformer's sequence: their latent patches and their vision tokens."""
    return reference_fit.sequence_rows([(vae_copy.size, vision_copy.size) for vae_copy, vision_copy in copies])


class ReferencesTooLarge(MemoryError):
    """The card had no room to read the references with the words."""


def plan_facts(plan, stack, *, budget, total, shared_card, capped, canvas, sequence_rows, sparing=False, resident=None):
    """Numbers and fixed words of the placement this request was planned with, for the worker's ``plan`` row.

    The row reaches the service before the first step, so a report keeps it when the worker ends without
    answering (a native abort leaves nothing else).
    """
    facts = dict(canvas=[int(canvas[0]), int(canvas[1])], resident_layers=int(plan.dit_resident_layers if resident is None else resident),
                 kept_layers=None if plan.dit_kept_layers is None else int(plan.dit_kept_layers),
                 vae_tiling=bool(plan.vae_tiling), vae_tile_size=int(plan.vae_tile_size), host_mode=plan.host_mode,
                 feasible=bool(plan.feasible), planned_peak_bytes=int(plan.peak_allocated_bytes),
                 budget_bytes=int(budget), card_total_bytes=int(total), shared_card=bool(shared_card),
                 capped=bool(capped), sequence_rows=int(sequence_rows), sparing=bool(sparing))
    try:
        facts['card_free_bytes'] = int(account.left(card_room.CARD))
    except Exception:
        pass
    try:
        facts.update(pinned_layers=int(stack.pinned_layers), pinned_bytes=int(stack.pinned_bytes))
    except Exception:
        pass
    return facts


def card_budget(vram_gib):
    """Bytes of the card this request may use: the caller's limit less this process's CUDA context (which the
    allocator limit does not count), else the whole card."""
    total = torch.cuda.get_device_properties(0).total_memory
    return int(min(vram_gib * 2**30, total)) - PICTURE_CONTEXT if vram_gib else total


def usable_bytes(vram_gib):
    """What the allocator can really have: the capped budget, or the whole card less this process's CUDA context."""
    return card_budget(vram_gib) if vram_gib else card_budget(None) - PICTURE_CONTEXT


def denoise_floor_bytes(copies, width, height):
    """The denoising stage's peak with nothing resident: the least any plan for these references needs."""
    return reference_fit.floor_bytes(reference_sequence_rows(copies), width, height)


# The staging reserve and the floor beside a kept DiT live in keep.py, which the page's process (no torch) reads too.
from .keep import HOST_LEAST_BYTES, HOST_STAGING_RESERVE, host_floor  # noqa: E402,F401


def host_free_bytes():
    """Physical host memory available now, or None when it cannot be read."""
    try:
        from ..system import system_memory
        memory = system_memory()
        return int(memory.get('physical_available_bytes') or memory['available_bytes'])
    except Exception:
        return None


def host_pin_budget(free_bytes=None, reserve=HOST_STAGING_RESERVE):
    """Most bytes of weights to lock for this load, or None when host memory cannot be read.

    The lock capacity is read once, at load, and nothing allocated afterwards is charged to it; the staging
    reserve is charged here so a tight machine locks fewer layers instead of running out of memory later in
    the request. Locking changes transfer speed only, never the numbers.
    """
    if free_bytes is None:
        try:
            from ..system import system_memory
            memory = system_memory()
            free_bytes = memory.get('physical_available_bytes') or memory['available_bytes']
        except Exception:
            return None
    from ..system import HOST_WEIGHT_HEADROOM
    return max(0, int(free_bytes) - HOST_WEIGHT_HEADROOM - reserve)


def _tensor_bytes(value):
    """Bytes of the tensors held by a module, or by nested tuples, lists and dicts of them (a decoder object)."""
    if isinstance(value, torch.Tensor):
        return value.numel() * value.element_size() if value.is_cuda else 0
    if hasattr(value, 'parameters'):
        return sum(_tensor_bytes(t) for t in value.parameters())
    if isinstance(value, dict):
        value = value.values()
    elif hasattr(value, '__dict__') and not isinstance(value, (list, tuple)):
        value = vars(value).values()
    if isinstance(value, (list, tuple)) or hasattr(value, '__iter__') and not isinstance(value, (str, bytes)):
        return sum(_tensor_bytes(v) for v in value)
    return 0


def _encoding_has_begun(log):
    """Whether the encoder worker's log says the weights are on the card and the prompt is being encoded."""
    try:
        text = Path(log).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return False
    for line in text.splitlines():
        if 'encoder_phase' in line:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get('event') == 'encoder_phase' and row.get('stage') == 'encoder_compute':
                return True
    return False


def _report_encoder_load(report, log):
    """Say the text encoder is loading until ``log`` shows the encoding itself; returns the function that stops
    watching. Loading takes most of the time (a process, 15 GB of weights); encoding a prompt takes seconds."""
    report('text_load', 0, 1)
    done = threading.Event()

    def watch():
        while not done.wait(.25):
            if _encoding_has_begun(log):
                report('encode', 0, 1)
                return

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()

    def stop():
        done.set()
        thread.join()
    return stop


def _encode(prompt, *, encoder, comfy_root, comfy_python, model_paths, vram_gib, ram_gib, vision_images=(),
            resident_endpoint=None, release_gpu=True, loading=None):
    """Run the shared text encoder in its own process and return the saved conditioning."""
    import os
    import sys
    from ..resident_process import ENV
    # With the video worker alive the encoder is taken from (and left in) its ModelBank; a worker that is gone
    # makes ``child`` fall back to the short-lived process by itself.
    previous = os.environ.get(ENV)
    if resident_endpoint:
        os.environ[ENV] = resident_endpoint
    watched = dict(loading=loading) if loading else {}
    try:
        try:
            return _encode_once(prompt, encoder, comfy_root, comfy_python, model_paths, vram_gib, ram_gib, vision_images,
                                release_gpu=release_gpu, **watched)
        except MemoryError as error:
            import json
            from ..encoder_commit import ENCODER_GPU_FLOOR, commit_exhausted
            if not commit_exhausted(error):
                raise
            # Windows commit ran out while the weights were placed (physical RAM may be free). Once more with the
            # card's share of the weights cut to the floor: the layers beyond it stream from the checkpoint, which
            # commit does not charge, and the arithmetic is the same.
            retry_gib = ENCODER_GPU_FLOOR / 2**30
            print(json.dumps({'event': 'encoder_commit_retry', 'vram_gib': retry_gib}), flush=True)
            return _encode_once(prompt, encoder, comfy_root, comfy_python, model_paths,
                                min(vram_gib, retry_gib) if vram_gib else retry_gib, ram_gib, vision_images,
                                release_gpu=release_gpu, **watched)
    except BaseException as error:
        # The caller's classifier keeps only a code; the text of the failure goes to the worker's log.
        print('H3 encode failed: %s: %s' % (type(error).__name__, log_tail(str(error), 2000)), file=sys.stderr, flush=True)
        raise
    finally:
        if resident_endpoint:
            if previous is None:
                os.environ.pop(ENV, None)
            else:
                os.environ[ENV] = previous


def _encode_once(prompt, encoder, comfy_root, comfy_python, model_paths, vram_gib, ram_gib, vision_images=(),
                 release_gpu=True, loading=None):
    from .. import encode as encode_command
    import sys
    with tempfile.TemporaryDirectory(prefix='freevideo-h3img-') as directory:
        prompt_file = Path(directory) / 'prompt.txt'
        prompt_file.write_text(prompt, encoding='utf-8')
        out = Path(directory) / 'cond.pt'
        pictures = []
        for index, image in enumerate(vision_images):
            pictures.append(Path(directory) / f'picture-{index + 1}.png')
            image.save(pictures[-1], format='PNG', compress_level=1)
        stop = _report_encoder_load(loading, out.with_suffix('.encoding.log')) if loading else None
        arguments = argparse.Namespace(
            prompt_file=prompt_file, out=out, encoder=encoder,
            comfy_root=Path(comfy_root) if comfy_root else None, model_paths=Path(model_paths) if model_paths else None,
            comfy_python=comfy_python or sys.executable, vram_gib=vram_gib, ram_gib=ram_gib, attention='auto',
            gpu_reserve_gib=None, ram_reserve_gib=None, release_gpu=release_gpu,
            # A kept encoder gives back only the encoding's working memory, which the picture plans with.
            empty_cache=not release_gpu, h3_image_references=pictures, picture=True)
        try:
            encode_command.run(arguments)
        finally:
            if stop:
                stop()
        return torch.load(out, map_location='cpu', weights_only=False)


def reference_moments(copies, vae_path, device, *, cache=True, cache_root=None, stats=None, before_load=None):
    """Posterior moments ([1, 48, h, w] float32 on the CPU) of each reference's VAE copy, read from or kept in the
    input cache the video references use; the encoder loads only when one is missing, after ``before_load()``."""
    import hashlib
    import numpy as np
    from .h3_vae import H3ImageEncoder, PIXEL_MEAN, PIXEL_STD
    store = None
    if cache:
        try:
            from ..media_encoding import _latent_cache
            store = _latent_cache(cache_root, Path(vae_path).parent.parent, device, recipe=REFERENCE_CACHE_RECIPE)
        except Exception:
            store = None
    out, keys, encoder, hits = [], [], None, 0
    work = Path(tempfile.mkdtemp(prefix='freevideo-h3ref-'))
    try:
        for vae_copy, _ in copies:
            pixels = np.asarray(vae_copy, dtype=np.uint8)
            pixels = pixels[:pixels.shape[0] // 16 * 16, :pixels.shape[1] // 16 * 16]
            key = 'h3-image-reference:%s:%dx%d' % (hashlib.sha256(np.ascontiguousarray(pixels).data).hexdigest(),
                                                   pixels.shape[1], pixels.shape[0])
            moments = None
            if store is not None:
                from ..media_encoding import _cached_latent
                moments = _cached_latent(store, key, work)
            if moments is None:
                if encoder is None:
                    if before_load is not None:
                        before_load()
                    encoder = H3ImageEncoder.load(str(vae_path), device)
                tensor = torch.from_numpy(np.ascontiguousarray(pixels)).to(device).permute(2, 0, 1)[None].float()
                mean = torch.tensor(PIXEL_MEAN, device=device).view(1, 3, 1, 1)
                std = torch.tensor(PIXEL_STD, device=device).view(1, 3, 1, 1)
                moments = encoder.moments((tensor / 255.0 - mean) / std).cpu()
                if store is not None:
                    from ..media_encoding import _remember_latent
                    _remember_latent(store, key, moments, work)
            else:
                hits += 1
            out.append(moments)
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)
        del encoder
    if stats is not None:
        stats['reference_cache_hits'] = hits
    return out


def small_parts_to_card(model, device, *, sparing=False):
    """The embedders and tables on the card; ``sparing`` leaves those of the words in host memory (``h3_dit.TEXT_PARTS``)."""
    for name, child in model.named_children():
        if name != 'blocks':
            child.to('cpu' if sparing and name in h3_dit.TEXT_PARTS else device)
    model.adaln_t_table = model.adaln_t_table.to(device)


def load_dit(dit_path, device, host_free, *, mapped=True, sparing=False):
    """(model, stack): the DiT with its small parts on the card (``small_parts_to_card``) and its blocks in a streamed
    stack that locks as much of the host as ``host_free`` allows; no block is on the card yet."""
    from .image_stream import StreamedStack, checkpoint_layer_source
    model = load_h3_dit(str(dit_path), 'cpu', mapped=mapped)
    small_parts_to_card(model, device, sparing=sparing)
    source = checkpoint_layer_source(str(dit_path), list(model.blocks)) if mapped else None
    # Layers the host cannot keep locked are read from the file ahead of their
    # use through the staging buffer, one device slot (see LayerOffloader).
    pin_cap = host_pin_budget(host_free)
    stack = (StreamedStack(model.blocks, name='h3', device=device, weight_source=source,
                           prefetch=os.environ.get('FREEVIDEO_H3_DEVICE_PREFETCH') == '1',
                           host_prefetch=True, max_pin_bytes=pin_cap) if source is not None
             else StreamedStack(model.blocks, name='h3', device=device, max_pin_bytes=pin_cap))
    return model, stack


# H3 Image's decoder works in small tiles, one row at a time, whatever the picture's size: 1.17 GiB at 4 MP with its own
# 0.75 GiB of weights, where the Qwen-Image decoder the plan is made for takes 18 GiB. Planned as that one, a 24 GB card
# gave back 41 of its 46 blocks before every decode and the next picture read them again.
DECODE_BASE, DECODE_PER_MP = int(1.6 * 2**30), int(.06 * 2**30)


def picture_shape(model, stack):
    from .image_policy import ImageShape
    shape = ImageShape.measure(list(model.blocks), None)
    # Blocks the host did not keep read from the checkpoint file when used and hold no bytes between calls, so a
    # measure of the modules alone gives 0 for them and the plan puts every block on the card. The stack's layout
    # keeps their real sizes.
    return ImageShape(**{**shape.__dict__, 'steps': 6, 'te_layers': 0,
                         'decode_base_bytes': DECODE_BASE, 'decode_mp_bytes': DECODE_PER_MP,
                         'dit_block_bytes': max(shape.dit_block_bytes, int(getattr(stack, 'layer_bytes', 0) or 0))})


def small_parts_to_host(model):
    """The embedders and tables (about 1 GiB) leave the card; the next picture puts them back."""
    for name, child in model.named_children():
        if name != 'blocks':
            child.to('cpu')
    model.adaln_t_table = model.adaln_t_table.to('cpu')


# The picture a warm-up prepares for: the default size, no references.
PREPARE_SIZE = (1024, 1024)


def prepare(dit_path, vae_path, *, kept, resident_endpoint=None, should_stop=lambda: False, stats=None):
    """Leave the DiT and the decoder in ``kept`` as a picture of the default size leaves them, before any prompt is
    known, so the next picture starts sampling right after its encoding. Returns what happened, as a word.

    The card keeps only what leaves the resident text encoder the room its encoding needs
    (``resident_encode_decision``), so the next encoding is never moved to a short process by this; with too little
    room the blocks stay in host memory. ``KeptModels.keep`` decides whether the host can hold them at all.
    ``should_stop()`` ends it between steps; what is already loaded stays kept, as the next picture would load it."""
    stats = stats if stats is not None else {}
    if kept is None:
        return 'no_kept'
    from .h3_vae import H3ImageDecoder
    from .image_policy import plan_image
    torch.set_grad_enabled(False)
    device = torch.device('cuda')
    placed = placed_encoder_bytes(resident_endpoint) if resident_endpoint else 0
    encoder_room = max(0, RESIDENT_ENCODE_MIN_FREE - placed) if resident_endpoint else 0
    host_free = host_free_bytes()
    canvas_h, canvas_w = h3_dit.canvas_size(*PREPARE_SIZE)
    tick = time.perf_counter()
    held = kept.items.get('dit')
    if held is not None and held[0] == str(dit_path):
        # Already kept: only blocks that were moved to the host for room go back to the card, from their locked
        # host copy; nothing is read from the file again.
        model, stack = held[1]
        budget = max(0, min(card_budget(None), card_room.room(torch)) - encoder_room)
        plan = plan_image(gpu_budget_bytes=budget, host_available_bytes=None, width=canvas_w, height=canvas_h,
                          shape=picture_shape(model, stack), sequence_rows=0)
        before = getattr(stack, 'resident', 0)
        if not should_stop() and (plan.dit_kept_layers or 0) > before:
            small_parts_to_card(model, device)
            stack.set_resident(plan.dit_kept_layers)
        stats.update(prepare_kept_before=before)
        state = 'kept' if getattr(stack, 'resident', 0) == before else 'returned'
    else:
        if host_free is not None and host_free < host_floor():
            return 'host_memory'
        budget = max(0, min(card_budget(None), card_room.room(torch)) - encoder_room)
        model, stack = load_dit(dit_path, device, host_free)
        try:
            plan = plan_image(gpu_budget_bytes=budget, host_available_bytes=host_free, width=canvas_w, height=canvas_h,
                              shape=picture_shape(model, stack), sequence_rows=0)
            if not should_stop():
                stack.set_resident(plan.dit_kept_layers or 0)
            if not kept.keep('dit', str(dit_path), (model, stack), stack):
                stack.close()
                free_host_memory()
                return 'host_memory'
        except BaseException:
            stack.close()
            raise
        state = 'prepared'
    kept.budget = budget
    del model, stack
    if not should_stop() and 'vae' not in kept.items:
        decoder = H3ImageDecoder.load(str(vae_path), device)
        if not kept.keep('vae', str(vae_path), decoder, None):
            del decoder
    torch.cuda.empty_cache()

    def short():
        return card_room.idle_free(torch) + placed < RESIDENT_ENCODE_MIN_FREE

    # The plan is an estimate: what the card really has left decides, the decoder first, then the blocks.
    if resident_endpoint and short() and 'vae' in kept.items:
        kept.close_entry(kept.items.pop('vae'))
        torch.cuda.empty_cache()
    if resident_endpoint and short():
        model, stack = kept.items['dit'][1]
        stack.set_resident(0)
        small_parts_to_host(model)
        torch.cuda.empty_cache()
    stack = kept.items['dit'][2]
    stats.update(prepare_s=round(time.perf_counter() - tick, 2), prepare_budget_gib=round(budget / 2**30, 2),
                 prepare_resident=getattr(stack, 'resident', None), prepare_vae='vae' in kept.items)
    return 'stopped' if should_stop() else state


def generate(prompt, width, height, seed, references=None, progress_cb=None, cancel=None, *, dit_path, vae_path,
             encoder='qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors', comfy_root=None, comfy_python=None,
             model_paths=None, vram_gib=None, ram_gib=None, resident=None, cpu_noise=False, stats=None, mapped=True,
             preview=None, enter=None, reference_cache=True, reference_cache_root=None, resident_endpoint=None, kept=None,
             note=None, reference_edge=None, sparing=False, loras=()):
    """Return a PIL image for the prompt.

    ``progress_cb(stage, done, total)`` is called with stage in encode, denoise, decode;
    ``cancel()`` returning true stops at the next step. ``mapped`` leaves the checkpoint's tensors as views of the mapped file, so a host
    with less memory than the 21 GB of weights loads them and pins what live memory allows.
    ``resident`` overrides the planned
    layer count. ``stats`` (a dict) receives timings, the plan and the peak memory.
    ``preview`` is the sampler's ``preview_callback`` (see ``freevideo_engine.sampling_preview``); it never changes the picture.
    ``enter(stage)`` names the stage a failure belongs to without moving the progress, for a refusal that comes
    before the stage's first progress row.
    ``resident_endpoint`` is the video worker whose resident encoder does the text encoding. ``kept`` (a
    ``KeptModels``) holds the DiT stack and the decoder between requests. ``note(facts)`` receives the planned
    placement once, before the first step (see ``plan_facts``); it never changes the picture.
    ``reference_edge`` is the most the references' short edge may be, after a try that ran out of memory. ``sparing``, after such
    a try too: nothing is kept on the card and the work is done in small pieces, which a card with little free does from the
    start; slower, the same picture. Nothing is refused by
    an estimate: estimates choose what stays on the card and the references' size, and only a real shortage ends a picture.
    ``loras`` are ``{'path', 'strength'}`` entries, on the card for this picture's steps only.
    """
    references = list(references or [])
    if len(references) > MAX_REFERENCES:
        raise ValueError('too_many_images')
    stats = stats if stats is not None else {}
    report = progress_cb or (lambda *a: None)

    def check():
        if cancel is not None and cancel():
            raise Cancelled()

    check()
    lora_bytes = 0
    if loras:
        from . import h3_lora
        h3_lora.check(loras)
        lora_bytes = int(h3_lora.card_gib(loras) * 2**30)
    report('encode', 0, 1)
    # The largest the references fit at beside the resident encoder's worker, whose context is on the same card; where they
    # fit at no size, the worker leaves once the words are encoded and they are sized by what is then free.
    edges = [edge for edge in reference_fit.EDGES if reference_edge is None or edge <= reference_edge] or reference_fit.EDGES[-1:]
    sizes = [upright_size(image) for image in references]
    floor = lambda edge: reference_fit.floor_bytes(reference_fit.sequence_rows(
        [(reference_fit.vae_size(*size, edge), reference_fit.vision_size(*size)) for size in sizes]), width, height) + lora_bytes
    room = usable_bytes(vram_gib) - (reference_fit.BESIDE_ENCODER if resident_endpoint else 0) if references else 0
    fits = [edge for edge in edges if not references or floor(edge) + FIT_ALLOWANCE <= room]
    leave_encoder = bool(resident_endpoint) and not fits
    edge = (fits or edges)[0]
    copies = reference_copies(references, edge)
    encoder_worker = resident_endpoint
    shared_card = bool(resident_endpoint)
    placed = 0
    if resident_endpoint:
        # The resident encoder worker keeps its own CUDA context (about 0.8 GiB) on the card for good and encoding needs
        # 5 GiB: a card with less free than that plus the picture process's share encodes in a short process, as before.
        free_now = _driver_free_bytes()
        placed = placed_encoder_bytes(resident_endpoint)
        if copies and free_now is not None and not leave_encoder:
            # The same by what is free now: other programs have some of the card.
            held = card_room.own(torch) if torch.cuda.is_initialized() else -PICTURE_CONTEXT
            leave_encoder = (floor(edge) + reference_fit.BESIDE_ENCODER - RESIDENT_CONTEXT
                             > free_now + placed + held)
        shared_card = not leave_encoder
        # Blocks kept from the last picture make room for the encoder when it runs, so they count as free here.
        held_card = kept.card_bytes() if kept is not None else 0
        use_resident, why = resident_encode_decision(None if free_now is None else free_now + held_card, placed)
        stats['encode_resident_decision'] = why
        if not use_resident:
            stats['encode_resident'] = False
            if placed or leave_encoder:
                # What that worker holds would stay beside the short process and then beside the picture model.
                stats['encoder_given_back'] = give_back_resident(encoder_worker, leave=leave_encoder)
            resident_endpoint = None
    # A card with room for both keeps the encoder: the planner places the picture the same either way.
    keep_encoder = False
    if resident_endpoint and not leave_encoder:
        initialized = torch.cuda.is_initialized()
        held_dit = kept.items.get('dit') if kept is not None else None
        same_dit = held_dit is not None and held_dit[0] == str(dit_path)
        shape = picture_shape(*held_dit[1]) if same_dit else _SHAPES.get(str(dit_path))
        vae_held = _tensor_bytes(kept.items['vae'][1]) if kept is not None and 'vae' in kept.items else 0
        keep_encoder, why = keep_encoder_decision(
            free_now=free_now, placed=placed, shape=shape,
            budget_cap=vram_gib * 2**30 - PICTURE_CONTEXT if vram_gib else float('inf'),
            reserved=card_room.own(torch) if initialized else 0, vae_held=vae_held,
            host_free=None if same_dit else host_free_bytes(), width=width, height=height,
            sequence_rows=reference_sequence_rows(copies), context=0 if initialized else PICTURE_CONTEXT)
        stats['encoder_keep'] = why
    # An encoder left on the card that this picture does not keep (placed while the page was set up, after a video,
    # or after the last picture) leaves it only through an encoding: a saved conditioning would keep it there beside
    # the picture model for the whole picture. With the encoder already on the card the encoding itself is short,
    # and the model gets the card it would have had.
    # (Where its worker leaves anyway, a saved one is as good.)
    encoder_on_card = bool(resident_endpoint) and placed > 0 and not keep_encoder and not leave_encoder

    def make_encoder_room():
        """Only when an encoding really runs: a saved one leaves the kept blocks where they are."""
        if kept is None or not kept.items:
            return
        if not resident_endpoint:
            # A short process on a card too small for the resident encoder takes what it finds free.
            kept.give_back_device()
            if 'dit' in kept.items:
                small_parts_to_host(kept.items['dit'][1][0])
                torch.cuda.empty_cache()
        elif free_now is not None:
            kept.make_card_room((ENCODER_CARD_ESTIMATE + RESIDENT_CONTEXT + PICTURE_SHARE if keep_encoder
                                 else RESIDENT_ENCODE_MIN_FREE) - placed, free_now)

    from .colour_words import spelled
    words = spelled(prompt)  # the model's copy only: records and the page keep what was typed

    def compute():
        make_encoder_room()
        return _encode(words, encoder=encoder, comfy_root=comfy_root, model_paths=model_paths,
                       comfy_python=comfy_python, vram_gib=vram_gib, ram_gib=ram_gib,
                       vision_images=[vision for _, vision in copies], resident_endpoint=resident_endpoint,
                       release_gpu=not keep_encoder,
                       # An encoder already on the card has nothing to load.
                       loading=None if placed else report)

    tick = time.perf_counter()
    from . import prompt_cache
    try:
        cond = prompt_cache.encode(
            words, [vision for _, vision in copies], stats=stats, encoder=encoder, use_saved=not encoder_on_card,
            cache=prompt_cache.open_cache(encoder=encoder, comfy_root=comfy_root, comfy_python=comfy_python or sys.executable,
                                          model_paths=model_paths),
            compute=compute)
    except ValueError as error:
        # With references, no room on the card for the text encoder is answered as too many of them, not as a fault.
        from ..policy import ResourceBudgetError
        if not copies or not isinstance(error, ResourceBudgetError) or 'gpu' not in error.details['insufficient']:
            raise
        if enter is not None:
            enter('encode')
        raise ReferencesTooLarge('the card has no room to read these references') from error
    if leave_encoder and resident_endpoint:
        stats['encoder_given_back'] = give_back_resident(encoder_worker, leave=True)
    stats['encode_s'] = round(time.perf_counter() - tick, 2)
    report('encode', 1, 1)
    check()
    moments = []
    if copies:
        # The size they fit at in what is free now that the words are done; where none does, the smallest is tried.
        room, ceiling = card_room.readings(torch)
        room = card_room.size_room(room, ceiling)
        room = min(room, card_budget(vram_gib)) if vram_gib else room
        # The estimate is a quarter GiB or more above what was measured, on every size tried.
        smaller = edges[edges.index(edge):]
        chosen = next((edge for edge in smaller if floor(edge) - FIT_ALLOWANCE <= room), smaller[-1])
        if chosen != edge:
            edge, copies = chosen, reference_copies(references, chosen)
        stats['reference_short_edge'] = edge
        # Encoded before the DiT loads, so the card holds only the encoder and one batch of tiles.
        if enter is not None:
            enter('encode')
        report('references', 0, 1)
        tick = time.perf_counter()
        if vram_gib:
            account.off(card_room.CARD)
            account.hold(card_room.CARD, cap=card_budget(vram_gib))
        elif ceiling is not None:
            card_room.hold(torch, ceiling)   # not what the last picture was held to
        torch.cuda.reset_peak_memory_stats()
        # The encoder's peak (about 3 GiB) was never planned beside the blocks and decoder kept from the last picture.
        with card_steps.watched(torch):
            moments = reference_moments(copies, vae_path, torch.device('cuda'), cache=reference_cache,
                                        cache_root=reference_cache_root, stats=stats,
                                        before_load=kept.give_back_device if kept is not None else None)
        free_host_memory()
        stats.update(reference_encode_s=round(time.perf_counter() - tick, 2),
                     reference_encode_peak_gib=round(torch.cuda.max_memory_allocated() / 2**30, 2),
                     reference_sizes=[list(vae.size) for vae, _ in copies],
                     text_tokens=int(cond['prompt_embeds'].shape[-2]))
        report('references', 1, 1)
    check()

    from .h3_vae import H3ImageDecoder, to_unit
    from .image_policy import plan_image
    from PIL import Image
    torch.set_grad_enabled(False)
    device = torch.device('cuda')
    total = torch.cuda.get_device_properties(0).total_memory
    # Plan against what the card really has free plus what this process already holds, never against its whole size
    # or the caller's limit alone: a resident video worker's text encoder, another program, or this process's own
    # CUDA context may already hold part of it, and the planner fills whatever it is given with resident blocks.
    free = account.left(card_room.CARD)
    reserved = torch.cuda.memory_reserved()
    room, ceiling = card_room.readings(torch)
    budget = min(card_budget(vram_gib), room)
    # A decoder kept from the previous picture is not part of the next denoise plan.
    vae_held = 0
    if kept is not None and 'vae' in kept.items:
        vae_held = _tensor_bytes(kept.items['vae'][1])
        budget -= vae_held
    budget -= lora_bytes
    # budget = min(limit, free at plan time + this process's cached memory (reserved)) - the kept decoder
    stats['budget_parts_gib'] = dict(free=round(free / 2**30, 2), reserved=round(reserved / 2**30, 2),
                                     kept_vae=round(vae_held / 2**30, 2),
                                     allocated=round(torch.cuda.memory_allocated() / 2**30, 2))
    stats['budget_gib'] = round(budget / 2**30, 2)
    if kept is not None:
        kept.budget = budget
    if ceiling is not None:
        # Windows: held once the blocks are placed, below. What the last picture was held to is no measure for this one.
        card_room.hold(torch, None)
    if vram_gib:
        # The allocator limit is the caller's limit; the plan above already keeps inside the smaller budget, and a
        # limit that also left out the kept decoder would count it twice.
        account.off(card_room.CARD)
        account.hold(card_room.CARD, cap=card_budget(vram_gib))
    least_only = sparing
    if hold_to_free(denoise_floor_bytes(copies, width, height), budget=budget, free=room,
                    limit=card_budget(vram_gib), total=total):
        stats['held_to_free'] = sparing = True
    # Held to no limit because everything else fell short: what goes over the card is in the computer's memory, so little of it.
    sparing = sparing or card_room.lifted()
    if sparing:
        stats['sparing'] = True
    canvas_h, canvas_w = h3_dit.canvas_size(height, width)
    # A stage of its own: the picture model often loads longer than the text takes, and the page, the time estimate
    # and the diagnostic report all read these rows.
    report('load', 0, 1)
    tick = time.perf_counter()
    # Read before the weights are loaded. A kept model is given back when the host no longer covers its working
    # room, and the load below then locks only what the host has now.
    host_free = host_free_bytes()
    held = kept.take('dit', str(dit_path), host_free) if kept is not None else None
    if held is not None:
        host_free = None  # the kept model already holds its locked copy
    elif kept is not None and host_free is not None:
        host_free = host_free_bytes()  # the give-back above returned its locked planes
    if held is not None:
        model, stack = held
        stats['dit_kept'] = True
        # The encoder's or another program's need, or a small card, may have sent the non-block parts to the host.
        small_parts_to_card(model, device, sparing=sparing)
    else:
        model, stack = load_dit(dit_path, device, host_free, mapped=mapped, sparing=sparing)
    shape = picture_shape(model, stack)
    _SHAPES[str(dit_path)] = shape
    plan = plan_image(gpu_budget_bytes=budget, host_available_bytes=host_free, width=canvas_w, height=canvas_h,
                      shape=shape, sequence_rows=reference_sequence_rows(copies))
    if least_only and resident is None:
        resident = 0
    stack.set_resident(plan.dit_resident_layers if resident is None else resident)
    if ceiling is not None:
        # Past this Windows goes on in system memory, many times slower, and says nothing.
        card_room.hold(torch, min(card_budget(vram_gib), ceiling))
    stats.update(load_s=round(time.perf_counter() - tick, 2), canvas=[canvas_h, canvas_w],
                 resident=plan.dit_resident_layers if resident is None else resident,
                 planned_peak_gib=round(plan.peak_allocated_bytes / 2**30, 2), host_mode=plan.host_mode)
    if note is not None:
        try:
            note(plan_facts(plan, stack, budget=budget, total=total, shared_card=shared_card, capped=bool(vram_gib),
                            canvas=(canvas_h, canvas_w), sequence_rows=reference_sequence_rows(copies), sparing=sparing,
                            resident=resident))
        except Exception:
            pass
    generator = torch.Generator('cpu' if cpu_noise else device).manual_seed(seed)
    # The released order: each reference's posterior sample, then the image's noise, then each reference's noise.
    from .h3_vae import reference_latents
    ref_latents = [reference_latents(m.to(device), generator, 'cpu' if cpu_noise else None) for m in moments]

    giving = card_steps.begin(torch, stack, None if ceiling is None else min(card_budget(vram_gib), ceiling))

    def step(i, n):
        check()
        if giving is not None:
            giving.step()
        card_steps.stepped(i, n)
        report('denoise', i, n)

    def give(size):
        return stack.release_card(size) if hasattr(stack, 'release_card') and stack.offloader.at_boundary else 0

    tick = time.perf_counter()
    branches, before = None, card_steps.gave
    try:
        if loras:
            branches = h3_lora.H3Loras(loras, device)
            stats['lora_mib'] = round(branches.bytes / 2**20)
            branches.attach(model)
        with card_steps.watched(torch, give), h3_dit.row_slices(h3_dit.SMALL_ROW_SLICE if sparing else h3_dit.ROW_SLICE):
            latents = h3_dit.sample(model, cond['prompt_embeds'], cond['text_token_tags'], canvas_h // 16, canvas_w // 16,
                                    generator, noise_device='cpu' if cpu_noise else None, step_callback=step,
                                    preview_callback=preview, references=ref_latents)
        torch.cuda.synchronize()
        stats['sample_s'] = round(time.perf_counter() - tick, 2)
        peak = max(torch.cuda.max_memory_allocated(), giving.peak if giving is not None else 0)
        stats['denoise_peak_gib'] = round(peak / 2**30, 2)
    finally:
        if giving is not None:
            giving.close()
        if branches is not None:
            branches.detach()
            branches = None
        # The decoder, a waiting model's blocks and other programs have this room.
        int8_linear.forget_activation()
        if kept is not None and resident is None and plan.dit_kept_layers is not None and stack.offloader.at_boundary:
            # The decode stage was planned with this many blocks on the card.
            stay = plan.dit_kept_layers if card_steps.gave == before else min(plan.dit_kept_layers, stack.resident)
            stack.set_resident(stay if giving is None else giving.most(stay))
        if (kept is not None and stack.offloader.at_boundary
                and kept.keep('dit', str(dit_path), (model, stack), stack)):
            stats['dit_kept_after'] = True
        else:
            stack.close()
        del model, stack
        # Nothing is cleared while the weights stay: ModelBank-style room checks (KeptModels.keep) decided that.
        if kept is None or 'dit' not in kept.items:
            free_host_memory()
    report('denoise', 6, 6)
    check()
    report('decode', 0, 1)
    torch.cuda.reset_peak_memory_stats()
    decoder = kept.take('vae', str(vae_path)) if kept is not None else None
    stats['vae_kept'] = decoder is not None
    if decoder is None:
        decoder = H3ImageDecoder.load(str(vae_path), device)
    with card_steps.watched(torch, kept.give_blocks if kept is not None else None):
        pixels = to_unit(decoder.decode(latents.to(device)[None], normalized=True))
    image = Image.fromarray((pixels[0].clamp(0, 1) * 255).round().byte().permute(1, 2, 0).cpu().numpy())
    stats['decode_peak_gib'] = round(torch.cuda.max_memory_allocated() / 2**30, 2)
    if kept is None or not kept.keep('vae', str(vae_path), decoder, None):
        del decoder
        free_host_memory()
    report('decode', 1, 1)
    if shared_card:
        # The next picture's text encoding runs in another process on this card: give back the allocator's cache.
        torch.cuda.empty_cache()
        stats['held_after_gib'] = dict(allocated=round(torch.cuda.memory_allocated() / 2**30, 2),
                                       reserved=round(torch.cuda.memory_reserved() / 2**30, 2))
    return image

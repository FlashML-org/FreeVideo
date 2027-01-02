# Copyright 2026 The MiniMax and HuggingFace Teams. All rights reserved.
# Copyright 2026 FreeVideo contributors.
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy at http://www.apache.org/licenses/LICENSE-2.0
"""The video decoder with ConvRot INT8 matrices, all of it on the card, several tiles at a time.

Each decoder block has four matrix products: q, k and v as one, the attention's output, and the two of the feed-forward.
Their weights become INT8 rows as in the video model (int8_ops), 2.42 GB instead of 4.85 in FP16, so a card that had to
read part of the FP16 decoder again for every clip keeps the whole INT8 one. The precision around them is that of the FP16
decoder: matrix outputs in FP16; normalization, residual scales and the residual itself in FP32.

On an RTX PRO 6000 a whole decode at 1344x768, sound and file included: 243 frames took 13.5 s instead of 18.8, 124 frames
9.7 s instead of 12.0; within 7.2 GB, 16.2 s instead of 22.7. The frames are 56 to 59 dB from those of the FP16 decoder; people
who compared both films blind saw no difference.

The work between the matrices has two forms. Fused joins it with its neighbours in the kernels of vae_kernels: a block of 28
tiles took 16.1 ms there instead of 20.1. Operations keeps every step a function of its own, to compare with, and for a
computer where a fused kernel does not compile.

How many tiles are computed together follows the free memory of the card, so it must not change the picture. The INT8 products
are exact in int32 and scaled row by row; the projections in and out of the network run tile by tile, as in vae_tiles; the
fused kernels work row by row with fixed block sizes, and the separate normalizations are compiled with one kernel choice
for every number of rows (compiling()).

FREEVIDEO_VAE_INT8=separate asks for the separate steps, =off for the FP16 decoder. Fused kernels that fail give way to the
separate steps, with the same weights; whatever INT8 cannot do, or fails at, is decoded by the FP16 decoder (decode.py).
"""
import contextlib
import functools
import json
import math
import os
import time

import torch
import torch.nn.functional as F

from .vae_tiles import TileDecoder

SWITCH = 'FREEVIDEO_VAE_INT8'
# The epsilon of every RMS normalization in the decoder; a decoder with another one is refused.
EPS = 1e-5
# Tiles computed together, most first. Measured on the first clip of a finished 1344x768 video, 28 tiles, on an RTX PRO 6000: four take
# 0.574 s and 0.50 GB beside the weights; five to 28 take 0.579 to 0.583 s and up to 1.66 GB, two 0.616 s, one 0.690 s. Every number
# gave the same bytes.
TOGETHER = (4, 2, 1)
# Free memory loading needs beside the finished INT8 weights: what vae_weights.PLACED_BYTES lets wait in FP16, a group that is
# not complete yet, and the FP32 planes of one conversion.
LOAD_BYTES = 768 << 20
# The INT8 decoder on the card, everything of it.
WEIGHT_BYTES = 2424766464
# Why a decode that asked for INT8 ran in FP16. The words go into the run record.
REASONS = ('linear_cache_off', 'wide_numbers', 'ten_bit', 'not_compiled', 'portable', 'kernel_failed', 'gpu_memory', 'invalid_pixels', 'error', 'kept_models', 'not_measured')

_broken = {}        # what failed in this process in a way that would only repeat itself: 'fused' or 'separate' (then all of INT8), and why


class Failed(RuntimeError):
    """The INT8 decode could not go on; the FP16 decoder can. `reason` is one of REASONS."""
    def __init__(self, reason, error=None):
        super().__init__('The INT8 video decoder stopped (%s)%s' % (reason, '' if error is None else f': {type(error).__name__}: {error}'))
        self.reason = reason


def asked():
    """'fused' where nothing else is said, 'separate', or None: switched off."""
    value = os.environ.get(SWITCH, '').lower()
    return 'separate' if value == 'separate' else None if value in ('0', 'off', 'false') else 'fused'


def unusable(*, linear_compute_cache, wide_numbers, ten_bit, compile_decoder):
    """Why this decode stays with the FP16 decoder although INT8 was asked for, or None."""
    if not linear_compute_cache:
        return 'linear_cache_off'       # the plan computes from FP32 weights: this card was not measured with FP16 ones
    if wide_numbers:
        return 'wide_numbers'           # the second try of a decode that gave non-numbers
    if ten_bit:
        return 'ten_bit'                # its extra bits are finer than the difference between the two decoders
    if not compile_decoder:
        return 'not_compiled'           # kernels do not compile here
    if torch.version.hip:
        return 'not_measured'           # an AMD card: neither the kernels nor the seconds were measured on one
    if 'separate' in _broken:
        return _broken['separate']
    try:
        from .int8_ops import portable
    except Exception:
        return 'kernel_failed'
    return 'portable' if portable() else None       # PyTorch's own INT8 products were not measured here


def failure(error, own=False):
    """The Failed for an error the FP16 decoder can do better at, else None: a stopped request, host memory and a lost card stay
    what they are. With own=True the error came out of the INT8 decoder itself, where an unknown one counts too."""
    if isinstance(error, Failed):
        return error
    if (not isinstance(error, Exception) or isinstance(error, MemoryError)
            or type(error).__name__ in ('CancelledError', 'InterruptProcessingException')):
        return None
    from .adaptive import DEVICE_STATE_ERRORS
    from .decoded_pixels import InvalidPixels
    from .kernel_failure import OTHER, compile_failed
    text = f'{type(error).__name__}: {error}'.lower()
    if any(words in text for words in (*DEVICE_STATE_ERRORS, *OTHER) if words != 'out of memory'):
        return None
    if 'not enough memory' in text or 'defaultcpuallocator' in text:
        return None                     # host memory, which PyTorch reports with a plain RuntimeError
    if isinstance(error, torch.cuda.OutOfMemoryError) or 'cuda' in text and 'out of memory' in text:
        return Failed('gpu_memory', error)
    if isinstance(error, InvalidPixels):
        return Failed('invalid_pixels', error)
    if compile_failed(error):
        return Failed('kernel_failed', error)
    return Failed('error', error) if own else None


def remember(form, reason, error):
    """Later decodes of this process do not try again what cannot go better: every try costs a compile or a load. After a kernel
    that did not compile or load, later processes compile into a clean folder."""
    if reason not in ('kernel_failed', 'error'):
        return
    if reason == 'kernel_failed' and reason not in _broken.values():
        from .kernel_failure import clean_next_time
        clean_next_time(error, f'{type(error).__name__}: {error}'[:300])
    _broken[form] = reason


@contextlib.contextmanager
def guarded():
    """Errors of the INT8 decoder leave as Failed where the FP16 decoder can take over."""
    try:
        yield
    except Exception as error:
        failed = failure(error, own=True)
        if failed is None or failed is error:
            raise
        raise failed from error


# The separate steps between the matrices.

def _norm(value, weight):
    """RMS normalization in FP32; [rows, channels] -> FP16."""
    wide = value.float()
    return (wide * torch.rsqrt(wide.square().mean(-1, keepdim=True) + EPS) * weight).half()


def _gate(value):
    value, gate = value.chunk(2, dim=-1)
    return value * F.silu(gate)


def _add(residual, value, scale):
    return residual + value * scale


def _turn(query, key, cos, sin):
    """Queries and keys normalized in FP32 and turned by their position in FP16; [tiles, tokens, heads, channels] -> heads first."""
    result = []
    for value in (query, key):
        wide = value.float()
        value = (wide * torch.rsqrt(wide.square().mean(-1, keepdim=True) + EPS)).half()
        turned, rest = value[..., :cos.shape[-1]], value[..., cos.shape[-1]:]
        first, second = turned.chunk(2, dim=-1)
        result.append(torch.cat([turned * cos + torch.cat([-second, first], -1) * sin, rest], -1).transpose(1, 2))
    return result


class Operations:
    """The blocks of the network with every step between the matrices on its own."""
    name = 'separate'
    # Bytes per token and channel at the widest moment of a block, the gate of the feed-forward: the residual (FP32), the
    # normalized input (FP16), the first matrix's output of 8 channels and the gated one of 4 (FP16). With the 1797 tokens of
    # 2048 channels of a 256-pixel tile, 110 MB per tile and 3.1 GB for 28.
    network_bytes = 4 + 2 + 8 * 2 + 4 * 2

    def __init__(self, compiled):
        wrap = functools.partial(torch.compile, dynamic=False) if compiled else lambda function: function
        self.compiled = compiled
        self.norm, self.add, self.turn, self.gate = (wrap(function) for function in (_norm, _add, _turn, _gate))

    def run(self, blocks, hidden, rope, tiles):
        """`hidden` is [tiles x tokens, channels] in FP32; the residual after the last block."""
        with compiling():
            for block in blocks:
                hidden = self.add(hidden, self._attention(block, hidden, rope, tiles), block.scale1)
                hidden = self.add(hidden, block.back(self._gated(block, hidden)), block.scale2)
        return hidden

    def _attention(self, block, hidden, rope, tiles):
        rows, channels = hidden.shape
        query, key, value = block.qkv(self.norm(hidden, block.norm1)).view(tiles, rows // tiles, 3, block.heads, -1).unbind(2)
        query, key = self.turn(query, key, *rope)
        value = F.scaled_dot_product_attention(query, key, value.transpose(1, 2))
        del query, key
        return block.out(value.transpose(1, 2).reshape(rows, channels))

    def _gated(self, block, hidden):
        return self.gate(block.wide(self.norm(hidden, block.norm2)))


class Fused:
    """The same blocks in the kernels of vae_kernels. Each addition to the residual makes the INT8 rows of what follows it in the
    same pass, so a block hands them to the next one, and only the last sum stands alone. The residual changes in place."""
    name, compiled = 'fused', True
    # Bytes per token and channel at the two widest moments, which are equal. The attention: the residual (FP32), q, k and v as
    # one plane (v is a view of it), the turned q and k, and the output (FP16). The second matrix of the feed-forward: the
    # residual, the gated product of 4 channels (FP16) and its INT8 rows. 59 MB per tile and 1.6 GB for 28.
    network_bytes = max(4 + 3 * 2 + 2 * 2 + 2, 4 + 4 * 2 + 4)

    def run(self, blocks, hidden, rope, tiles):
        from . import vae_kernels as fused
        rows = fused.norm_quantize(hidden, blocks[0].norm1, EPS)
        for index, block in enumerate(blocks):      # every plane is let go as soon as it is read: network_bytes counts on it
            joined = block.qkv.product(rows)
            del rows
            query, key, value = fused.norm_turn(joined, *rope, block.heads, EPS, copy_value=False)
            del joined
            value = F.scaled_dot_product_attention(query, key, value)
            del query, key
            value = value.transpose(1, 2).reshape(hidden.shape)
            value = block.out.product(fused.rotate_quantize(value))
            rows = fused.add_norm_quantize(hidden, value, block.scale1, block.norm2, EPS)
            value = fused.gated_matmul(rows, block.wide.rows, block.wide.scale, block.wide.bias)
            del rows
            rows = fused.rotate_quantize(value)
            del value
            value = block.back.product(rows)
            del rows
            if index + 1 < len(blocks):
                rows = fused.add_norm_quantize(hidden, value, block.scale2, blocks[index + 1].norm1, EPS)
        return hidden.add_(value * block.scale2)


@functools.lru_cache(maxsize=None)
def operations(form, compiled=True):
    """One for a process, whatever is decoded: the separate steps are compiled once."""
    return Fused() if form == 'fused' else Operations(compiled)


@contextlib.contextmanager
def compiling():
    """Inductor's settings around the network, so that the same tile gives the same values beside any number of others.

    Deterministic mode takes one reduction kernel instead of timing several (vae_tiles). Batch-invariant mode, where PyTorch has
    it, makes that choice the same for few rows and for many. Each number of tiles is a shape of its own, and past the usual
    limit of eight PyTorch would go on without compiling.
    """
    import torch._dynamo
    from torch._inductor import config
    settings = dict(deterministic=True)
    if hasattr(config, 'batch_invariant'):
        settings['batch_invariant'] = True
    with config.patch(**settings), torch._dynamo.config.patch(recompile_limit=64):
        yield


class Int8Matrix(torch.nn.Module):
    """One or more Linears of the same input as INT8 rows with a scale each, in the convention of int8_ops."""

    def __init__(self, linears):
        super().__init__()
        from .int8_torch import rotate_quantize
        # A row of a weight is rotated and scaled as a row of activations is.
        parts = [rotate_quantize(linear.weight) for linear in linears]
        self.register_buffer('rows', torch.cat([rows for rows, _ in parts]))
        self.register_buffer('scale', torch.cat([scale for _, scale in parts]))
        self.register_buffer('bias', torch.cat([linear.bias.float() for linear in linears]))

    def product(self, quantized):
        from . import int8_ops
        return int8_ops.matmul(quantized, self.rows, self.scale, self.bias, out_dtype=torch.float16)

    def forward(self, value):
        from . import int8_ops
        quantized, scales = int8_ops.rotate_quantize(value)
        # That kernel's maximum passes over a NaN on the card; the pixels have to show it (vae_kernels._store_rows).
        return self.product((quantized, scales + value.reshape(-1, value.shape[-1]).sum(1, dtype=torch.float32) * 0))


def _groups(block):
    """The matrices of a decoder block and the Linears that become one."""
    attention = block.attn
    return dict(qkv=(attention.to_q, attention.to_k, attention.to_v), out=(attention.to_out[0],),
                wide=(block.ff.net[0].proj,), back=(block.ff.net[2],))


class Int8Block(torch.nn.Module):
    """What a decoder block keeps: four INT8 matrices, and in FP32 its two normalization weights and two residual scales."""

    def __init__(self, block, matrices):
        super().__init__()
        self.heads = block.attn.heads
        for name in _groups(block):
            setattr(self, name, matrices[name])
        for name, value in (('norm1', block.norm1.weight), ('norm2', block.norm2.weight), ('scale1', block.scale1), ('scale2', block.scale2)):
            self.register_buffer(name, value.detach())


class Conversion:
    """vae_weights.load_state's `placed`: every group of matrices is converted once its Linears are read, and their FP16 values
    are let go. finish() puts the INT8 blocks in place of the decoder's own."""

    def __init__(self):
        self.done = {}
        self.seconds = 0.

    @torch.no_grad()
    def __call__(self, model):
        started = time.perf_counter()
        for index, block in enumerate(model.decoder.transformer_blocks):
            for name, linears in _groups(block).items():
                if (index, name) in self.done or any(value.is_meta for linear in linears for value in (linear.weight, linear.bias)):
                    continue
                self.done[index, name] = Int8Matrix(linears)
                for linear in linears:
                    linear.weight = linear.bias = None
        self.seconds += time.perf_counter() - started

    def finish(self, model):
        blocks = model.decoder.transformer_blocks
        for block in blocks:
            norms = (block.norm1, block.norm2, block.attn.norm_q, block.attn.norm_k)
            if any(norm.eps != EPS for norm in norms) or any(norm.weight is not None for norm in norms[2:]):
                raise ValueError('The video decoder normalizes in another way than its INT8 form')
        model.decoder.transformer_blocks = torch.nn.ModuleList(
            Int8Block(block, {name: self.done.pop((index, name)) for name in _groups(block)}) for index, block in enumerate(blocks))
        model.eval().requires_grad_(False)


def weight_bytes(decoder):
    """Bytes of the INT8 blocks on the card, scales, biases and normalizations included."""
    return sum(value.numel() * value.element_size() for value in decoder.transformer_blocks.buffers())


def expected_weight_bytes(config):
    """The INT8 rows of a decoder by its configuration: 3 x C x C for q, k and v, C x C, 8 x C x C and 4 x C x C."""
    channels = config['decoder_num_attention_heads'] * config['decoder_attention_head_dim']
    return config['decoder_num_layers'] * (4 + 3 * config['decoder_ffn_mult']) * channels ** 2


def bytes_wanted(options, canvas, *, ten_bit=False):
    """Card memory a decode with these planned options takes at most when it uses INT8: the weights, and what reading them or the
    tiles computed together need beside them. None: it stays with FP16."""
    if (not asked() or unusable(linear_compute_cache=bool(options.get('linear_compute_cache')), wide_numbers=False, ten_bit=ten_bit,
                                compile_decoder=True) is not None or any(type(canvas.get(side)) is not int for side in ('width', 'height'))):
        return None
    tiles = tiles_of(canvas)
    return WEIGHT_BYTES + max(LOAD_BYTES, workspace_bytes(min(TOGETHER[0], tiles), tiles, 1797, 2048, 3 * 28 * 256 * 256, Fused.network_bytes))


def tiles_of(canvas):
    """The decoder's tiles of a clip: 256 pixels, 64 of them over the next one."""
    return math.prod(max(1, math.ceil((canvas[side] - 64) / 192)) for side in ('width', 'height'))


def card_room(kept=None):
    """Bytes this process can still take on the card: what is free there and within the allocator's limit, and with `kept` (the
    resident models) within the budget of the request."""
    from . import room
    free, total = room.says(torch=torch)
    allocated = torch.cuda.memory_allocated()
    limit = total * torch.cuda.get_per_process_memory_fraction()
    room = min(free + torch.cuda.memory_reserved() - allocated, limit - allocated)
    if kept is not None:
        room = min(room, kept.available())
    return max(0, int(room))


def load(base, *, device='cuda', kept=None):
    """The decoder with INT8 blocks, whole on the card. Neither the card nor the host holds all of its FP16 values at any time."""
    from diffusers import AutoencoderKLMiniMaxH3
    from pathlib import Path
    from . import vae_weights
    with guarded():
        config = AutoencoderKLMiniMaxH3.load_config(str(Path(base) / 'vae'), local_files_only=True)
        if torch.device(device).type == 'cuda' and card_room(kept) < expected_weight_bytes(config) + LOAD_BYTES:
            raise Failed('gpu_memory')
        conversion = Conversion()
        vae, metrics = vae_weights.load_video_decoder(base, resident_blocks=config['decoder_num_layers'], linear_fp16=True, device=device,
                                                      placed=conversion)
        conversion.finish(vae)
    return vae, dict(metrics, int8_seconds=conversion.seconds,
                     compute_policy='ConvRot INT8 decoder matrices, FP16 outputs; FP32 normalization, residual and residual scales')


def convert(vae):
    """A decoder read whole in FP16 (vae_weights.load_video_decoder), given its INT8 blocks: what load() makes, with the reading
    done elsewhere. Call it where nothing else computes: PyTorch's TF32 switch, off in here, belongs to the whole process."""
    with guarded():
        conversion = Conversion()
        conversion(vae)
        conversion.finish(vae)


def converted(vae):
    """Whether a decoder has the INT8 blocks."""
    return isinstance(vae.decoder.transformer_blocks[0], Int8Block)


def workspace_bytes(together, tiles, tokens, channels, pixels, network_bytes):
    """Card memory beside the weights while `together` of a clip's `tiles` are computed at once.

    `network_bytes` are Fused's or Operations', `pixels` the values of one decoded tile (FP16). The clip's finished tiles, the
    clip before and its 8-bit frames, while they are copied (frames_beside), lie beside the network; no clip is larger than its
    tiles. A tenth is added for what the allocator cannot use. Putting the clip together comes after the network's memory is
    free again and takes the same for any number of tiles, so it is left out here.
    """
    return int(1.1 * (together * tokens * channels * network_bytes + (2 * 2 + 1) * tiles * pixels))


def tiles_together(room, tiles, tokens, channels, pixels, network_bytes):
    """The most tiles of TOGETHER that fit in `room`; one when none do (its failure is what says that the card is too small)."""
    for count in TOGETHER:
        if workspace_bytes(min(count, tiles), tiles, tokens, channels, pixels, network_bytes) <= room:
            return min(count, tiles)
    return 1


def shares(tiles, most):
    """`tiles` in groups of at most `most`, as equal as can be: at most two sizes, each compiled once."""
    count = math.ceil(tiles / most)
    return [tiles // count + (index < tiles % count) for index in range(count)]


class Int8Tiles(TileDecoder):
    """TileDecoder for the INT8 blocks: the same tiles and seams, no weights to move, `together` tiles in one pass."""

    def __init__(self, decoder, *, form='fused', kept=None):
        self.decoder = decoder
        self.fused_not_used = _broken.get('fused') if form == 'fused' else None
        self.work = self._separate() if form == 'separate' or self.fused_not_used else operations('fused')
        self.kept = kept
        self.together = None

    @staticmethod
    def _separate():
        return operations('separate', os.environ.get('FREEVIDEO_VAE_COMPILE', '1').lower() not in ('0', 'off', 'false'))

    @torch.no_grad()
    def decode(self, tiles):
        """The pixels of every tile of a clip. A clip that fails is computed again: in smaller groups where the card runs out of
        memory, by the separate steps where the fused kernels do not work."""
        with guarded():
            if any(tile.shape != tiles[0].shape or tile.shape[0] != 1 for tile in tiles):
                raise ValueError('The tiles of a clip have one shape')
            while True:
                if self.together is None:
                    self.together = self._fitting(tiles)
                try:
                    return self._clip(tiles)
                except torch.cuda.OutOfMemoryError:
                    if min(self.together, len(tiles)) == 1:
                        raise
                    smaller = next(count for count in TOGETHER if count < min(self.together, len(tiles)))
                except Exception as error:
                    failed = failure(error, own=True)
                    if self.work.name != 'fused' or failed is None or failed.reason not in ('kernel_failed', 'error'):
                        raise
                    remember('fused', failed.reason, error)
                    print(json.dumps(dict(event='decode_int8_separate_steps', reason=failed.reason, error=str(failed)[:300])), flush=True)
                    self.work, self.fused_not_used, smaller = self._separate(), failed.reason, None
                    del failed
                # Outside the handlers: the values of the failed pass are released first.
                self.together = smaller
                torch.cuda.empty_cache()

    def fewer(self):
        """Fewer tiles at once from the next clip on: the same pixels with less beside the weights. False where it is one already."""
        if self.together is None or self.together <= 1:
            return False
        self.together = next(count for count in TOGETHER if count < self.together)
        return True

    def _fitting(self, tiles):
        model = self.decoder
        if not tiles[0].is_cuda:
            return min(TOGETHER[0], len(tiles))
        frames, height, width = tiles[0].shape[2:]
        return tiles_together(card_room(self.kept), len(tiles), frames * height * width + model.num_register_tokens + 1,
                              model.register_tokens.shape[-1],
                              model.out_channels * frames * model.patch_size_t * height * width * model.patch_size ** 2, self.work.network_bytes)

    def _clip(self, tiles):
        done = []
        for count in shares(len(tiles), self.together):
            done += self._group(tiles[len(done):len(done) + count])
        return done

    def _group(self, tiles):
        """MiniMaxH3VideoViTDecoder3d.forward for tiles of one shape; its first and last projection run tile by tile."""
        model, count = self.decoder, len(tiles)
        channels, frames, height, width = tiles[0].shape[1:]
        patches, registers, device = frames * height * width, model.num_register_tokens, tiles[0].device
        tokens = patches + registers + 1
        # Zeros: the last token of a tile is the decoder's zero token.
        hidden = torch.zeros((count, tokens, model.register_tokens.shape[-1]), device=device, dtype=torch.float32)
        for state, tile in zip(hidden, tiles):
            state[:patches] = model.proj_in(tile.permute(0, 2, 3, 4, 1).reshape(1, patches, channels))[0]
            state[patches:patches + registers] = model.register_tokens[0]
        del state
        grids = [2.0 * (torch.arange(0.5, size, dtype=torch.float32, device=device) / size) - 1.0 for size in (frames, height, width)]
        position = torch.stack(torch.meshgrid(*grids, indexing='ij'), dim=-1).flatten(0, 2)
        position = torch.cat([position, position.new_zeros((registers + 1, 3))])[None]
        rope = [value.half() for value in model.rope(position)]
        hidden = self.work.run(model.transformer_blocks, hidden.view(count * tokens, -1), rope, count)
        outputs = []
        for state in hidden.view(count, tokens, -1).split(1):
            value = model.proj_out(model.norm_out(state))[:, :patches]
            value = value.view(1, frames, height, width, model.out_channels, model.patch_size_t, model.patch_size, model.patch_size)
            outputs.append(value.permute(0, 4, 1, 5, 2, 6, 3, 7).reshape(
                1, model.out_channels, frames * model.patch_size_t, height * model.patch_size, width * model.patch_size))
        return outputs

    def report(self):
        """What the run record says about it."""
        return dict(vae_int8=True, vae_int8_kernels=self.work.name, vae_int8_weight_bytes=weight_bytes(self.decoder),
                    vae_int8_tiles_together=self.together,
                    **({} if self.fused_not_used is None else dict(vae_int8_fused_not_used=self.fused_not_used)))

    def close(self):
        if hasattr(self, 'vae'):
            self.vae._decode_clip = self.original

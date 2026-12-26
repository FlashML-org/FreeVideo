# Copyright 2026 The MiniMax and HuggingFace Teams. All rights reserved.
# Copyright 2026 FreeVideo contributors.
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy at http://www.apache.org/licenses/LICENSE-2.0
"""Stream the pinned H3 VAE's original temporal chunks and overlap arithmetic.

Adapted from AutoencoderKLMiniMaxH3._decode at OpenVDN
30b6b380c2482f3519469350810c2955d8847fd9. Spatial decoding and blending still
call the original VAE. Only storage lifetime changes: completed frames leave
the GPU before the next clip, without concatenating a whole floating video.
"""
import itertools
import logging
import os
import sys

from .shared_file import patiently, replace


def pad_temporal(z, count):
    import torch
    return torch.cat([z, z[:, :, -1:].repeat(1, 1, count, 1, 1)], dim=2) if count else z


def decoded_frames(vae, count):
    tokens = vae.tokens_chunk_size
    drop = vae.config.token_drop
    ratio = vae.temporal_compression_ratio
    padding = (-(count + drop)) % tokens
    clips = (count + drop + padding) // tokens - int(drop > 0)
    tail = vae.config.clip_length % ratio
    trim = sum(tail if tail and (count + k) % tokens == 0 else ratio for k in range(padding))
    return clips * (tokens * ratio - vae.frame_pre_padding) + (vae.frame_overlap if drop > 0 else 0) - trim


def iter_decoded_chunks(vae, z):
    tokens = vae.tokens_chunk_size
    drop = vae.config.token_drop
    ratio = vae.temporal_compression_ratio
    count = z.shape[2]
    padding = (-(count + drop)) % tokens
    clips = (count + drop + padding) // tokens - int(drop > 0)
    if clips < 1:
        raise ValueError('No temporal VAE clip for the supplied latents')
    tail = vae.config.clip_length % ratio
    trim = sum(tail if tail and (count + k) % tokens == 0 else ratio for k in range(padding))
    z = pad_temporal(z, padding)
    overlap = None
    # Hold only the final candidate chunk until trailing padding is known to
    # be removed. This also handles a trim spanning more than one short chunk.
    pending = []
    pending_frames = 0
    for i in range(clips):
        start = i * tokens
        clip = vae._decode_clip(z[:, :, start:start + tokens + vae.token_overlap])
        for j in range(int(drop > 0) + 1):
            chunk = clip[:, :, j*tokens*ratio:(j+1)*tokens*ratio]
            chunk = chunk[:, :, vae.frame_pre_padding:]
            if j == 0:
                if overlap is not None:
                    chunk = vae._blend(overlap, chunk, vae.frame_overlap, dim=-3)
                pending.append(chunk)
                pending_frames += chunk.shape[2]
                while pending and pending_frames - pending[0].shape[2] >= trim:
                    item = pending.pop(0)
                    pending_frames -= item.shape[2]
                    yield item
                    del item
            else:
                overlap = chunk
        del clip, chunk
    if overlap is not None:
        pending.append(overlap)
        pending_frames += overlap.shape[2]
    keep = pending_frames - trim
    if keep < 0:
        raise ValueError('VAE temporal padding exceeds the retained output')
    for chunk in pending:
        count = min(keep, chunk.shape[2])
        if count:
            yield chunk[:, :, :count]
            keep -= count


def count_decoded_clips(vae, latent_frames, progress):
    """Report each finished temporal clip of the original whole-video decode.

    Wraps only the instance's `_decode_clip`; the arithmetic and call order are
    unchanged. `progress(done_frames, total_frames, elapsed)` gets the frames
    the finished clips cover, which is exact except for trailing padding.
    Returns a callable that removes the wrapper.
    """
    import time
    try:
        tokens = vae.tokens_chunk_size
        drop = vae.config.token_drop
        padding = (-(latent_frames + drop)) % tokens
        clips = (latent_frames + drop + padding) // tokens - int(drop > 0)
        total = decoded_frames(vae, latent_frames)
        per_clip = tokens * vae.temporal_compression_ratio - vae.frame_pre_padding
        original = vae._decode_clip
    except Exception:
        return lambda: None  # a decoder without these fields is decoded without counts, never refused
    own = vae.__dict__.get('_decode_clip')
    state = dict(done=0, started=time.perf_counter())
    def counted(*values, **kwargs):
        result = original(*values, **kwargs)
        state['done'] += 1
        done = total if state['done'] >= clips else min(total, state['done'] * per_clip)
        progress(done, total, time.perf_counter() - state['started'])
        return result
    vae._decode_clip = counted
    def restore():
        if own is not None:
            vae._decode_clip = own
        else:
            vae.__dict__.pop('_decode_clip', None)
    return restore


class ToBytes:
    """A decoded clip as uint8 frames in host memory, [frames, height, width, 3], eight frames at a time.

    On the card the same FP32 operations give the same bytes, and a quarter of the data is copied. Where the card has no
    room for them, the rest of the video is converted on the CPU.
    """

    def __init__(self, pixel_mean, pixel_std):
        self.mean, self.std = pixel_mean, pixel_std
        self.on_card, self.invalid = True, 0

    def __call__(self, chunk, first_frame):
        import torch
        begin = 0
        if self.on_card:
            try:
                for rgb in self._parts(chunk, first_frame, 0):
                    yield rgb
                    begin += len(rgb)
                return
            except torch.cuda.OutOfMemoryError:
                self.on_card = False
            torch.cuda.empty_cache()
        yield from self._parts(chunk.cpu(), first_frame, begin)

    def _parts(self, chunk, first_frame, begin):
        import torch
        from .decoded_pixels import count_invalid
        mean, std = (torch.tensor(value, device=chunk.device).view(1, -1, 1, 1, 1) for value in (self.mean, self.std))
        for start in range(begin, chunk.shape[2], 8):
            part = chunk[:, :, start:start + 8].float() * std + mean
            invalid = count_invalid(part, 2, first_frame + start)
            part.nan_to_num_(nan=0., posinf=1., neginf=0.).clamp_(0, 1)
            rgb = (part[0].permute(1, 2, 3, 0) * 255).round().to(torch.uint8).cpu()
            self.invalid += invalid
            yield rgb


def save_mapped(mapping, path):
    """mapping.flush() that lets the other threads go on: mmap.flush keeps the interpreter for as long as the disk takes, and the
    encoder beside it would stand still. Windows refuses it while the system writes the same part itself; that is over in a moment."""
    if sys.platform == 'win32':
        import ctypes
        flush = ctypes.WinDLL('kernel32', use_last_error=True).FlushViewOfFile
        flush.argtypes = ctypes.c_void_p, ctypes.c_size_t

        def write():
            if not flush(mapping.ctypes.data, 0):       # 0: to the end of the file
                raise ctypes.WinError(ctypes.get_last_error())
        patiently(write)
    elif sys.platform.startswith('linux'):
        with open(path, 'rb+') as file:                 # writes what is changed through the mapping too
            os.fsync(file.fileno())
    else:
        mapping.flush()


def save_on_the_way(mapping, path):
    """save_mapped between two clips. One the system refuses is left out: the save after the last clip takes every frame."""
    try:
        save_mapped(mapping, path)
    except PermissionError:
        logging.getLogger(__name__).warning('Decoded frames could not be saved on the way', exc_info=True)


def clip_frames(vae):
    """The most frames iter_decoded_chunks gives at once."""
    return vae.tokens_chunk_size * vae.temporal_compression_ratio - vae.frame_pre_padding


def next_clip(iterator, beside, timings):
    """The next decoded clip, finished on the card, or None. A decoder that fails first lets the frames before it arrive: what
    is wrong with those came first and is raised instead."""
    import time
    import torch
    tick = time.perf_counter()
    try:
        clip = next(iterator, None)
        if getattr(clip, 'is_cuda', False):
            torch.cuda.synchronize()
    except Exception:
        if beside is not None:
            beside.finish()
        raise
    timings['video_decode_seconds'] += time.perf_counter() - tick
    return clip


def render_frames(vae, latents, pixel_mean, pixel_std, finished, progress=None):
    """The decoded video as uint8 frames in host memory; finished(frames) gets every few as they are ready, in order, and
    progress(done, total, seconds) follows every clip. Returns the frames and what the run record says of them."""
    import time
    import torch
    count, scale = decoded_frames(vae, latents.shape[2]), vae.spatial_compression_ratio
    if count <= 0 or latents.shape[0] != 1:
        raise ValueError('Video export requires one nonempty video')
    frames = torch.empty((count, latents.shape[-2] * scale, latents.shape[-1] * scale, vae.config.out_channels), dtype=torch.uint8)
    timings = dict(video_decode_seconds=0., video_postprocess_seconds=0., encoder_wait_seconds=0., decoded_nonfinite_values=0)

    def store(rgb, at):
        frames[at:at + len(rgb)] = rgb
        finished(frames[at:at + len(rgb)])          # never waits: the frames stay in memory
    from . import frames_beside
    convert, offset, started = ToBytes(pixel_mean, pixel_std), 0, time.perf_counter()
    beside = frames_beside.begin(latents, pixel_mean, pixel_std, lambda: (clip_frames(vae), *frames.shape[1:]), store)
    timings['frames_moved_beside'] = beside is not None
    timings['video_postprocess_seconds'] += time.perf_counter() - started
    moving, iterator = beside, iter_decoded_chunks(vae, latents)
    try:
        while (chunk := next_clip(iterator, moving, timings)) is not None:
            if moving is not None and not moving.put(chunk, offset):
                moving, convert.on_card = None, False
            if moving is not None:
                offset += chunk.shape[2]
            else:
                tick = time.perf_counter()
                for rgb in convert(chunk, offset):          # `offset` as the clip begins
                    store(rgb, offset)
                    offset += len(rgb)
                del rgb
                timings['video_postprocess_seconds'] += time.perf_counter() - tick
            del chunk
            if progress is not None:
                progress(offset, count, time.perf_counter() - started)
        if offset != count:
            raise ValueError('Decoded video length differs from its original temporal plan')
        if moving is not None:
            moving.finish()
    finally:
        iterator.close()
        if beside is not None:
            beside.stop()
    add_beside(timings, beside)
    timings['decoded_nonfinite_values'] += convert.invalid
    return frames, timings


def add_beside(timings, beside):
    if beside is not None:
        timings['video_postprocess_seconds'] += beside.seconds
        timings['encoder_wait_seconds'] += beside.encoder_seconds
        timings['decoded_nonfinite_values'] += beside.invalid


def render_rgb(vae, latents, pixel_mean, pixel_std, path, progress=None, wide_path=None, finished=None):
    """Write exact uint8 output a temporal clip at a time; retain partial data, except invalid frames.

    With wide_path, the same frames are also written there as 16-bit RGB, from the
    float values and not from the uint8 ones (the optional 10-bit file).
    finished(frames) gets every few frames as they are ready, in order; never with wide_path.
    The frames are converted on the card, but on the CPU with wide_path (it takes the float values) and on a Mac.
    On the card the next clip begins at once, and a thread writes and hands over the frames (frames_beside).
    """
    import time
    from pathlib import Path
    import numpy as np
    import torch
    from . import frames_beside
    from .decode_write import Later, switched_off
    from .decoded_pixels import InvalidPixels, count_invalid
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.stem + '.partial.npy')
    count = decoded_frames(vae, latents.shape[2])
    if count <= 0 or latents.shape[0] != 1:
        raise ValueError('Streamed video export requires one nonempty video')
    shape = (count, latents.shape[-2] * vae.spatial_compression_ratio,
             latents.shape[-1] * vae.spatial_compression_ratio, vae.config.out_channels)
    mapping = np.lib.format.open_memmap(temporary, mode='w+', dtype=np.uint8, shape=shape)
    wide = None
    if wide_path is not None:
        from .video_10bit import open_store, to_rgb16
        wide = open_store(wide_path, *shape[:3])
    mean = torch.tensor(pixel_mean).view(1, -1, 1, 1, 1)
    std = torch.tensor(pixel_std).view(1, -1, 1, 1, 1)
    timings = dict(video_decode_seconds=0., video_postprocess_seconds=0., decoded_artifact_save_seconds=0.,
                   decoded_nonfinite_values=0, encoder_wait_seconds=0., frames_saved_beside_seconds=0.)
    offset = 0
    convert, saving = ToBytes(pixel_mean, pixel_std), None
    by_convert = wide is None and not switched_off()

    def save():
        """The disk works beside the next clip; where it is slower than the card, the next save takes both clips."""
        nonlocal saving
        if saving is None or saving.over():
            if saving is not None:
                saving.result()
                timings['frames_saved_beside_seconds'] += saving.seconds
            saving = Later(lambda: save_on_the_way(mapping, temporary))

    def store(rgb, at):         # on the thread of frames_beside
        mapping[at:at + len(rgb)] = rgb.numpy()
        if finished is not None:
            # A copy: the buffer is used again, and the encoder may not look into a file that is closed before it ends.
            beside.handing_over(finished, rgb.clone())
    source = iterator = iter_decoded_chunks(vae, latents)
    started = time.perf_counter()
    beside = moving = None
    complete = invalid = False
    try:
        if by_convert:
            tick = time.perf_counter()
            beside = moving = frames_beside.begin(latents, pixel_mean, pixel_std, lambda: (clip_frames(vae), *shape[1:]), store, save)
            timings['video_postprocess_seconds'] += time.perf_counter() - tick
        timings['frames_moved_beside'] = beside is not None
        while True:
            if moving is not None:
                chunk = next_clip(iterator, moving, timings)
                if chunk is None:
                    break
                if moving.put(chunk, offset):
                    offset += chunk.shape[2]
                    del chunk
                    if progress is not None:
                        progress(offset, count, time.perf_counter() - started)
                    continue
                # The card has no room for the 8-bit frames: from this clip on they are converted here, on the CPU.
                moving, convert.on_card = None, False
                source = itertools.chain([chunk], iterator)
                del chunk
            tick = time.perf_counter()
            try:
                chunk = next(source)
            except StopIteration:
                break
            if finished is not None:
                torch.cuda.synchronize()
                timings['video_decode_seconds'] += time.perf_counter() - tick
                tick = time.perf_counter()
                for rgb in convert(chunk, offset):
                    mapping[offset:offset + len(rgb)] = rgb.numpy()
                    offset += len(rgb)
                    given = time.perf_counter()
                    finished(rgb)
                    given = time.perf_counter() - given
                    timings['encoder_wait_seconds'] += given
                    tick += given
                del chunk, rgb
                timings['decoded_nonfinite_values'] = convert.invalid
                timings['video_postprocess_seconds'] += time.perf_counter() - tick
                save()
                if progress is not None:
                    progress(offset, count, time.perf_counter() - started)
                continue
            if by_convert and chunk.device.type != 'mps':
                if chunk.is_cuda:
                    torch.cuda.synchronize()
                timings['video_decode_seconds'] += time.perf_counter() - tick
                tick = time.perf_counter()
                for rgb in convert(chunk, offset):
                    mapping[offset:offset + len(rgb)] = rgb.numpy()
                    offset += len(rgb)
                del rgb
                timings['decoded_nonfinite_values'] = convert.invalid
                del chunk
            else:
                video = chunk.cpu()
                del chunk
                timings['video_decode_seconds'] += time.perf_counter() - tick
                tick = time.perf_counter()
                for start in range(0, video.shape[2], 8):
                    part = video[:, :, start:start + 8].float() * std + mean
                    timings['decoded_nonfinite_values'] += count_invalid(part, 2, offset)
                    part.nan_to_num_(nan=0., posinf=1., neginf=0.).clamp_(0, 1)
                    rgb = (part[0].permute(1, 2, 3, 0) * 255).round().to(torch.uint8)
                    mapping[offset:offset + len(rgb)] = rgb.numpy()
                    if wide is not None:
                        wide[offset:offset + len(rgb)] = to_rgb16(part[0].permute(1, 2, 3, 0))
                    offset += len(rgb)
                    del part, rgb
                del video
            timings['video_postprocess_seconds'] += time.perf_counter() - tick
            tick = time.perf_counter()
            mapping.flush()
            timings['decoded_artifact_save_seconds'] += time.perf_counter() - tick
            if progress is not None:
                # These frames are in host memory by now. Reporting adds no CUDA fence or extra tensor allocation.
                progress(offset, count, time.perf_counter() - started)
        if offset != count:
            raise ValueError('Streamed VAE output length differs from its original temporal plan')
        if moving is not None:
            moving.finish()
        add_beside(timings, beside)
        if saving is not None:
            tick = time.perf_counter()
            saving.result()
            timings['frames_saved_beside_seconds'] += saving.seconds
            save_mapped(mapping, temporary)
            timings['decoded_artifact_save_seconds'] += time.perf_counter() - tick
        complete = True
    except InvalidPixels:
        invalid = True
        raise
    finally:
        if beside is not None:
            beside.stop()               # it writes to the mapping and starts the saves
        iterator.close()
        if saving is not None:
            saving.wait()               # it reads the mapping that is closed here
        try:
            if complete and saving is None:
                mapping.flush()
        finally:
            mapping._mmap.close()       # what a failed or cancelled decode wrote is still kept: the system writes it
        if wide is not None:
            wide.flush()
            wide._mmap.close()
            if not complete:
                # A failed or cancelled decode leaves no multi-gigabyte 16-bit store behind.
                from .video_10bit import discard_store
                discard_store(None, wide_path)
        if invalid:
            # Frames that are not numbers are of no use to keep.
            temporary.unlink(missing_ok=True)
    replace(temporary, path)
    # Keep one mapped uint8 plane for the original encoder; no full float video
    # or second RGB copy is materialized. The caller owns this mapping's life.
    mapping = np.load(path, mmap_mode='r+', allow_pickle=False)
    return torch.from_numpy(mapping), mapping, timings

"""Make new sound for a clip and leave its picture as it is.

The clip is read at the model's canvas and encoded with the video encoder. Every picture token is kept
(the video mask selects nothing) and the sampler draws only the sound, listening to the held picture.
A video longer than one pass is covered by overlapping passes: each one holds the sound already drawn
for the pictures it shares with the pass before, except the last second, which it draws again and fades into.
The joined sound is decoded as one track. The saved
clip is the original's own video packets, all of them, with the new track beside them; the picture is
never decoded or encoded again.
"""
import math
from pathlib import Path

import numpy as np

from .continuation import validate_path
from .continuation_tail import AUDIO_RATE, FPS, UNREADABLE, _fit, _picture, _rate
from .editor_frames import shown_size
from .geometry import aligned_frames
from .video_colour import frames as frames_of

MIN_FRAMES = 39          # the shortest video the model draws
FRAME_STEP = 17          # the model draws 5 + 17k frames
PASS_FRAMES = 243        # frames drawn in one pass; a longer video takes several
RETAKE = 24              # frames at the end of the sound so far that the next pass draws again: a pass ends by fading out
OVERLAP = 39 + RETAKE    # frames a pass shares with the one before, at least: 39 held as they are, then the retake
FADE_TICKS = 20          # sound frames over which the old sound gives way to the retake
DECODE_TICKS = 600       # sound frames (40 per second) decoded at a time
DECODE_MARGIN = 40       # and the neighbours each window also hears
TOO_SHORT = 'The video is too short to make new sound for; it needs to be at least 1.7 s long.'
SIZE_MISMATCH = 'The video has a different shape than this canvas.'


def pass_frames(total):
    """The length of each pass over a video of `total` frames at 24 fps: the first the model draws that holds it."""
    if total < MIN_FRAMES:
        raise ValueError(TOO_SHORT)
    return min(PASS_FRAMES, aligned_frames(total))


def pass_starts(total):
    """The first frame of every pass. All are multiples of 3, where a picture frame and a sound frame begin together."""
    frames = pass_frames(total)
    if total <= frames:
        return [0]
    last = (total - frames + 2) // 3 * 3
    return [*range(0, last, frames - OVERLAP), last]


def sound_ticks(frames):
    return round(frames * 40 / 24)


def length(video_path):
    """The video's length in 24 fps frames; reads the file's packets and decodes nothing."""
    import av
    try:
        with av.open(str(validate_path(video_path))) as container:
            if not container.streams.video:
                raise ValueError(UNREADABLE)
            stream = container.streams.video[0]
            count = sum(1 for packet in container.demux(stream) if packet.size)
            rate = _rate(stream)
    except (av.FFmpegError, OSError) as error:
        raise ValueError(UNREADABLE) from error
    return count if abs(rate - FPS) <= .01 else round(count * FPS / rate)


def probe(video_path):
    """The video's length as `length` says it; refuses a video that is too short before anything is loaded."""
    total = length(video_path)
    pass_frames(total)
    return total


def passes(video_path, canvas, rate, frames, starts):
    """One array of `frames` pictures per pass, read in one go through the file; only the pictures of the current pass are held.

    A video at another frame rate gives the pictures a 24 fps copy of it; past the end the last picture is held.
    """
    import av
    held = {}                # 24 fps frame index -> picture at the canvas size
    try:
        with av.open(str(validate_path(video_path))) as container:
            decoded, pixel = frames_of(container), container.streams.video[0].sample_aspect_ratio
            number, picture, fitted = -1, None, None
            for start in starts:
                held = {index: value for index, value in held.items() if index >= start}
                for index in range(start, start + frames):
                    if index in held:
                        continue
                    wanted = index if abs(rate - FPS) <= .01 else round(index * rate / FPS)
                    while number < wanted:
                        following = next(decoded, None)
                        if following is None:
                            break
                        number, picture, fitted = number + 1, following, None
                    if picture is None:
                        raise ValueError(UNREADABLE)
                    if fitted is None:
                        fitted = np.asarray(_fit(_picture(picture, pixel), canvas['width'], canvas['height']))
                    held[index] = fitted
                yield np.stack([held[index] for index in range(start, start + frames)])
    except (av.FFmpegError, OSError) as error:
        raise ValueError(UNREADABLE) from error


def opened(video_path, canvas):
    """The video's length, frame rate and shape, which has to be the canvas's."""
    import av
    total = length(video_path)
    try:
        with av.open(str(validate_path(video_path))) as container:
            rate, pixel = _rate(container.streams.video[0]), container.streams.video[0].sample_aspect_ratio
            first = next(container.decode(video=0), None)
    except (av.FFmpegError, OSError) as error:
        raise ValueError(UNREADABLE) from error
    if first is None:
        raise ValueError(UNREADABLE)
    width, height = shown_size(first, pixel)
    if abs(width * canvas['height'] - height * canvas['width']) > 32 * max(width, height):
        raise ValueError(SIZE_MISMATCH)
    return {'frames': total, 'rate': rate, 'source': {'width': width, 'height': height, 'fps': rate}}


def read(video_path, canvas):
    """The video's length and shape, and its pictures pass by pass (`clips`). Runs without a GPU."""
    total = probe(video_path)
    found = opened(video_path, canvas)
    return {'frames': total, 'source': found['source'],
            'clips': passes(video_path, canvas, found['rate'], pass_frames(total), pass_starts(total))}


def encode(clips, base, *, device='cuda', before_upload=None):
    """Each pass's video latent (1, C, F, H/16, W/16) as a float tensor on the CPU."""
    import gc
    import torch
    from .media_encoding import encode_visual_in_room
    from .vae_weights import load_video_encoder
    vae, _ = load_video_encoder(base, before_upload=None if before_upload is None else
                                lambda model: before_upload(model, False), device=device)
    latents = [encode_visual_in_room(vae, pixels, device=device, posterior='mode') for pixels in clips]
    del vae
    gc.collect()
    if torch.device(device).type == 'cuda':
        torch.cuda.empty_cache()
    return latents


def mask_data(latent, held=None, ticks=None):
    """The sampler's input for sound only: no picture token is redrawn.

    `held`: sound latents (2, 32, k) already drawn for the first k of this pass's `ticks` sound frames, which stay.
    """
    rows, cols = latent.shape[3] // 2, latent.shape[4] // 2
    data = dict(video=latent, video_mask=np.zeros((latent.shape[2], rows, cols), dtype=bool),
                audio=None, audio_mask='redo')
    if held is not None:
        audio = held.new_zeros((2, 32, ticks))
        audio[:, :, :held.shape[2]] = held
        data.update(audio=audio, audio_mask=np.arange(audio.shape[2]) >= held.shape[2])
    return data


def draw(sample, latents, total, seed):
    """Draw the sound of every pass and join it.

    `sample(index, mask_data, seed, join)` runs one pass and returns (video, audio, sampled); `join(audio)`
    is the whole sound up to the end of that pass, and `join.checkpoint(save)` is `save` for the checkpoint made
    inside the last pass: it is given the whole sound and the record of every pass. Returns the last video, the whole sound and the receipts
    of all passes as one.
    """
    import torch
    starts = pass_starts(total)
    ticks = sound_ticks(pass_frames(total))
    sound = video = None
    receipts = []
    for index, (start, latent) in enumerate(zip(starts, latents)):
        # A short video's one pass is the request as it is; later passes take over the sound drawn so far.
        held = None if sound is None else sound[:, :, sound_ticks(start):-sound_ticks(RETAKE)]

        def join(audio, before=sound, held=held):
            if before is None:
                return audio
            before, fresh = before.to(audio.device, audio.dtype), audio[:, :, held.shape[2]:]
            cut = before.shape[2] - sound_ticks(RETAKE)
            weight = torch.arange(1, FADE_TICKS + 1, device=audio.device, dtype=audio.dtype) / (FADE_TICKS + 1)
            faded = torch.lerp(before[:, :, cut:cut + FADE_TICKS], fresh[:, :, :FADE_TICKS], weight)
            return torch.cat([before[:, :, :cut], faded, fresh[:, :, FADE_TICKS:]], dim=2)

        join.checkpoint = lambda save, join=join: lambda video, audio, sampled: save(
            video, join(audio), _together([*receipts, sampled]))

        video, audio, sampled = sample(index, mask_data(latent, held, ticks), (seed + index) % 2**63, join)
        sound = join(audio).cpu()
        receipts.append(sampled)
    return video, sound, _together(receipts)


def _together(receipts):
    result = dict(receipts[-1])
    if len(receipts) > 1:
        result['sample_seconds'] = sum(item['sample_seconds'] for item in receipts)
        result['step_seconds'] = [value for item in receipts for value in item['step_seconds']]
        for key in ('torch_peak_allocated_bytes', 'torch_peak_reserved_bytes'):
            if key in result:
                result[key] = max(item[key] for item in receipts)
    return result


def decode_windows(decode, latents):
    """`decode` over windows of sound latents (2, 32, n) with their neighbours, cut back and joined."""
    import torch
    total = latents.shape[2]
    parts = []
    for start in range(0, total, DECODE_TICKS):
        end = min(total, start + DECODE_TICKS)
        low, high = max(0, start - DECODE_MARGIN), min(total, end + DECODE_MARGIN)
        sound = decode(latents[:, :, low:high])
        per = sound.shape[-1] // (high - low)
        parts.append(sound[..., (start - low) * per:(end - low) * per].cpu())
    return torch.cat(parts, dim=-1)


def decode_sound(audio_latents, base, frames, *, device='cuda'):
    """Float samples (2, n) at 32 kHz for `frames` picture frames, from the sampler's sound latents."""
    import gc
    import torch
    from .vae_weights import load_audio_vae
    vae, _ = load_audio_vae(base)
    vae.eval().requires_grad_(False)
    mean = torch.tensor(vae.config.latents_mean, device=device).view(1, -1, 1)
    std = torch.tensor(vae.config.latents_std, device=device).view(1, -1, 1)

    def decode(part):
        return vae.decode(part.to(device) * std + mean, return_dict=False)[0].float()

    def whole():
        # Up to one pass's length the track is decoded in one piece.
        if audio_latents.shape[2] <= sound_ticks(PASS_FRAMES):
            sound = decode(audio_latents)
        else:
            sound = decode_windows(decode, audio_latents)
        return sound.permute(1, 0, 2)[0].cpu()

    from .decode_ahead import within_room
    sound = within_room(whole, device)
    rate = vae.config.sampling_rate
    del vae, mean, std
    gc.collect()
    if torch.device(device).type == 'cuda':
        torch.cuda.empty_cache()
    if rate != AUDIO_RATE:
        raise ValueError('New sound requires the pinned 32 kHz H3 VAE')
    return sound[:, :math.floor(frames * AUDIO_RATE / FPS)].numpy()


def mux(video_path, samples, output):
    """The original's picture packets, all of them and untouched, with `samples` (2, n) as the sound.

    The sound is cut or padded with silence to the length of the picture. Returns that length in seconds,
    whatever the original's frame rate.
    """
    import av
    from .comfy_metadata import _copy_stream
    output = Path(output)
    with av.open(str(video_path)) as reader:
        source = reader.streams.video[0]
        packets = [packet for packet in reader.demux(source)
                   if packet.dts is not None and packet.pts is not None and packet.size]
        begin = source.start_time if source.start_time is not None else min(packet.pts for packet in packets)
        rate = _rate(source)
        last = max(packets, key=lambda packet: packet.pts)
        length = (last.pts + (last.duration or round(1 / rate / source.time_base)) - begin) * source.time_base
        seconds = float(length)
        with av.open(str(output), 'w', format='mp4', options={'movflags': 'use_metadata_tags+faststart'}) as writer:
            picture = _copy_stream(writer, source)
            audio = writer.add_stream('aac', rate=AUDIO_RATE)
            audio.layout = 'stereo'
            for packet in packets:
                packet.stream = picture
                writer.mux(packet)
            wanted = math.floor(seconds * AUDIO_RATE)
            data = np.ascontiguousarray(np.asarray(samples, dtype=np.float32)[:, :wanted])
            if data.shape[1] < wanted:
                data = np.pad(data, ((0, 0), (0, wanted - data.shape[1])))
            chunk, position = 1024, 0
            while position < data.shape[1]:
                frame = av.AudioFrame.from_ndarray(data[:, position:position + chunk], format='fltp', layout='stereo')
                frame.sample_rate = AUDIO_RATE
                frame.pts = position
                for packet in audio.encode(frame):
                    writer.mux(packet)
                position += chunk
            for packet in audio.encode(None):
                writer.mux(packet)
    return seconds

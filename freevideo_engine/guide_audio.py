"""Keep the guide clip's own sound on a finished guide-based result.

The video stream is copied packet by packet; only the audio stream is replaced, with
the guide's audio trimmed or padded with silence to the video length. Requests
without "keep_source_audio" never reach this module.
"""
from fractions import Fraction
from pathlib import Path

import av
import numpy as np

from . import shared_file
from .footage import sound_late


def has_audio(path):
    try:
        with av.open(str(path)) as container:
            return bool(container.streams.audio)
    except av.error.FFmpegError as error:
        raise ValueError('Cannot read the guide clip: %s' % error) from error


def _video_seconds(container, stream):
    end = 0
    for packet in container.demux(stream):
        if packet.pts is not None and packet.duration is not None:
            end = max(end, packet.pts + packet.duration)
    if not end:
        raise ValueError('Cannot measure the video length')
    return float(end * stream.time_base)


def _guide_samples(path, rate, layout):
    """Decode the guide's first audio stream to float planar samples at the output format."""
    blocks = []
    with av.open(str(path)) as container:
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format='fltp', layout=layout, rate=rate)
        for frame in container.decode(stream):
            for out in resampler.resample(frame):
                blocks.append(out.to_ndarray())
        for out in resampler.resample(None):
            blocks.append(out.to_ndarray())
    channels = len(av.AudioLayout(layout).channels)
    return np.concatenate(blocks, axis=1) if blocks else np.zeros((channels, 0), np.float32)


def replace_audio(video, guide, output, *, rate=48000, layout='stereo', start=0., canvas=None, lead=0):
    """Write ``output``: ``video``'s picture untouched plus ``guide``'s audio fitted to its length.

    ``start`` is the second the guide's pictures were read from; the sound begins there too. A guide whose sound
    begins after its picture, or before it, keeps that distance. ``lead`` is the number of frames of ``canvas`` that a
    continued part begins with and does not show.
    """
    video, guide, output = Path(video), Path(guide), Path(output)
    if not has_audio(guide):
        raise ValueError('The guide clip has no audio stream')
    with av.open(str(video)) as source:
        picture = source.streams.video[0]
        seconds = _video_seconds(source, picture)
    wanted = round(seconds * rate)
    skip, begin = 0, 0.
    if start:
        from .media_encoding import REFERENCE_FRAMES, clip_start, reference_frames
        # The pictures' window follows the frames made; the saved video is shorter when its tail is hidden.
        window = (reference_frames(canvas) - lead) / 24. if canvas else min(seconds, REFERENCE_FRAMES / 24.)
        begin = clip_start(guide, 'video', start, window)
        skip = round(begin * rate)
    by = sound_late(guide)
    if by:
        skip = round((begin - by) * rate)
    samples = _guide_samples(guide, rate, layout)
    if skip < 0:
        samples = np.pad(samples[:, :max(0, wanted + skip)], ((0, 0), (min(-skip, wanted), 0)))
    samples = samples[:, max(0, skip):max(0, skip) + wanted]
    if samples.shape[1] < wanted:
        samples = np.pad(samples, ((0, 0), (0, wanted - samples.shape[1])))
    with av.open(str(video)) as source, av.open(str(output), 'w', format='mp4') as result:
        picture = source.streams.video[0]
        copied = result.add_stream_from_template(picture)
        sound = result.add_stream('aac', rate=rate, layout=layout)
        for packet in source.demux(picture):
            if packet.dts is None:
                continue
            packet.stream = copied
            result.mux(packet)
        position = 0
        while position < wanted:
            block = np.ascontiguousarray(samples[:, position:position + 1024])
            frame = av.AudioFrame.from_ndarray(block, format='fltp', layout=layout)
            frame.sample_rate = rate
            frame.pts = position
            frame.time_base = Fraction(1, rate)
            for packet in sound.encode(frame):
                result.mux(packet)
            position += block.shape[1]
        for packet in sound.encode(None):
            result.mux(packet)
    return seconds


def requested(media):
    """True when the request asks to keep a guide clip's own audio (a preview included)."""
    return any(row.get('guide') and row.get('keep_source_audio') for row in media.get('references', []))


def apply(video, media, canvas=None):
    """Replace ``video`` in place when the request's guide asks to keep its audio. Returns True if replaced."""
    guide = next((row for row in media.get('references', []) if row.get('guide') and row.get('keep_source_audio')), None)
    if guide is None:
        return False
    video = Path(video)
    temporary = video.with_name(video.stem + '.remux.mp4')
    try:
        replace_audio(video, guide['path'], temporary, start=guide.get('start', 0.), canvas=canvas,
                      lead=guide.get('lead', 0))
        shared_file.replace(temporary, video)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def apply_to_report(video, media, report, canvas=None):
    """Run ``apply`` after a successful generation; a failed remux leaves the finished video as it is.

    The result is recorded in ``report``: ``keep_source_audio`` is True when the audio was replaced,
    and ``keep_source_audio_failed`` holds a short reason when it could not be.
    """
    try:
        report['keep_source_audio'] = apply(video, media, canvas)
    except Exception as error:  # the video is already complete and valid; only the audio swap failed
        report['keep_source_audio'] = False
        report['keep_source_audio_failed'] = ('%s: %s' % (type(error).__name__, error))[:300]

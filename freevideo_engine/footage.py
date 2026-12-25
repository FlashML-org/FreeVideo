"""One look over a piece of footage before it is cut: where people pause, where the picture changes, what is unusable.

`look(path)` reads the file once, frame by frame, so an hour of phone video needs no more memory than a minute. All times
are seconds of that file. Nothing here decides a cut: it says what is there, and whoever cuts chooses.
"""
from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import threading

import numpy as np

SIDE = 128                  # the longer side of the frames compared
CUT_DIFF, CUT_SPIKE = 20.0, 3.0         # mean change of a hard cut, and how far it stands out of the frames around it
BLACK_LUMA, BLACK_SPREAD, BLACK_SECONDS = 14.0, 4.0, 0.2
STILL_DIFF, STILL_SECONDS = 0.15, 1.0
SHAKE = 0.012               # the frame's jumps to and fro, as a part of its longer side
SHAKE_SECONDS = 0.8
RATE, WINDOW = 16000, 0.02
CLICK = 0.07
PAUSE_SECONDS = 0.35        # shorter ones are how people speak
SILENT_DB = -58.0           # nothing that anybody hears
MOST = 200                  # rows of one kind
KEPT = 32


def runs(flags, times, minimum, step):
    """(start, end) of each stretch where `flags` holds for `minimum` seconds; a row covers `step` seconds."""
    found, start = [], None
    for index in range(len(flags) + 1):
        on = index < len(flags) and flags[index]
        if on and start is None:
            start = index
        elif not on and start is not None:
            a, b = times[start], times[index - 1] + step
            if b - a >= minimum:
                found.append((round(float(a), 2), round(float(b), 2)))
            start = None
    return found


def tiles(small):
    """The frame in 3 x 3 parts, each without its mean and fading to its edges, as spectra; and the size of a part."""
    h, w = small.shape[0] // 3, small.shape[1] // 3
    parts = small[:h * 3, :w * 3].reshape(3, h, 3, w).swapaxes(1, 2).reshape(9, h, w)
    fade = np.outer(np.hanning(h + 2)[1:-1], np.hanning(w + 2)[1:-1]).astype(np.float32)
    return np.fft.rfft2((parts - parts.mean((1, 2), keepdims=True)) * fade), (h, w)


def moved(before, after):
    """How far the picture moved between two frames' `tiles`, (x, y) as parts of its longer side: what most parts did.
    Somebody walking through a still picture moves some of them and is no movement of the camera."""
    f, (h, w) = before[0] * np.conj(after[0]), before[1]
    peak = np.fft.irfft2(f / np.maximum(np.abs(f), 1e-6), s=(h, w)).reshape(9, -1).argmax(1)
    y, x = np.divmod(peak, w)
    away = lambda row, size: np.where(row > size // 2, row - size, row)
    return float(np.median(away(x, w))) / SIDE, float(np.median(away(y, h))) / SIDE


def pictures(container, stream):
    """The times and measures of every frame: mean light, spread, change from the one before, movement of the whole."""
    times, light, spread, change, way = [], [], [], [], []
    last = parts = origin = None
    for frame in container.decode(stream):
        if frame.time is None:
            continue
        origin = frame.time if origin is None else origin
        scale = SIDE / max(frame.width, frame.height)
        small = frame.reformat(width=max(2, round(frame.width * scale)), height=max(2, round(frame.height * scale)),
                               format='gray').to_ndarray().astype(np.float32)
        if last is not None and last.shape != small.shape:
            last = None
        before, parts = parts, tiles(small)
        times.append(float(frame.time - origin))
        light.append(float(small.mean()))
        spread.append(float(small.std()))
        change.append(0.0 if last is None else float(np.abs(small - last).mean()))
        way.append((0.0, 0.0) if last is None else moved(before, parts))
        last = small
    return np.array(times), np.array(light), np.array(spread), np.array(change), np.array(way, np.float32).reshape(-1, 2)


def cuts(times, change):
    found = []
    for i in range(1, len(change)):
        around = np.r_[change[max(1, i - 3):i], change[i + 1:i + 4]]
        if change[i] >= CUT_DIFF and change[i] >= CUT_SPIKE * (float(np.median(around)) if len(around) else 0.0):
            if found and times[i] - found[-1] < .1:
                continue
            found.append(round(float(times[i]), 2))
    return found


def shaky(times, way, cut_at, step):
    """Stretches where the camera jumps to and fro. A pan moves one way and does not count, however fast."""
    if len(times) < 8:
        return []
    size = max(3, round(.5 / step))
    middle = lambda row: np.convolve(np.pad(row, size, mode='edge'), np.ones(2 * size + 1) / (2 * size + 1), 'valid')
    jump = np.hypot(way[:, 0] - middle(way[:, 0]), way[:, 1] - middle(way[:, 1]))
    for at in cut_at:
        jump[np.abs(times - at) < 2 * step] = 0.0       # the jump of a cut is no shake
    return runs(middle(jump) > SHAKE, times, SHAKE_SECONDS, step)


def levels(container, stream):
    """The loudness of each WINDOW in dB."""
    import av
    resampler, rows, rest = av.AudioResampler(format='flt', layout='mono', rate=RATE), [], np.zeros(0, np.float32)
    size = int(RATE * WINDOW)

    def take(frames):
        nonlocal rest
        for frame in frames:
            rest = np.concatenate([rest, frame.to_ndarray().reshape(-1)])
        whole = len(rest) // size * size
        if whole:
            rows.append(10 * np.log10(np.mean(rest[:whole].reshape(-1, size).astype(np.float64) ** 2, axis=1) + 1e-12))
            rest = rest[whole:]
    for frame in container.decode(stream):
        take(resampler.resample(frame))
    take(resampler.resample(None))
    return np.concatenate(rows) if rows else np.zeros(0)


def pauses(loud):
    """The quiet stretches between what is heard, measured against this recording's own room and voice."""
    if not len(loud) or float(np.percentile(loud, 95)) < SILENT_DB:
        return []
    room, voice = float(np.percentile(loud, 10)), float(np.percentile(loud, 90))
    # Speech over music or in a busy street has no quiet to find: less than 12 dB between the two.
    if voice - room < 12:
        return []
    quiet = loud < room + .3 * (voice - room)
    times = np.arange(len(loud)) * WINDOW
    edges = [0, *(np.flatnonzero(np.diff(quiet)) + 1).tolist(), len(quiet)]
    click, beside = round(CLICK / WINDOW), round(.2 / WINDOW)
    for a, b, c, d in zip(edges, edges[1:], edges[2:], edges[3:]):
        # A click or a chair in the middle of a pause does not end it.
        if quiet[a] and c - b <= click and b - a >= beside and d - c >= beside:
            quiet[b:c] = True
    return runs(quiet, times, PAUSE_SECONDS, WINDOW)


def late(container):
    """How many seconds after the picture the sound begins (before it: less than 0). A film takes the picture's start for both."""
    picture, sound = (next(iter(streams), None) for streams in (container.streams.video, container.streams.audio))
    if picture is None or sound is None:
        return 0.0
    return float((sound.start_time or 0) * sound.time_base - (picture.start_time or 0) * picture.time_base)


def sound_late(path):
    """`late` of a file whose sound is used beside its pictures: 0 for less than one frame at 24 fps, which nobody sees or
    hears (the few milliseconds an ordinary file is off by), when the file does not say, or when it cannot be read."""
    import av
    try:
        with av.open(str(path)) as container:
            if any(stream.start_time is None for stream in (*container.streams.video[:1], *container.streams.audio[:1])):
                return 0.0
            by = late(container)
    except (av.FFmpegError, OSError):
        return 0.0
    return by if abs(by) >= 1 / 24 else 0.0


def along(rows, by):
    """Stretches moved by so many seconds; what then lies before the start is no part of the film."""
    return [(round(max(0.0, a + by), 2), round(b + by, 2)) for a, b in rows if b + by > 0]


_FOUND, _LOCK = OrderedDict(), threading.Lock()


def look(path):
    """What is in the file; the same file is read once."""
    import av
    path = Path(path)
    stat = path.stat()
    key = str(path), stat.st_size, stat.st_mtime_ns
    with _LOCK:
        if key in _FOUND:
            _FOUND.move_to_end(key)
            return _FOUND[key]
    value = dict(seconds=0.0, sound=False, late=0.0, cuts=[], black=[], still=[], shaky=[], pauses=[], silent=[])
    with av.open(str(path)) as container:
        stream = next(iter(container.streams.video), None)
        if stream is not None:
            stream.thread_type = 'AUTO'
            times, light, spread, change, way = pictures(container, stream)
            if len(times):
                step = float(np.median(np.diff(times))) if len(times) > 1 else 1 / 24
                value.update(seconds=round(float(times[-1]) + step, 2), cuts=cuts(times, change)[:MOST],
                             black=runs((light < BLACK_LUMA) & (spread < BLACK_SPREAD), times, BLACK_SECONDS, step)[:MOST],
                             still=runs(np.r_[change[1:] <= STILL_DIFF, False] if len(times) > 1 else [], times, STILL_SECONDS, step)[:MOST])
                value['shaky'] = shaky(times, way, value['cuts'], step)[:MOST]
    with av.open(str(path)) as container:
        stream = next(iter(container.streams.audio), None)
        if stream is not None:
            loud = levels(container, stream)
            by = late(container)        # screen recordings and some phones begin the sound later than the picture
            value.update(sound=bool(len(loud)) and float(loud.max()) > SILENT_DB, late=by, pauses=along(pauses(loud), by)[:MOST],
                         seconds=max(value['seconds'], round(len(loud) * WINDOW + by, 2)))
            value['silent'] = along(runs(loud < SILENT_DB, np.arange(len(loud)) * WINDOW, 1.0, WINDOW), by)[:MOST]
    with _LOCK:
        _FOUND[key] = value
        while len(_FOUND) > KEPT:
            _FOUND.popitem(last=False)
    return value

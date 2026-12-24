"""Music left in the pauses of a voice sample is taken out before the sample is kept.

A generated voice sample sometimes carries a quiet chord under its pauses even when the prompt asks for none. The
sound is separated; the pauses are found on the dialogue track (the mix has music under the speech too, so its own
loudness does not tell speech from pause), and the music track is measured there. Where music is heard the clip becomes the
dialogue track, but only when the pauses of that track are clean and the track still carries the speech (a sung or heavily
processed voice can land on the music track, and the clip must never become silence); otherwise the clip stays as it was.
"""
import logging
import os
from pathlib import Path
import tempfile
import time
import wave

import numpy as np

LOGGER = logging.getLogger(__name__)
FRAME = .02              # seconds per envelope frame
SPEECH_FROM = .05        # a frame is speech above this share of the track's 95th percentile envelope ...
SPEECH_GROW = .15        # ... and so is everything within this many seconds of one
MIN_PAUSE = .4           # seconds a pause must last to be measured
LIMIT = 90.              # seconds the separation of one sample may take before the sample is kept as it was
MUSIC_LEVEL = -50.       # dBFS of the music track in the pauses at or above which music plays under them
CLEAN_LEVEL = -60.       # dBFS of the dialogue track in the pauses (and of the narrow chord band) at or below which it is clean
CLEAN_CHORD = -80.
SPEECH_LEVEL = -40.      # dBFS the dialogue track must reach where it speaks, and ...
SPEECH_LOSS = 6.         # ... dB below the mix there at most, or the separation lost the speech and the clip is kept
CHORD = (392., 523., 784.)
CHORD_WIDTH = 8.


def _db(x):
    return float(20 * np.log10(np.sqrt(np.mean(x.astype(np.float64) ** 2)) + 1e-9)) if len(x) else -99.


def _chord_db(x, rate):
    """Power of the chord bands in x (windows of up to 1 s, half overlapping), dBFS."""
    n = min(rate, len(x))
    if n < rate // 4:
        return -99.
    windows = [np.abs(np.fft.rfft(x[i:i + n] * np.hanning(n))) ** 2 for i in range(0, len(x) - n + 1, max(1, n // 2))]
    power = np.mean(windows, 0) / (n * .375) / n * 2
    bins = np.fft.rfftfreq(n, 1 / rate)
    return float(10 * np.log10(sum(power[abs(bins - c) < CHORD_WIDTH].sum() for c in CHORD) + 1e-18))


def pauses(voice, rate):
    """Sample ranges [(a, b)] where the voice track is silent for at least MIN_PAUSE seconds, 0.15 s off the speech."""
    frame = int(rate * FRAME)
    count = len(voice) // frame
    if count == 0:
        return []
    envelope = np.sqrt((voice[:count * frame].astype(np.float64).reshape(count, frame) ** 2).mean(1))
    grow = int(round(SPEECH_GROW / FRAME))
    speech = np.convolve(envelope > np.percentile(envelope, 95) * SPEECH_FROM, np.ones(2 * grow + 1), 'same') > 0
    found, index = [], 0
    while index < count:
        if speech[index]:
            index += 1
            continue
        end = index
        while end < count and not speech[end]:
            end += 1
        if (end - index) * FRAME >= MIN_PAUSE:
            found.append((index * frame, end * frame))
        index = end
    return found


def _joined(x, spans):
    return np.concatenate([x[a:b] for a, b in spans]) if spans else np.zeros(0, np.float32)


def judge(music, dialogue, rate):
    """(the music track is audible in the pauses, the dialogue track is clean there). Both are False when there is no
    pause to measure."""
    spans = pauses(dialogue, rate)
    if not spans:
        return False, False
    chord = lambda x: max(_chord_db(x[a:b], rate) for a, b in spans)
    heard = _db(_joined(music, spans)) >= MUSIC_LEVEL
    left = _joined(dialogue, spans)
    return heard, _db(left) <= CLEAN_LEVEL and chord(dialogue) <= CLEAN_CHORD


def speech_kept(mix, dialogue, rate):
    """The dialogue track still carries the speech of the mix: outside its pauses it reaches SPEECH_LEVEL and stays within
    SPEECH_LOSS dB of the mix. A track that is empty or only holds leakage, the voice having gone to the music track, fails."""
    edges = [0] + [i for a, b in pauses(dialogue, rate) for i in (a, b)] + [len(dialogue)]
    speech = [(edges[i], edges[i + 1]) for i in range(0, len(edges), 2) if edges[i + 1] > edges[i]]
    level = _db(_joined(dialogue, speech))
    return level >= SPEECH_LEVEL and level >= _db(_joined(mix, speech)) - SPEECH_LOSS


def _read(path, rate):
    """Mono float32 samples of an audio file at `rate`."""
    import av
    chunks = []
    with av.open(str(path)) as container:
        stream = next(iter(container.streams.audio))
        resampler = av.AudioResampler(format='flt', layout='mono', rate=rate)
        for frame in container.decode(stream):
            chunks.extend(f.to_ndarray().reshape(-1) for f in resampler.resample(frame))
        chunks.extend(f.to_ndarray().reshape(-1) for f in resampler.resample(None))
    return np.concatenate(chunks).astype(np.float32) if chunks else np.zeros(0, np.float32)


def _read_clip(path):
    with wave.open(str(path)) as stream:
        rate = stream.getframerate()
        samples = np.frombuffer(stream.readframes(stream.getnframes()), '<i2').astype(np.float32) / 32768
    return samples, rate


def _write_clip(path, samples, rate):
    path = Path(path)
    temporary = path.with_name('.%s.clean' % path.name)
    try:
        with wave.open(str(temporary), 'wb') as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(rate)
            stream.writeframes((np.clip(samples, -1, 1) * 32767).astype('<i2').tobytes())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _stopped(error):
    """A video that started, a resident process at work or the time limit stop the separation by design."""
    if isinstance(error, InterruptedError):
        return True
    try:
        from ..music.service import Preempted
    except ImportError:
        return False
    return isinstance(error, Preempted)


def clean(clip, separate):
    """Replace the clip (a mono WAV) by its dialogue track when music is heard in its pauses, the dialogue track is
    clean there and it kept the speech. `separate(source, out_dir)` writes dialogue.wav and music.wav into out_dir.
    Returns True when the clip was replaced; any failure leaves the clip as it was."""
    try:
        mix, rate = _read_clip(clip)
        if len(mix) < rate:
            return False
        with tempfile.TemporaryDirectory(prefix='freevideo-voice-') as folder:
            separate(Path(clip), Path(folder))
            dialogue = _read(Path(folder) / 'dialogue.wav', rate)
            music = _read(Path(folder) / 'music.wav', rate)
        length = min(len(mix), len(dialogue), len(music))
        mix, dialogue, music = mix[:length], dialogue[:length], music[:length]
        heard, clean_after = judge(music, dialogue, rate)
        if not (heard and clean_after and speech_kept(mix, dialogue, rate)):
            return False
        _write_clip(clip, dialogue, rate)
        return True
    except Exception as error:  # noqa: BLE001 - the sample is kept as it is whatever the separation did
        if _stopped(error):
            LOGGER.info('The voice sample was kept as it was; the separation stopped (%s)', type(error).__name__)
        else:
            LOGGER.warning('The voice sample was kept as it was; its pauses could not be cleaned', exc_info=True)
        return False


def separator(jobs):
    """`separate(source, out_dir)` when this machine can split sound now, else None: an NVIDIA card with enough video
    memory, the model already on disk (nothing is downloaded for a sample), and no video, image or prompt job running.
    A video that starts meanwhile stops the separation and the sample is kept as it was."""
    try:
        from ..comfy_bridge import installation
        from ..stems import service
        from .routes import stems_supported
        from .stems import _busy
        root, machine = installation()
        if not stems_supported(machine) or not service.ready(machine['model_root']) or _busy(jobs):
            return None
        # With the server, the separation first lets an idle image worker hand back the card and unloads ComfyUI's own
        # models, as a stems job does; without it the engine lock stays taken after a picture and nothing is cleaned.
        server = getattr(jobs.port, 'server', None)

        def separate(source, out_dir):
            deadline = time.monotonic() + LIMIT
            # The model deleted meanwhile would make the service download it: that stops the separation instead.
            return service.separate(source, out_dir, server=server, cancelled=lambda: time.monotonic() > deadline
                                    or not service.ready(machine['model_root']))
        return separate
    except Exception:  # noqa: BLE001 - no machine information, or no engine here: no cleaning
        return None

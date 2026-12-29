"""The video file is written while the rest of the picture is still being decoded.

Decoding, colour conversion, the MP4 and the kept frames used to follow one another, and the card had nothing to do
during the last three. A finished clip's frames never change again, so the encoder takes them as they come. The
frames, and the file they give, are the ones written afterwards (write_video): only the time differs.
"""
import collections
import importlib
import itertools
import json
import logging
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace

from . import shared_file, video_colour, video_threads

SWITCH = 'FREEVIDEO_WRITE_WHILE_DECODING'


def switched_off():
    return os.environ.get(SWITCH, '1').lower() in ('0', 'off', 'false')


def audio_rate(base):
    """The sound decoder's sampling rate before it is loaded: the file names its tracks at its beginning. None: not said."""
    try:
        rate = json.loads((Path(base) / 'audio_vae' / 'config.json').read_text(encoding='utf-8')).get('sampling_rate')
    except (OSError, ValueError, AttributeError):
        return None
    return rate if type(rate) is int and rate > 0 else None


def can_write_video():
    """Whether this diffusers has the parts of encode_video that write_video uses."""
    export = importlib.import_module('diffusers.utils.export_utils')
    return all(callable(getattr(export, name, None)) for name in ('_import_av', '_prepare_audio_stream', '_write_audio'))


def write_video(chunks, fps, output_path, audio, audio_sample_rate, wait=lambda: None):
    """encode_video's file, byte for byte, from uint8 frames that are still being made: `chunks` gives them in order, and
    audio() the sound, None while it is not known; after wait() it is. A file that is not finished is closed and left to the
    caller.

    The sound is encoded beside the picture as soon as it is known, which may be before the last frame or after the picture's
    own end. Its packets are kept and written where they always were, after the picture's."""
    from . import frames_beside
    export = importlib.import_module('diffusers.utils.export_utils')
    av = export._import_av()
    chunks = iter(chunks)
    first = next(chunks)
    container = av.open(output_path, mode='w')
    written, encoding, packets = False, None, []

    def encode_sound(last=False):
        """Begun once the file has its header: writing that opens both encoders. After the last frame it waits for the sound."""
        nonlocal encoding
        if encoding is None and written and not frames_beside.switched_off() and (last or audio() is not None):
            def encode():
                wait()
                export._write_audio(SimpleNamespace(mux=packets.append), sound, audio(), audio_sample_rate, av)
            encoding = Later(encode, 'freevideo-encode-sound')
    try:
        stream = video_colour.written(video_threads.pin(container.add_stream('libx264', rate=int(fps))))
        stream.height, stream.width = first.shape[1:3]
        stream.pix_fmt = 'yuv420p'
        sound = export._prepare_audio_stream(container, audio_sample_rate)
        for chunk in itertools.chain([first], chunks):
            for picture in chunk.numpy():
                for packet in stream.encode(av.VideoFrame.from_ndarray(picture, format='rgb24')):
                    container.mux(packet)
                    written = True
            encode_sound()
        encode_sound(last=True)
        for packet in stream.encode():
            container.mux(packet)
        if encoding is None:
            wait()
            export._write_audio(container, sound, audio(), audio_sample_rate, av)
        else:
            encoding.result()
            for some in packets:
                container.mux(some)
    finally:
        if encoding is not None:
            encoding.wait()             # it uses an encoder of the file that is closed here
        container.close()


def begin(base, path, fps, *unusual, held=None):
    """A Writer for `path`, or None where the file is written afterwards as before: something of `unusual` is asked for (frames
    cut off, another size, a sound of its own), the rate is not known, or this diffusers has no such writer."""
    if any(unusual) or switched_off() or not can_write_video():
        return None
    rate = audio_rate(base)
    return rate and Writer(path, fps, rate, held)


class Writer:
    """One thread that encodes the frames given to it, in order.

    `held`: at most so many frames wait for the encoder, and put() waits with them (frames that are nowhere else in memory).
    None: they are views of frames that stay in memory anyway."""

    def __init__(self, path, fps, rate, held=None):
        self.path, self.fps, self.rate, self.held = Path(path), fps, rate, held
        self.waiting, self.audio, self.error, self.thread = collections.deque(), None, None, None
        self.ended = self.complete = self.stopped = False
        self.changed = threading.Condition()

    def put(self, frames):
        """The next finished uint8 frames, [frames, height, width, 3]; they are not changed any more. What stopped the encoder
        (a full disk) is raised here: the rest of the video is not decoded for nothing."""
        if self.thread is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.thread = threading.Thread(target=self._run, name='freevideo-write-video', daemon=True)
            self.thread.start()
        with self.changed:
            self.changed.wait_for(lambda: self.held is None or self.error is not None or not self.waiting
                                  or sum(map(len, self.waiting)) + len(frames) <= self.held)
            if self.error is not None:
                raise self.error
            self.waiting.append(frames)
            self.changed.notify_all()

    def sound(self, audio):
        """The sound where it is known before the last frame: the one finish() gets."""
        with self.changed:
            self.audio = audio
            self.changed.notify_all()

    def end(self):
        """Every frame was given. The encoder still holds the last second or two of the picture: it writes them while the sound
        is decoded, and not after it. What goes wrong there is raised by finish(), as before."""
        from . import frames_beside
        if frames_beside.switched_off():
            return
        with self.changed:
            self.ended = True
            self.changed.notify_all()

    def finish(self, audio):
        """The sound, once every frame was given. Returns when the file is complete; what stopped the thread is raised here."""
        with self.changed:
            self.audio, self.ended, self.complete = audio, True, True
            self.changed.notify_all()
        self.thread.join()
        if self.error is not None:
            raise self.error

    def stop(self):
        """Nothing is left at `path`: the video did not come to its end, or the finished file has its own name by now."""
        if self.thread is None:
            return
        with self.changed:
            self.stopped = True
            self.waiting.clear()
            self.changed.notify_all()
        self.thread.join()
        try:
            shared_file.remove(self.path)
        except OSError:             # an unfinished file that stays is no reason to lose what ended the video
            logging.getLogger(__name__).warning('An unfinished video file could not be removed', exc_info=True)

    def _pictures(self):
        while True:
            with self.changed:
                self.changed.wait_for(lambda: self.stopped or self.waiting or self.ended)
                if self.stopped:
                    raise _Stopped()
                if not self.waiting:
                    return
                frames = self.waiting.popleft()
                self.changed.notify_all()
            yield frames

    def _wait_for_sound(self):
        with self.changed:
            self.changed.wait_for(lambda: self.stopped or self.complete or self.audio is not None)
            if self.stopped:
                raise _Stopped()

    def _run(self):
        try:
            write_video(self._pictures(), self.fps, str(self.path), lambda: self.audio, self.rate, self._wait_for_sound)
        except _Stopped:
            pass
        except BaseException as error:          # noqa: BLE001 - raised by finish(), where the file was written before
            with self.changed:
                self.error = error
                self.waiting.clear()
                self.changed.notify_all()


class _Stopped(Exception):
    pass


class Later:
    """One piece of work done beside the rest; result() waits for it and raises what stopped it. seconds: how long it took."""

    def __init__(self, work, name='freevideo-save-frames'):
        self.error, self.seconds = None, 0.

        def run():
            began = time.perf_counter()
            try:
                work()
            except BaseException as error:      # noqa: BLE001
                self.error = error
            self.seconds = time.perf_counter() - began
        self.thread = threading.Thread(target=run, name=name, daemon=True)
        self.thread.start()

    def over(self):
        return not self.thread.is_alive()

    def wait(self):
        self.thread.join()

    def result(self):
        self.wait()
        if self.error is not None:
            raise self.error

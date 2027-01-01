"""A stand-in for the video model, so that a plugin that edits with it can be run with no graphics card and no model (plugin_try).

All of it is the real one's (plugin_video_engine) but the model: the size it draws at, the frames and their places in time, the way the
result goes back into the whole video. In place of a picture there is a flat colour, another one for other words, mixed with the noise
it is given and with `clip.signal` by as much as `start` keeps."""
import hashlib
import os
import sys
from fractions import Fraction
from pathlib import Path

import numpy as np

from .plugin_video import FPS, _arrays, _write
from .plugin_video_engine import LONGEST, Engine
from .plugin_video_pipe import NotOnCard, VideoError

CELL, CHANNELS, STEPS = 16, 4, 8
LEFT = (1., .95, .9, .8, .65, .5, .3, .15)       # the noise left before each step


def write_film(path, frames):
    """Without loss."""
    import av
    from . import video_colour
    with av.open(str(path), 'w') as output:
        stream = video_colour.mark(output.add_stream('libx264rgb', rate=FPS, options=dict(qp='0', preset='ultrafast')), video_colour.RGB)
        stream.height, stream.width, stream.pix_fmt = *frames.shape[1:3], 'rgb24'
        for index, picture in enumerate(frames):
            frame = av.VideoFrame.from_ndarray(picture, format='rgb24')
            frame.pts, frame.time_base = index, Fraction(1, FPS)
            output.mux(stream.encode(frame))
        output.mux(stream.encode())
    return path


class FakeEngine(Engine):
    def __init__(self, files=None, out=None, has=('words', 'was', 'each'), most=LONGEST, prompts=None):
        super().__init__()
        self.prompts = prompts or {}        # as Remote has them: {file: the words it was made from}
        self.files = None if files is None else {os.path.realpath(one) for one in files}      # what a node may open, beside its own folder
        self.out, self.has, self.most, self.asked, self._busy = out, list(has), most, [], False

    def about(self):
        self._free()
        return dict(can=True, has=self.has, limits=dict(frames=self.most))

    def _free(self):
        if self._busy:
            raise NotOnCard('context.video answers only in run itself, not in a function given to context.on_card')

    def _clip(self, source, first, count, folder):
        """(the part's pictures at the size it is drawn at with what is known of it, the request's words for it)."""
        from . import region_video
        path = os.path.realpath(source)
        if not os.path.isfile(path) or self.files is not None and path not in self.files and not Path(path).is_relative_to(os.path.realpath(self.out)):
            raise VideoError('bad_request', why='source is not a file of this run')
        clip, first, count, size = self._part(path, first, count, folder)
        if count > self.most:
            raise VideoError('too_long', frames=count, longest=self.most)
        value = dict(clip=str(clip), first=first, count=count)
        return region_video.read(value, dict(width=size[0], height=size[1])), value

    @staticmethod
    def _signal(pictures):
        """[time, height, width, 4]: the mean colour of each cell, and nothing in the last."""
        drawn, height, width = pictures.shape[:3]
        count = (drawn - 5) // 17 * 5 + 2
        signal = np.zeros((count, height // CELL, width // CELL, CHANNELS), np.float32)
        for time in range(count):
            part = pictures[-(-time * drawn // count):-(-(time + 1) * drawn // count)].astype(np.float32).mean(0)
            signal[time, ..., :3] = part.reshape(height // CELL, CELL, width // CELL, CELL, 3).mean((1, 3)) / 127.5 - 1
        return signal

    @staticmethod
    def _noise(seed, shape):
        return np.random.default_rng([abs(int(seed)), 0]).standard_normal(shape, dtype=np.float32)

    def open(self, source, *, first=0, count=None, seed=1, into, stopped=None, progress=None):
        from .video_state import grid
        self._free()
        with self._folder(Path(into).parent) as folder:
            clip, _ = self._clip(source, first, count, folder)
        signal = self._signal(clip['pictures'])
        _write(into, dict(signal=signal, noise=self._noise(seed, signal.shape)))
        return grid(signal.shape, clip['frames'], len(clip['pictures']))

    def generate(self, source, state, *, first=0, count=None, seed=1, prompt, start=1., was=None, words=(), each=None, into, stopped=None, progress=None):
        from .video_state import grid, put_back
        from .word_places import places
        self._free()
        given, into = _arrays(state), Path(into)
        for word in words:
            if not places(word['text'], prompt):
                raise VideoError('word_not_in_prompt', word=word['text'])
        self.asked.append(dict(prompt=prompt, start=start, was=was, words=[dict(word) for word in words], first=first, count=count))
        with self._folder(into.parent) as folder:
            clip, value = self._clip(source, first, count, folder)
            original, area = self._signal(clip['pictures']), given['area'].astype(bool)
            noise = given.get('noise', self._noise(seed, original.shape))
            redraw = given.get('redraw', area).astype(np.float32)[..., None]
            colour = np.zeros(CHANNELS, np.float32)
            colour[:3] = np.frombuffer(hashlib.sha256(prompt.encode()).digest()[:3], np.uint8) / 127.5 - 1
            painted = (1 - start) * given['signal'] + start * np.clip(colour + .15 * noise, -1, 1)
            drawn = np.where(area[..., None], (1 - redraw) * given['signal'] + redraw * painted, original).astype(np.float32)
            begins = min(range(STEPS), key=lambda step: abs(LEFT[step] - start))
            for left in LEFT[begins + 1:] if each else ():
                changed = each(left, _write(folder / 'look.safetensors', dict(picture=drawn, noise=noise, area=area)))
                if changed is not None:
                    after = _arrays(changed)
                    area, noise = after['area'].astype(bool), after['noise']
                    drawn = np.where(area[..., None], after['picture'], original).astype(np.float32)
            pictures, now = clip['pictures'].copy(), drawn[..., :3].repeat(CELL, 1).repeat(CELL, 2)
            for index in range(len(pictures)):
                time = index * len(drawn) // len(pictures)
                inside = area[time].repeat(CELL, 0).repeat(CELL, 1)
                pictures[index][inside] = np.clip((now[time][inside] + 1) * 127.5 + .5, 0, 255).astype(np.uint8)
            into.mkdir(parents=True, exist_ok=True)
            put_back(write_film(folder / 'drawn.mp4', pictures), value, clip, area, into / 'film.mp4')
        _write(into / 'state.safetensors', dict(signal=drawn, noise=noise))
        return dict(started=[begins, STEPS], settings=dict(stand_in=True, steps=STEPS), grid=grid(drawn.shape, clip['frames'], len(pictures)))

    def on_card(self, function, *args, **named):
        """As the real one takes it (plugin_video_pipe.Remote.on_card), but here in this process."""
        found = sys.modules.get(getattr(function, '__module__', None))
        for part in str(getattr(function, '__qualname__', '')).split('.'):
            found = getattr(found, part, None)
        if found is not function:
            raise TypeError('context.on_card takes a function written at the outermost level of a file of the plugin, not a lambda or one made inside run')
        self._free()
        self._busy = True
        try:
            return function(*args, **named)
        finally:
            self._busy = False

"""`context.video` of a node made with `video_model`: the author says what a video starts from and where it may change, and FreeVideo
draws it. This is the side in the author's process; it never sees a model. What draws is an engine with three methods:

    about()                                                            {can, why?, has: [words, was, each], limits: {frames}}
    open(source, first=, count=, seed=, into=)                         writes `signal` and `noise` into the file `into`; its grid
    generate(source, state, first=, ..., prompt=, start=, into=)       writes film.mp4 (the whole original with what changed in its
                                                                       place) and state.safetensors (that stretch) into the folder

The real one answers over the run's pipe (plugin_video_pipe.Remote); plugin_video_fake has one that needs no graphics card."""
import os
import shutil
from pathlib import Path

import numpy as np

from .plugin_video_pipe import VideoError

FPS = 24
GROW, FEATHER = 24, 16      # pixels, as when FreeVideo redraws a part itself


class Grid:
    """What was opened and how the state lies on it. `frames` at 24 a second, `height` and `width` as a person sees it; `cell` and `block`, the
    pixels of a cell and of the smallest part that can be drawn again; `channels`; `time(i)`, the place in time of frame i."""

    def __init__(self, told, shape, shown):
        self.told, self.shape = told, tuple(shape[:3])
        self.frames, self.channels = int(told['frames']), int(shape[3])
        # The engine may draw in another size than the video has: what an author measures is the video's own pixels.
        self.width, self.height = shown
        self.cell = self.width / shape[2]
        self._block = max(1, round(told['block'] / told['cell']))       # in cells
        self.block = self.cell * self._block

    def time(self, frame):
        return int(self.told['time'][frame])


def _arrays(path):
    from safetensors.numpy import load_file
    return load_file(str(path))


def _write(path, arrays):
    from safetensors.numpy import save_file
    save_file({name: np.ascontiguousarray(value) for name, value in arrays.items()}, str(path))
    return path


def _picture(mask):
    """One mask as an L image, white where chosen."""
    from PIL import Image
    mask = np.asarray(mask)
    if mask.ndim != 2:
        raise VideoError('bad_state', array='mask', given=str(list(mask.shape)), wanted='[height, width]')
    if mask.dtype != np.bool_:
        mask = mask > (.5 if mask.dtype.kind == 'f' else 127)
    return Image.fromarray(mask.astype(np.uint8) * 255, 'L')


def _shown(path):
    from .editor_frames import shown_size
    from .plugin_upright import open_media
    with open_media(path) as source:
        return shown_size(next(source.decode(video=0)), source.streams.video[0].sample_aspect_ratio)


class Clip:
    """A video ready to be edited. Change `signal` (the picture) and `noise` in place, or give them new arrays of the same shape."""

    def __init__(self, video, source, part, seed, grid, arrays, prompt='', drawn=False):
        self.prompt = prompt        # the words the video was made from, '' where nobody knows them
        self._video, self._source, self._part, self.seed, self.grid = video, source, part, seed, grid
        self.signal, self.noise = arrays['signal'], arrays['noise']
        self._noise, self._drawn = self.noise.copy(), drawn

    def fresh_noise(self, number):
        """Other noise of the same size, the same again for the same seed and number."""
        keys = np.array([int(self.seed) % 2 ** 64, int(number) % 2 ** 64], dtype=np.uint64)
        return np.random.Generator(np.random.Philox(key=keys)).standard_normal(self.signal.shape, dtype=np.float32)

    def _masks(self, path):
        """The mask of each frame that was opened. The file has one for every frame of the whole original, so they are taken by the
        number of the frame, as the engine takes the pictures (redo_audio.passes)."""
        from .plugin_upright import open_media
        from .redo_audio import _rate
        first, count, out, number = self._part[0], self.grid.frames, [], -1
        if self._source.endswith('.safetensors'):
            rate = FPS
        else:
            with open_media(self._source) as source:
                rate = _rate(source.streams.video[0])
        with open_media(path) as source:
            for frame in source.decode(video=0):
                number += 1
                if number < round(first * rate / FPS):
                    continue
                now = frame.to_ndarray(format='gray')
                while len(out) < count and round((first + len(out)) * rate / FPS) <= number:
                    out.append(now)
                if len(out) == count:
                    return out
        if not out:
            raise VideoError('bad_state', array='masks', given=number + 1, wanted=round(first * rate / FPS) + 1)
        return out + out[-1:] * (count - len(out))

    def cells(self, masks, grow=GROW, feather=FEATHER):
        """Which cells may change, bool [time, height, width], in whole blocks. `masks`: the file a mask input gave, one mask
        [height, width] for all frames, or one for each frame; white is chosen. `grow` and `feather`, in pixels, make it larger."""
        from PIL import Image
        from .image_gen import region_edit
        if isinstance(masks, (str, os.PathLike)):
            masks = self._masks(str(masks))
        elif getattr(masks, 'ndim', 0) == 2:
            masks = [masks] * self.grid.frames
        if len(masks) != self.grid.frames:
            raise VideoError('bad_state', array='masks', given=len(masks), wanted=self.grid.frames)
        times, rows, columns = self.grid.shape
        block, reach = self.grid._block, round(grow + feather)
        out, seen = np.zeros(self.grid.shape, bool), {}
        for frame, mask in enumerate(masks):
            if id(mask) not in seen:
                picture = _picture(mask).resize((self.grid.width, self.grid.height), Image.Resampling.NEAREST)
                if reach and not region_edit.selection_is_empty(picture):
                    picture = region_edit.grown_mask(picture, reach)
                # A block is in when any pixel of it is.
                ys, xs = np.nonzero(np.asarray(picture))
                small = np.zeros((-(-rows // block), -(-columns // block)), bool)
                small[ys * rows // self.grid.height // block, xs * columns // self.grid.width // block] = True
                seen[id(mask)] = mask, small.repeat(block, 0).repeat(block, 1)[:rows, :columns]
            out[self.grid.time(frame)] |= seen[id(mask)][1]
        last = self.grid.time(self.grid.frames - 1)
        out[last + 1:] = out[last]            # a short clip is drawn longer than it is
        if reach:        # a thing that moves is a little earlier or later than its cell of time
            wide = out.copy()
            wide[1:] |= out[:-1]
            wide[:-1] |= out[1:]
            out = wide
        return out


class Step:
    """What `each` is given: `left`, the noise left from 1 to 0, and `picture`, `noise` and `area`, which it may change."""

    def __init__(self, left, picture, noise, area):
        self.left, self.picture, self.noise, self.area = left, picture, noise, area


class Made:
    """What one drawing gave. `started`: [the step it began at, of how many]; `settings`: what it was drawn with."""

    def __init__(self, clip, folder, answer):
        self._clip, self._folder, self._answer = clip, folder, answer
        self.started, self.settings = answer.get('started'), answer.get('settings') or {}

    def save(self, name='video'):
        """The file of it, to be returned as an output: the whole original, with what changed in its place."""
        video, word = self._clip._video, ''.join(sign for sign in str(name) if sign.isalnum() or sign in '-_')[:40] or 'video'
        target = video.out / ('%s-%d.mp4' % (word, video._next()))
        try:
            os.link(self._folder / 'film.mp4', target)
        except OSError:
            shutil.copyfile(self._folder / 'film.mp4', target)
        return str(target)

    def open(self):
        """A clip to go on from: what was drawn, as it is now."""
        clip, arrays = self._clip, _arrays(self._folder / 'state.safetensors')
        part = (0, None) if clip._source.endswith('.safetensors') else clip._part         # of pictures there is no more than those
        grid = Grid(self._answer['grid'], arrays['signal'].shape, (clip.grid.width, clip.grid.height))
        return Clip(clip._video, str(self._folder / 'film.mp4'), part, clip.seed, grid, arrays, clip.prompt, drawn=True)


class Video:
    """`context.video`. `out`: the folder the node writes to; `prompts`: {file: the words it was made from} of what the node was given."""

    def __init__(self, engine, out, prompts=None):
        self._prompts = {os.path.realpath(path): text for path, text in (prompts or {}).items()}
        self._engine, self.out, self._work = engine, Path(out), Path(out) / '.clips'
        self._count, self._about = 0, None

    def __reduce__(self):
        return self._engine.__reduce__()        # it answers only in run itself, and says so

    @property
    def can(self):
        return bool(self._said().get('can'))

    @property
    def limits(self):
        """{'frames': the most one clip holds, 'seconds': the same}."""
        frames = self._said()['limits']['frames']
        return dict(frames=frames, seconds=frames / FPS)

    def _said(self):
        if self._about is None:
            self._about = self._engine.about()
        return self._about

    def _ready(self, *asked):
        said = self._said()
        if not said.get('can'):
            raise VideoError(said.get('why') or 'video_model_not_here')
        missing = [name for name in asked if name not in said.get('has', ())]
        if missing:
            raise VideoError('not_here', what=missing[0])

    def _next(self):
        self._count += 1
        return self._count

    def _place(self, what):
        self._work.mkdir(parents=True, exist_ok=True)
        return self._work / ('%s-%d' % (what, self._next()))

    def open(self, path=None, first=0, count=None, seed=1, frames=None):
        """A video, or `count` of its frames from `first` on (24 a second), or pictures [frame, height, width, 3], as a clip."""
        self._ready()
        if (path is None) == (frames is None):
            raise VideoError('bad_request', why='open a path or frames')
        if frames is not None:
            frames = np.asarray(frames)
            if frames.ndim != 4 or frames.shape[3] != 3 or frames.dtype != np.uint8 or not len(frames):
                raise VideoError('bad_state', array='frames', wanted='uint8 [frames, height, width, 3]')
            path, shown = _write(self._place('frames').with_suffix('.safetensors'), dict(frames=frames)), (frames.shape[2], frames.shape[1])
        most = self.limits['frames']
        if count is not None and count > most:
            raise VideoError('too_long', frames=int(count), most=most)
        into, part, path = self._place('open').with_suffix('.safetensors'), (int(first), None if count is None else int(count)), str(path)
        told = self._engine.open(path, first=part[0], count=part[1], seed=int(seed), into=into)
        arrays = _arrays(into)
        into.unlink()
        return Clip(self, path, part, int(seed), Grid(told, arrays['signal'].shape, _shown(path) if frames is None else shown), arrays, self._prompts.get(os.path.realpath(path), ''))

    def generate(self, clip, area, prompt='', start=1.0, redraw=None, words=None, was=None, each=None):
        """Draws once. `area`: where the result may differ from the original. `redraw`: what of it the model draws, all of it when not given,
        or numbers from 0 to 1; the rest of `area` is shown as clip.signal has it. `start`: how much noise it begins from."""
        words = list(words or ())
        self._ready(*(name for name, value in (('words', words), ('was', was), ('each', each)) if value))
        cells, full = clip.grid.shape, (*clip.grid.shape, clip.grid.channels)
        state = dict(signal=_checked('signal', clip.signal, full), area=_checked('area', area, cells, bool))
        noise = _checked('noise', clip.noise, full)
        changed = not np.array_equal(noise, clip._noise)
        if was and (changed or redraw is not None):
            raise VideoError('bad_request', why='was goes without redraw and without a change to clip.noise')
        if changed or clip._drawn and not was:        # one that goes on from a drawing has that drawing's noise, not the seed's
            state['noise'] = noise
        if not state['area'].any():
            raise VideoError('no_area')
        if redraw is not None:
            state['redraw'] = _checked('redraw', redraw, cells, np.float32)
        rows = []
        for number, word in enumerate(words):
            row = {key: word[key] for key in word if key != 'area'}
            if word.get('area') is not None:
                row['area'] = 'word%d' % number
                state[row['area']] = _checked('area of a word', word['area'], cells, bool)
            rows.append(row)
        given, into = self._place('state').with_suffix('.safetensors'), self._place('made')
        _write(given, state)
        into.mkdir()
        answer = self._engine.generate(clip._source, given, first=clip._part[0], count=clip._part[1], seed=clip.seed, prompt=str(prompt), start=float(start), was=was,
                                       words=rows, each=None if each is None else self._look(each, cells, full), into=into)
        given.unlink(missing_ok=True)
        return Made(clip, into, answer)

    def _look(self, each, cells, full):
        def look(left, path):
            before = _arrays(path)
            step = Step(left, *(before[name].copy() for name in ('picture', 'noise', 'area')))
            each(step)
            after = dict(picture=_checked('picture', step.picture, full), noise=_checked('noise', step.noise, full), area=_checked('area', step.area, cells, bool))
            if all(np.array_equal(before[name], after[name]) for name in after):
                return None
            return _write(self._place('looked').with_suffix('.safetensors'), after)
        return look

    def on_card(self, function, *args, **named):
        return self._engine.on_card(function, *args, **named)

    def close(self):
        """The states are of no use after the run."""
        shutil.rmtree(self._work, ignore_errors=True)


def _checked(name, value, shape, kind=np.float32):
    value = np.asarray(value)
    if value.shape != tuple(shape) or value.dtype.kind not in 'bfiu':
        raise VideoError('bad_state', array=name, given='%s %s' % (value.dtype, list(value.shape)), wanted=str(list(shape)))
    if value.dtype.kind == 'f' and not np.isfinite(value).all():
        raise VideoError('bad_state', array=name, why='has numbers that are none')
    return value.astype(kind)

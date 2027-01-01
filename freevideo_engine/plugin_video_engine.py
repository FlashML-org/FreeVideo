"""The video model as a plugin's node borrows it: what this computer can do, a video opened, a part of it drawn on.

Three methods, each a turn among the videos of this program, on whichever card is free, so a plugin and a person's own video never
want the card at once. What comes in here has been checked and copied (plugin_video_desk); what goes out is a film, the state it
ended in and plain numbers. Nothing of it becomes a video of the person's library: a run of this kind has a folder of its own,
which goes with it.
"""
import hashlib
import json
import logging
import math
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

from .plugin_video_pipe import CODES, Stopped, VideoError

log = logging.getLogger(__name__)
FPS = 24
LONGEST = 360                   # frames drawn at once: 15 s, the longest this program makes in one piece
LARGEST = 1344 * 768            # pixels of a picture as the model draws it; a larger film is drawn at this and put back at its own size
SMALLEST_SIDE, BLOCK = 256, 32
STEPS = 16
LOOK, LOOK_AT_STEPS = .1, .01   # seconds between two looks at a run
ENDING = 60                     # seconds a stopped run is waited for


def size_for(width, height):
    """The size the model draws a picture of `width` x `height` at: its shape, whole blocks, no larger than LARGEST."""
    scale = min(1., math.sqrt(LARGEST / (width * height)))
    scale = max(scale, SMALLEST_SIDE / min(width, height))
    made = [max(SMALLEST_SIDE, round(side * scale / BLOCK) * BLOCK) for side in (width, height)]
    while made[0] * made[1] > LARGEST * 1.02 and max(made) > SMALLEST_SIDE:
        made[made.index(max(made))] -= BLOCK
    return tuple(made)


class Engine:
    def __init__(self, executor=None):
        self._executor = executor

    # --- the three methods --------------------------------------------------------------------------------------------

    def about(self):
        from . import host, startup_work
        # Inside ComfyUI its own queue has the videos; a Mac's engine does not hold a part of a picture.
        if sys.platform == 'darwin' or self._executor is None and not host.own():
            return dict(can=False, why='not_here')
        if not startup_work.video_ready():
            return dict(can=False, why='video_model_not_here')
        return dict(can=True, has=['words', 'was', 'each'], limits=dict(frames=LONGEST))

    def open(self, source, *, first=0, count=None, seed=1, into, stopped, progress):
        into = Path(into)
        with self._folder(into.parent) as folder:
            clip, first, count, size = self._part(source, first, count, folder)
            borrowed = dict(open=dict(clip=str(clip), first=first, count=count, seed=int(seed) % 2 ** 63, width=size[0], height=size[1],
                                      into=str(folder / 'open.safetensors')))
            done = self._run(dict(text='', width=size[0], height=size[1], seconds=count / FPS, seed=0), borrowed, folder, stopped, progress)
            os.replace(folder / 'open.safetensors', into)
            return done['grid']

    def generate(self, source, state, *, first=0, count=None, seed=1, prompt, start=1., was=None, words=(), each=None, into, stopped, progress):
        into = Path(into)
        with self._folder(into.parent) as folder:
            clip, first, count, size = self._part(source, first, count, folder)
            made = folder / 'made.safetensors'
            asked = dict(file=str(Path(state).resolve()), sha256=_sha256(state), start=float(start), made=str(made), each=each is not None,
                         words=[dict(text=one['text'], strength=one.get('strength', 1.), until=one.get('until', 0.), area=one.get('area')) for one in words or ()])
            if was is not None:
                asked['was'] = was
            if each is not None:
                (folder / 'steps').mkdir()
                asked['mailbox'] = str(folder / 'steps')
            request = dict(clip=str(clip), first=first, count=count, state=asked)
            settings = dict(steps=STEPS, two_pass=False, width=size[0], height=size[1])
            done = self._run(dict(text=prompt, width=size[0], height=size[1], seconds=count / FPS, seed=int(seed) % 2 ** 53, two_pass=False,
                                  base_steps=STEPS, step_cache='none', force_regenerate=True, allow_empty_prompt=True,
                                  region_edit=json.dumps(request)),
                             dict(root=str(folder)), folder, stopped, progress, made=made, each=each)
            into.mkdir(parents=True, exist_ok=True)
            film = Path(done['output'])
            if not film.is_relative_to(folder):
                raise VideoError('engine_failed')
            os.replace(film, into / 'film.mp4')
            begun, grid = _finished(made, into / 'state.safetensors', count, size)
            return dict(started=begun, settings=settings, grid=grid)

    # --- what they share ----------------------------------------------------------------------------------------------

    @staticmethod
    def _folder(beside):
        return _Folder(beside)

    def _part(self, source, first, count, folder):
        """(video file, first frame, frames, size drawn at) of the part asked for."""
        from . import redo_audio
        source = Path(source)
        if source.suffix.lower() == '.safetensors':
            source = _film_of(source, folder / 'frames.mp4')
        elif source.suffix.lower() != '.mp4':
            # What is in the file counts, not its name; the readers of the engine ask for this one.
            named = folder / 'clip.mp4'
            try:
                os.link(source, named)
            except OSError:
                shutil.copyfile(source, named)
            source = named
        try:
            total = redo_audio.length(source)
            width, height = _shown(source)
        except (ValueError, OSError):
            raise VideoError('bad_request', why='the video could not be read') from None
        if first >= total:
            raise VideoError('bad_request', why='first is past the end of the video', frames=total)
        count = total - first if count is None else min(count, total - first)
        if count > LONGEST:
            raise VideoError('too_long', frames=count, longest=LONGEST)
        return source.resolve(), first, count, size_for(width, height)

    def _run(self, inputs, borrowed, folder, stopped, progress, made=None, each=None):
        """One turn among the videos. What it made: its film's path, or the summary a video that was opened leaves."""
        from .tasks import engine_executor
        executor = self._executor or engine_executor.shared()
        if stopped():
            raise Stopped
        handle = dict(run_id=executor.add(engine_executor._inputs(**inputs, borrowed=borrowed)))
        steps, told = _Steps(folder / 'steps', each) if each is not None else None, -1.
        try:
            while True:
                state = executor.state(handle)      # read before its progress, so the last of that is told too
                if state in ('pending', 'running'):
                    if stopped():
                        raise Stopped
                    if steps is not None:
                        steps.look()
                share = ((executor.progress(handle) or {}).get('overall') or {}).get('fraction')
                if isinstance(share, (int, float)) and math.isfinite(share) and share > told:
                    told = share
                    progress(min(1., max(0., float(share))))
                if state not in ('pending', 'running'):
                    break
                time.sleep(LOOK if steps is None else LOOK_AT_STEPS)
            history = executor.history(handle) or {}
            if state != 'succeeded':
                raise _failure(history.get('error') or {}, made, folder)
            answer = dict(history.get('summary') or {})
            if made is not None:
                answer['output'] = executor.output(self._node(executor, handle))
            return answer
        except BaseException as error:
            self._end(executor, handle, steps)
            if steps is not None and steps.failed is not None and error is not steps.failed:
                raise steps.failed from None
            raise
        finally:
            executor.release(handle)

    @staticmethod
    def _node(executor, handle):
        with executor.lock:
            return executor.records[handle['run_id']]['node']

    @staticmethod
    def _end(executor, handle, steps):
        """The run's own end, whatever ended this: its files are gone after this."""
        if steps is not None:
            steps.close()
        until = time.monotonic() + ENDING
        while executor.state(handle) in ('pending', 'running'):
            executor.cancel(handle)
            if time.monotonic() > until:
                log.warning('A run a plugin asked for has not ended after %d seconds', ENDING)
                return
            time.sleep(LOOK)


class _Folder:
    """A folder of one run beside where its result goes, away again with everything in it."""
    def __init__(self, beside):
        self.beside = Path(beside)

    def __enter__(self):
        self.path = Path(tempfile.mkdtemp(prefix='run-', dir=self.beside)).resolve()
        return self.path

    def __exit__(self, *_):
        shutil.rmtree(self.path, ignore_errors=True)


class _Steps:
    """The other end of video_state.Mailbox: hands each step to `each` and what comes of it back."""
    def __init__(self, folder, each):
        self.folder, self.each, self.failed = folder, each, None

    def look(self):
        for asked in sorted(self.folder.glob('ask-*.safetensors'), reverse=True):
            name = asked.stem[len('ask-'):]
            answer = self.folder / ('answer-%s.safetensors' % name)
            if answer.exists() or self.failed is not None:
                continue
            try:
                given = self.each(int(name) / 1e6, asked)
            except BaseException as error:
                self.failed = error
                part = self.folder / ('answer-%s.part' % name)
                part.write_text(json.dumps(dict(about=type(error).__name__)), encoding='utf-8')
                os.replace(part, self.folder / ('answer-%s.json' % name))
                raise
            os.replace(asked if given is None else given, answer)
            asked.unlink(missing_ok=True)

    def close(self):
        try:
            (self.folder / 'closed').touch()
        except OSError:
            pass


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as file:
        while block := file.read(1 << 22):
            digest.update(block)
    return digest.hexdigest()


def _shown(path):
    import av
    from .editor_frames import shown_size
    try:
        with av.open(str(path)) as container:
            frame = next(container.decode(video=0), None)
            if frame is None:
                raise ValueError('no picture')
            return shown_size(frame, container.streams.video[0].sample_aspect_ratio)
    except av.FFmpegError as error:
        raise ValueError('not a video') from error


def _film_of(source, target):
    """Pictures a node computed, as a video whose pictures are exactly those."""
    import av
    from safetensors import safe_open
    from . import video_colour
    with safe_open(str(source), framework='numpy') as arrays, av.open(str(target), 'w') as writer:
        frames = arrays.get_slice('frames')
        count, height, width, _ = frames.get_shape()
        stream = video_colour.mark(writer.add_stream('libx264rgb', rate=FPS), video_colour.RGB)
        stream.width, stream.height, stream.pix_fmt, stream.options = width, height, 'rgb24', {'crf': '0', 'preset': 'veryfast'}
        for index in range(count):
            for packet in stream.encode(av.VideoFrame.from_ndarray(frames[index:index + 1][0], format='rgb24')):
                writer.mux(packet)
        for packet in stream.encode(None):
            writer.mux(packet)
    return target


def _finished(made, target, count, size):
    """Leaves signal and noise of the state a run ended in at `target`: ([the step it began with, steps], the grid)."""
    from safetensors import safe_open
    from safetensors.numpy import save_file
    with safe_open(str(made), framework='numpy') as arrays:
        said = arrays.metadata() or {}
        kept = {name: arrays.get_tensor(name) for name in ('signal', 'noise') if name in arrays.keys()}
    save_file(kept, str(target))
    from .geometry import SHORTEST_FRAMES, aligned_frames
    from .video_state import grid
    return [int(said['first']), int(said['steps'])], grid(kept['signal'].shape, count, aligned_frames(max(count, SHORTEST_FRAMES)))


def _failure(error, made, folder):
    """The VideoError a run that failed ends in: what went wrong with the state, else what the run's own records say."""
    if made is not None:
        try:
            said = json.loads(made.with_suffix('.error.json').read_text(encoding='utf-8'))
            if said.get('code') in CODES:
                more = {} if said.get('about') is None else dict(word=said['about']) if said['code'] == 'word_not_in_prompt' else dict(about=said['about'])
                return VideoError(said['code'], **more)
        except (OSError, ValueError, AttributeError):
            pass
    code, message = str(error.get('code') or ''), str(error.get('message') or '')
    if code == 'cancelled':
        return Stopped()
    kinds = {error.get('failure_kind')}
    for path in folder.rglob('*.engine.json'):
        try:
            kinds.add((json.loads(path.read_text(encoding='utf-8')).get('failure') or {}).get('kind'))
        except (OSError, ValueError, AttributeError):
            pass
    from .disk_space import free_bytes
    if 'No space left' in message or free_bytes(folder) < 1 << 26:
        return VideoError('no_space')
    if 'ram_pressure' in kinds or error.get('system_memory') or error.get('paging_stop'):
        return VideoError('ram_pressure')
    if code in ('out_of_memory', 'insufficient_memory') or 'gpu_oom' in kinds or 'out of memory' in message.lower():
        return VideoError('out_of_memory')
    log.warning('A video a plugin asked for ended with: %s', message[:2000])
    return VideoError('engine_failed')

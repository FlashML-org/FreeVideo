"""What a plugin's process and FreeVideo say to each other when a node borrows the video model.

A node with `video_model` runs without the graphics card. What it asks for (open a video, draw one, run a function of its own on
the card) goes to the queue that started it (plugin_video_desk) over its standard input and output, one JSON object a line; arrays go
as files, by a bare name in the run's own folder `shared`. Nothing else is said there, and only that one process has the two ends:
`take()` moves them away from where a program it starts, or a print, would find them.

`Remote` has the three methods of an engine (about, open, generate), so that a node cannot tell whether it is the video model or a
stand-in that answers. This keeps a plugin from mistakes. It is no wall: a plugin's process has the rights of the person who installed it.
"""
import json
import math
import os
import pickle
import re
import sys
import threading
from pathlib import Path

LINE = 64 * 1024      # bytes of one line, its end included: a request is words and numbers, everything large is a file
SHARED = '.video'     # in the folder the node writes to
NAME = re.compile(r'[a-z][a-z0-9-]{0,40}(?:\.safetensors)?')
CODES = frozenset(('too_long', 'no_area', 'bad_state', 'video_model_not_here', 'word_not_in_prompt', 'bad_request', 'not_here', 'step_too_long',
                   'step_failed', 'step_lost', 'out_of_memory', 'ram_pressure', 'no_space', 'stopped', 'engine_failed', 'private_on', 'card_failed'))
# What these say is wrong with the computer, was asked for, or comes of what the person gave: never counted against the plugin.
NOT_THE_PLUGINS = dict(out_of_memory='out_of_memory', ram_pressure='ram_pressure', no_space='no_space', stopped='stopped', engine_failed='host_failed',
                       video_model_not_here='not_here', not_here='not_here', private_on='not_here',
                       too_long='bad_value', no_area='bad_value', word_not_in_prompt='bad_value')


class VideoError(Exception):
    """`code`, one of CODES, and `more`: what it is about (the word that is not there, the two sizes)."""
    def __init__(self, code, **more):
        self.code, self.more = code if code in CODES else 'engine_failed', more
        super().__init__(self.code + (' (%s)' % ', '.join('%s: %s' % one for one in more.items()) if more else ''))

    def __reduce__(self):
        return _error, (self.code, self.more)


def _error(code, more):
    return VideoError(code, **more)


class Stopped(VideoError):
    def __init__(self):
        super().__init__('stopped')

    def __reduce__(self):
        return Stopped, ()


class NotOnCard(RuntimeError):
    """The video model was asked for where it cannot answer: in a function that has the graphics card itself."""


def video_error(error):
    """The VideoError an error is, or was raised because of; else None."""
    seen = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, VideoError):
            return error
        seen.add(id(error))
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return None


def _no(word):
    raise ValueError('not a number: ' + word)


def line(value):
    """One message as it is written. ValueError: longer than a line may be, or a number that is none."""
    text = json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8', 'strict') + b'\n'
    if len(text) > LINE:
        raise ValueError('too long')
    return text


def read(stream):
    """The next message, a dict; None at the end. ValueError: not one line of JSON that says an object, read no further than LINE."""
    raw = stream.readline(LINE + 1)
    if not raw:
        return None
    if len(raw) > LINE or not raw.endswith(b'\n'):
        raise ValueError('too long, or broken off')
    try:
        value = json.loads(raw.decode('utf-8'), parse_constant=_no)
    except RecursionError:
        raise ValueError('nested too deep') from None
    if not isinstance(value, dict):
        raise ValueError('not an object')
    return value


def take():
    """(reader, writer) of this process, taken before any other code runs: from then on its standard input is empty and what it prints
    goes where its errors go. The two ends are not inherited by a program it starts."""
    sys.stdout.flush()
    reader, writer = os.dup(0), os.dup(1)      # os.dup: not inherited, on Windows too
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    os.dup2(2, 1)
    return os.fdopen(reader, 'rb'), os.fdopen(writer, 'wb', buffering=0)


class Remote:
    """The engine as a node's process has it. One question at a time: a second one, from another thread or from the function that looks
    at every step, is an error at once and not a wait without an end."""

    def __init__(self, reader, writer, out):
        self._reader, self._writer = reader, writer
        self.shared = Path(out) / SHARED
        self.shared.mkdir(parents=True, exist_ok=True)
        self._asked, self._made, self._turn = 0, 0, threading.Lock()

    def __reduce__(self):
        raise NotOnCard('context.video answers only in run itself, not in a function given to context.on_card')

    def new(self, what, ending='.safetensors'):
        self._made += 1
        return '%s-%d%s' % (what, self._made, ending)

    def _say(self, value):
        try:
            text = line(value)
        except ValueError:
            raise VideoError('bad_request', why='longer than %d bytes' % LINE) from None
        try:
            self._writer.write(text)
        except OSError:
            raise VideoError('engine_failed') from None

    def _ask(self, do, look=None, say=None, **fields):
        if not self._turn.acquire(blocking=False):
            raise VideoError('bad_request', why='the video model is at work for this node already')
        try:
            self._asked += 1
            number = self._asked
            self._say(dict(id=number, do=do, **fields))
            while True:
                try:
                    told = read(self._reader)
                except (OSError, ValueError):
                    told = None
                if told is None:
                    raise VideoError('engine_failed')      # FreeVideo ended
                if told.get('id') != number:
                    continue
                if 'step' in told:
                    self._say(dict(id=number, step=told['step'], **self._look(look, told)))
                elif 'at' in told:
                    if say is not None:
                        say(told['at'])
                elif 'error' in told:
                    failed, self._failed = getattr(self, '_failed', None), None
                    raise (Stopped() if told['error'] == 'stopped' else VideoError(told['error'], **told.get('more', {}))) from failed
                else:
                    return told.get('ok')
        finally:
            self._turn.release()

    def _look(self, each, told):
        try:
            changed = each(told['left'], self.shared / told['state'])
            if changed is None:
                return dict(state=None)
            name = self.new('looked')
            os.replace(changed, self.shared / name)
            return dict(state=name)
        except BaseException as error:   # noqa: BLE001 - the plugin's own, raised again where it asked
            self._failed = error
            return dict(failed=True)

    # --- an engine's three methods ------------------------------------------------------------------------------------

    def about(self):
        return self._ask('about')

    def open(self, source, *, first=0, count=None, seed=1, into, stopped=None, progress=None):
        name = self.new('open')
        grid = self._ask('open', say=progress, source=str(source), first=first, count=count, seed=seed, into=name)
        os.replace(self.shared / name, into)
        return grid

    def generate(self, source, state, *, first=0, count=None, seed=1, prompt, start=1., was=None, words=(), each=None, into, stopped=None, progress=None):
        given, made = self.new('state'), self.new('made', '')
        os.replace(state, self.shared / given)
        answer = self._ask('generate', each, progress, source=str(source), first=first, count=count, seed=seed, state=given, prompt=prompt, start=start,
                           was=was, words=list(words or ()), each=each is not None, into=made)
        into = Path(into)
        into.mkdir(parents=True, exist_ok=True)
        for name in ('film.mp4', 'state.safetensors'):
            os.replace(self.shared / made / name, into / name)
        (self.shared / made).rmdir()
        return answer

    def follow(self, pictures, prompts, keep, progress=None):
        """image_gen.segment.point_tracker()'s part, done by FreeVideo where the graphics card is: `pictures`, a file read as an array, and one prompt."""
        from .plugin_follow_run import read as masks
        prompt, name = prompts[0], self.new('followed', '')
        found = self._ask('follow', say=progress, source=str(pictures.filename), shape=[int(one) for one in pictures.shape[:3]], frame=int(prompt['frame']),
                          points=[[float(x), float(y), int(label)] for (x, y), label in zip(prompt['points'], prompt['labels'])], into=name)
        if not found:
            raise FileNotFoundError('the model that follows a chosen thing')
        try:
            for number, mask in masks(self.shared / name, *pictures.shape[1:3]):
                keep(number, mask)
        finally:
            (self.shared / name).unlink(missing_ok=True)

    def on_card(self, function, *args, **named):
        """context.on_card: `function`, one at the outermost level of the plugin's own files, with the graphics card, in a process of its own
        that has ended, with all it started, when this returns. What goes there and comes back is read by the plugin's two processes only."""
        found = sys.modules.get(getattr(function, '__module__', None))
        for part in str(getattr(function, '__qualname__', '')).split('.'):
            found = getattr(found, part, None)
        if found is not function:
            raise TypeError('context.on_card takes a function written at the outermost level of a file of the plugin, not a lambda or one made inside run')
        name = self.new('call', '')
        folder = self.shared / name
        folder.mkdir()
        (folder / 'ask').write_bytes(pickle.dumps((function, args, named)))
        try:
            self._ask('card', call=name)
            fine, value = pickle.loads((folder / 'answer').read_bytes())
        finally:
            for one in ('ask', 'answer'):
                (folder / one).unlink(missing_ok=True)
        if not fine:
            raise value
        return value


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)

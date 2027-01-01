"""Draw a video on from a state somebody else prepared: what each cell shows, which noise it has, where it may change.

A plugin gives the state as a file and never touches the model. The engine holds every cell outside `area` on the original
at each step (video_mask.Hold), draws the cells to `redraw`, and leaves the others in `area` as the state says.

``data`` for :func:`sampling`, on the grid of the latent [time, height, width] with channels last:
  original   the clip as it was encoded; every cell outside `area` ends as this
  signal     float32 (T, H, W, C): what the cells show at the start
  noise      float32 (T, H, W, C), or None for the sampler's own
  area       bool (T, H, W): where the result may differ from the original
  redraw     float32 (T, H, W) from 0 (as `signal`) to 1 (drawn by the model), or None for all of `area`
  start      how much noise the drawing starts from, above 0 to 1; the nearest step is taken
  words      [dict(rows=[...], strength=, area=bool (T, H, W) or None, until=)]: attention.py's part is in emphasis.py
  was        dict(prompt=, tags=, refined=): the words for what is there now; each step asks the model twice
  each       called after each step but the last with a :class:`Step`

Nothing here runs for a request without such a file.
"""
from contextlib import contextmanager
import math

import numpy as np

from .video_mask import Hold

NAMES = ('signal', 'noise', 'area', 'redraw')
WILD = 100.         # a latent and its noise stay within about 10
ERRORS = ('no_area', 'bad_state', 'bad_request', 'word_not_in_prompt', 'not_here', 'step_too_long', 'step_failed', 'step_lost')


class StateError(ValueError):
    """`code`: one of ERRORS; `about`: the word, the name or the line it is about."""

    def __init__(self, code, text, about=None):
        super().__init__(text)
        self.code, self.about = code, about


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def share(value, name):
    if not _finite(value) or not 0 <= value <= 1:
        raise StateError('bad_request', f'{name} is a share of noise from 0 to 1', name)
    return float(value)


def parse(value):
    """The request's plain part, checked: start, words, was, each. The arrays are checked by :func:`checked`."""
    if not isinstance(value, dict):
        raise StateError('bad_request', 'The state to draw from could not be read')
    unknown = set(value) - {'file', 'clip', 'first', 'count', 'start', 'words', 'was', 'each'}
    if unknown:
        raise StateError('bad_request', 'Unknown: ' + ', '.join(sorted(map(str, unknown))), sorted(map(str, unknown))[0])
    result = dict(start=share(value.get('start', 1.), 'start'))
    if not result['start']:
        raise StateError('bad_request', 'start must be above 0', 'start')
    words = value.get('words') or []
    if not isinstance(words, list):
        raise StateError('bad_request', 'words is a list', 'words')
    result['words'] = []
    for one in words:
        if not isinstance(one, dict) or set(one) - {'text', 'strength', 'area', 'until'}:
            raise StateError('bad_request', 'Each of words has text, strength, area and until only', 'words')
        text, strength = one.get('text'), one.get('strength')
        if not isinstance(text, str) or not text.strip():
            raise StateError('bad_request', 'Each of words names some words of the prompt', 'text')
        if not _finite(strength) or strength < 0:
            raise StateError('bad_request', 'strength is 0 or a positive number', 'strength')
        area = one.get('area')
        if area is not None and not isinstance(area, str):
            raise StateError('bad_request', 'The area of a word is an array of the state file', 'area')
        result['words'].append(dict(text=text, strength=float(strength), area=area, until=share(one.get('until', 0.), 'until')))
    was = value.get('was')
    if was is not None and (not isinstance(was, str) or not was.strip()):
        raise StateError('bad_request', 'was says in words what is there now', 'was')
    each = value.get('each', False)
    if not isinstance(each, bool):
        raise StateError('bad_request', 'each is true or false', 'each')
    return dict(result, was=was, each=each)


def checked(arrays, shape, names=()):
    """The arrays of a state file for a latent of `shape` (T, H, W, C): exactly these names, kinds and sizes, all finite."""
    cells = tuple(shape[:3])
    wanted = {'signal': (np.float32, tuple(shape)), 'noise': (np.float32, tuple(shape)), 'area': (np.bool_, cells),
              'redraw': (np.float32, cells), **{name: (np.bool_, cells) for name in names}}
    for name in ('signal', 'area', *names):
        if name not in arrays:
            raise StateError('bad_state', f'The state has no {name}', name)
    for name, value in arrays.items():
        if name not in wanted:
            raise StateError('bad_state', f'The state has an unknown array {name!r}', name)
        kind, size = wanted[name]
        value = np.asarray(value)
        if value.dtype != kind or value.shape != size:
            raise StateError('bad_state', f'{name} must be {np.dtype(kind).name} {size}, not {value.dtype.name} {value.shape}', name)
        if kind is np.float32 and not np.isfinite(value).all():
            raise StateError('bad_state', f'{name} has numbers that are not finite', name)
    if not arrays['area'].any():
        raise StateError('no_area', 'Nothing is selected')
    redraw = arrays.get('redraw')
    if redraw is not None and (redraw.min() < 0 or redraw.max() > 1):
        raise StateError('bad_state', 'redraw goes from 0 to 1', 'redraw')
    return arrays


def steps_of(steps, shift):
    """The clean share of every step of the pass, and 1 at its end."""
    from .step_grid import scheduler
    made = scheduler(shift)
    made.set_timesteps(steps)
    return [float(t) for t in made.timesteps] + [1.]


def first_step(start, times):
    """The step whose noise is nearest to `start`; of two as near, the one with more noise."""
    return min(range(len(times) - 1), key=lambda index: abs((1 - times[index]) - start))


class Step:
    """What `each` is given. Arrays are numpy on the grid of `signal`; changed in place or set anew, they are taken over."""

    def __init__(self, left, picture, noise, area):
        self.left, self.picture, self.noise, self.area = left, picture, noise, area


class StateHold(Hold):
    KEPT = ('more_picture', 'more_noise', 'moved', 'noise', 'entered', 'entered_rows')      # of a step, where it stops after it

    def __init__(self, transformer, data, seed, device, times, *, video_offset=0, audio_offset=0, ask=None):
        import torch
        self.patch = tuple(transformer.config.patch_size)
        self.times, self.seed, self.device = list(times), int(seed), device
        self.was, self.each, self.ask = data.get('was'), data.get('each'), ask
        if self.was is not None and (ask is None or data.get('redraw') is not None):
            raise StateError('bad_request', 'was and redraw do not go together', 'was')
        self.data = data
        self.area = np.asarray(data['area'], dtype=bool)
        redraw = data.get('redraw')
        self.want = np.ones(self.area.shape, np.float32) if redraw is None else np.asarray(redraw, dtype=np.float32)
        self.original = np.asarray(data['original'], dtype=np.float32)
        self.signal = np.asarray(data['signal'], dtype=np.float32)
        # Finite, and still too large for the model: what then goes wrong is the state's doing, not the card's.
        self.wild = max(float(np.abs(one).max()) for one in (self.signal, data.get('noise')) if one is not None) > WILD
        self.first = first_step(data.get('start', 1.), self.times)
        shown = self._shown()
        cells = self._cells()
        if not cells.any():
            raise StateError('no_area', 'Nothing is selected')
        video = self._latent(shown)
        super().__init__(transformer, dict(video=video, video_mask=cells, start_video=video, start_from=self._after(self.first),
                                           clear=data.get('clear')),
                         seed, device, video_offset=video_offset, audio_offset=audio_offset)
        if data.get('noise') is not None:
            self.noise = self._to_rows(data['noise'])
        self.weights = self._weights()
        # What the next step's rows get added: to the picture and to the noise in them.
        self.more_picture = self.more_noise = None
        # The tokens an author's function took into the area after a step, and what was kept there until then.
        self.entered = self.entered_rows = None
        self.moved = torch.zeros_like(self.video_rows) if self.was is not None else None
        self.asked = 0

    # ---- grids -------------------------------------------------------------------------------------
    def _latent(self, value):
        import torch
        return torch.from_numpy(np.ascontiguousarray(value)).permute(3, 0, 1, 2)[None].contiguous()

    def _to_rows(self, value):
        import torch
        from diffusers.modular_pipelines.minimax_h3.before_denoise import patchify_video_latents
        return patchify_video_latents(self._latent(value).to(device=self.device, dtype=torch.float32), self.patch)

    def _to_cells(self, rows):
        frames, height, width, channels = self.signal.shape
        t, h, w = self.patch
        value = rows.reshape(frames // t, height // h, width // w, channels, t, h, w).permute(0, 4, 1, 5, 2, 6, 3)
        return value.reshape(frames, height, width, channels).float().cpu().numpy()

    def _shown(self):
        return np.where(self.area[..., None], self.signal, self.original)

    def _share(self):
        return np.where(self.area, self.want, 0).astype(np.float32)

    def _cells(self):
        """Which tokens the model draws: those with any cell of it."""
        share, (_, h, w) = self._share(), self.patch
        frames, height, width = share.shape
        return share.reshape(frames, height // h, h, width // w, w).max(axis=(2, 4)) > 0

    def _weights(self):
        """The share of the model per value of a row, or None where every drawn token is wholly the model's."""
        import torch
        share = self._share()
        whole = np.repeat(np.repeat(self._cells(), self.patch[1], axis=1), self.patch[2], axis=2)
        if self.was is None and np.array_equal(share, whole.astype(np.float32)):
            return None
        return self._to_rows(np.broadcast_to(share[..., None], self.signal.shape))

    def _after(self, index):
        """A clean share just above that of step `index` and below the next one's."""
        return (self.times[index] + self.times[index + 1]) / 2

    # ---- one step ----------------------------------------------------------------------------------
    def index_of(self, t):
        t = float(t)
        return min(range(len(self.times) - 1), key=lambda index: abs(self.times[index] - t))

    def _drawn_noise(self, index):
        """The noise of one step for both questions: by the seed and the step, so a pass that goes on after a stop has the same."""
        import torch
        made = torch.Generator('cpu').manual_seed((self.seed * 1000003 + index * 131 + 77) % 2 ** 63)
        return torch.randn(self.video_rows.shape, generator=made, dtype=torch.float32).to(self.device)

    def before(self, model, args, kwargs):
        import torch
        video = kwargs['hidden_states'][0]
        window = slice(self.video_offset, self.video_offset + self.video_rows.shape[0])
        row_times = kwargs['timestep'][kwargs['timestep_indices']]
        t = self.now = float(row_times[kwargs['video_indices'][self.video_offset]])
        if self.was is not None:
            self.take_noise(kwargs)
            index = self.index_of(t)
            self.step_noise = self._drawn_noise(index)
            video[window] = t * self.video_rows + (1 - t) * self.step_noise + (self.moved if index >= self.first else 0)
            self.current = video
            return args, kwargs
        if self.entered is not None:
            # Shown clean until now, they have no noise of their own: they join at this step's, where the others are.
            video[window][self.entered] = self._noised(self.entered_rows, self.noise[self.entered], t, video.device)
            self.entered = self.entered_rows = None
        if self.more_picture is not None:
            self.take_noise(kwargs)
            video[window] += t * self.more_picture
            if self.more_noise is not None:
                video[window] += (1 - t) * self.more_noise
            self.more_picture = self.more_noise = None
        result = super().before(model, args, kwargs)
        if self.wild and not bool(torch.isfinite(video[window]).all()):
            raise StateError('bad_state', 'The state gives numbers the model cannot use')
        return result

    def after(self, model, args, kwargs, output):
        """Reads what the model answered; what it changes is written into the next step's rows, or by :meth:`finish`."""
        window = slice(self.video_offset, self.video_offset + self.video_rows.shape[0])
        t = self.now         # the step's own: what is kept may be marked as clean
        index = self.index_of(t)
        if index < self.first or not self.wild and self.weights is None and self.each is None and self.was is None:
            return
        left, after = 1 - t, 1 - self.times[index + 1]
        answer = output[0] if isinstance(output, (tuple, list)) else output.sample
        if self.wild and not bool(answer[0][window].isfinite().all()):
            raise StateError('bad_state', 'The state gives numbers the model cannot use')
        x = kwargs['hidden_states'][0][window].float()
        clean = x + left * answer[0][window].float()
        if self.clear and self.was is None:
            clean[self.keep] = self.video_rows[self.keep]
            x = x.clone()
            x[self.keep] = t * self.video_rows[self.keep] + left * self.noise[self.keep]
        last = index == len(self.times) - 2
        if self.was is not None:
            rows = t * self.video_rows + (1 - t) * self.step_noise
            before = rows + left * self.ask(kwargs, window, rows).float()
            self.asked += 1
            pull = clean - before
            if self.each is not None and not last:
                shown = self.video_rows + pull
                step = self._look(after, shown, self.step_noise)
                if not np.array_equal(step.noise, self._noise_shown):
                    raise StateError('bad_request', 'was draws its own noise at each step: a changed one goes without it', 'noise')
                pull = self._to_rows(step.picture) - self.video_rows
            self.moved += self.weights * (1 - after / left) * (pull - self.moved)
            return
        picture = clean
        if self.weights is not None:
            picture = self.weights * clean + (1 - self.weights) * self.video_rows
        if self.each is not None and not last:
            noise = (x - t * picture) / left
            kept = self.area.copy()
            step = self._look(after, picture, noise)
            changed = self._to_rows(step.picture)
            quiet = self._to_rows(step.noise) - self._to_rows(self._noise_shown)
            if bool(quiet.any()):
                self.more_noise = quiet
            # Only what was changed moves: a cell left alone keeps its bits.
            touched = changed != self._to_rows(self._picture_shown)
            picture = picture.clone()
            picture[touched] = changed[touched]
            if not np.array_equal(kept, self.area):
                keep, rows = self.keep, self.video_rows
                self._new_area()
                entered = keep & ~self.keep
                if self.clear and bool(entered.any()):
                    self.entered, self.entered_rows = entered, rows[entered]
        if picture is not clean:
            self.more_picture = picture - clean

    def _look(self, left, picture, noise):
        """Ask the author's function, and take over what it changed."""
        self._picture_shown, self._noise_shown = self._to_cells(picture), self._to_cells(noise)
        step = Step(left, self._picture_shown.copy(), self._noise_shown.copy(), self.area.copy())
        given = self.each(step)
        step = given if isinstance(given, Step) else step
        try:
            values = dict(signal=np.asarray(step.picture), noise=np.asarray(step.noise), area=np.asarray(step.area))
            checked(values, self.signal.shape)
        except StateError as error:
            raise StateError(error.code, 'After a step: ' + str(error), error.about) from None
        self.area = values['area'].copy()
        if self.was is not None:
            self.weights = self._weights()
        return step

    def _new_area(self):
        import torch
        shown = self._latent(self._shown())
        self.video = shown.to(device=self.device, dtype=torch.float32)
        self.video_rows = self._to_rows(self._shown())
        self.start_rows = self.video_rows
        self.redo_cells = self._cells()
        self.keep = torch.from_numpy(~self.redo_cells.reshape(-1)).to(self.device)
        self.weights = self._weights()

    # ---- the end, and going on after a stop --------------------------------------------------------
    def finish(self, video, audio):
        import torch
        rows = None
        if self.was is not None:
            rows = self.video_rows + self.moved
        elif self.more_picture is not None:
            from diffusers.modular_pipelines.minimax_h3.before_denoise import patchify_video_latents
            rows = patchify_video_latents(video.float(), self.patch) + self.more_picture
        if rows is not None:
            made = torch.from_numpy(self._to_cells(rows)).permute(3, 0, 1, 2)[None]
            video = made.to(device=video.device, dtype=video.dtype)
        self.data['area_made'] = self.area      # where the finished pictures may differ, as it ended
        self.data['started'] = self.first + 1, len(self.times) - 1       # the step it began with, of how many
        self.data['noise_made'] = None if self.noise is None else self._to_cells(self.noise)
        # Exactly the state's own where nothing of the model is wanted, cell by cell.
        drawn = torch.from_numpy(self._share() > 0).to(video.device)
        return torch.where(drawn[None, None], video, self.video.to(video.dtype)), audio

    def saved(self):
        """What a saved step needs beside the rows (step_resume), on the CPU."""
        import torch
        value = dict(area=torch.from_numpy(self.area.copy()), asked=self.asked)
        for name in self.KEPT:
            one = getattr(self, name)
            if one is not None:
                value[name] = one.detach().to('cpu', copy=True)
        return value

    def restore(self, value):
        self.area = value['area'].numpy().copy()
        self._new_area()
        self.asked = int(value['asked'])
        for name in self.KEPT:
            if name in value:
                setattr(self, name, value[name].to(self.device))


@contextmanager
def sampling(transformer, data, seed, device, times, *, video_offset=0, audio_offset=0, ask=None, emphasis=None):
    hold = StateHold(transformer, data, seed, device, times, video_offset=video_offset, audio_offset=audio_offset, ask=ask)
    if emphasis is not None:
        hold.emphasis = emphasis
    handles = [transformer.register_forward_pre_hook(hold.before, with_kwargs=True, prepend=True),
               transformer.register_forward_hook(hold.after, with_kwargs=True)]
    if emphasis is not None:
        handles.append(transformer.register_forward_pre_hook(emphasis.before, with_kwargs=True))
        handles.append(transformer.register_forward_hook(emphasis.after, prepend=True, always_call=True))
    try:
        yield hold
    finally:
        for handle in handles:
            handle.remove()
        if emphasis is not None:
            emphasis.stop()
        hold.current = None


# ---- the engine's side of one pass ---------------------------------------------------------------------

class Question:
    """The model asked once more in the same step, with the words for what is there now."""

    def __init__(self, transformer, was, canvas, policy=None):
        self.transformer, self.was, self.canvas, self.policy = transformer, was, canvas, policy
        self.made = None

    def _layout(self, kwargs):
        import torch
        from diffusers.modular_pipelines.minimax_h3.before_denoise import MiniMaxH3PrepareLayoutStep
        from diffusers.modular_pipelines.minimax_h3.modular_pipeline import (
            MINIMAX_H3_AUDIO_CHANNELS as channels, MINIMAX_H3_AUDIO_TAG as audio_tag, MINIMAX_H3_VIDEO_TAG as video_tag)
        device, canvas = kwargs['position_ids'].device, self.canvas
        ticks = kwargs['audio_hidden_states'].shape[1] // channels
        positions, tags, video, audio, text, held, _ = MiniMaxH3PrepareLayoutStep.build_packed_sequence(
            self.was['tags'], canvas['latent_frames'], canvas['height'] // 16, canvas['width'] // 16, ticks,
            tuple(self.transformer.config.patch_size), channels, audio_tag, video_tag, keyframe_anchors=())
        positions = positions.to(device, kwargs['position_ids'].dtype)
        return dict(position_ids=positions, token_tags=tags.to(device), video_indices=video.to(device),
                    audio_indices=audio.to(device), text_indices=text.to(device))

    def _hybrid(self, kwargs):
        from src.models.hybrid_transform import iter_hybrids, set_layout
        if next(iter_hybrids(self.transformer), None) is None:
            return None
        from src.models.sequence_layout import layout_from_indices
        canvas = self.canvas
        size = (canvas['height'] // 32, canvas['width'] // 32)
        return lambda one: set_layout(self.transformer, layout_from_indices(
            one['video_indices'], canvas['latent_frames'], size[0] * size[1], seq_len=one['position_ids'].shape[0],
            frame_size=size, text_indices=one['text_indices']))

    def __call__(self, kwargs, window, rows):
        import torch
        if self.made is None:
            self.made, self.laid = self._layout(kwargs), self._hybrid(kwargs)
        made, model = self.made, self.transformer
        times = torch.empty(len(made['position_ids']), dtype=kwargs['timestep_indices'].dtype, device=made['position_ids'].device)
        for name in ('text_indices', 'audio_indices', 'video_indices'):
            times[made[name]] = kwargs['timestep_indices'][kwargs[name][0]]
        refined, sparse = getattr(model, '_freevideo_refined_text', None), getattr(self.policy, 'sparse', None)
        prompt = self.was['prompt'].to(rows.device, kwargs['encoder_hidden_states'].dtype)
        try:
            if refined is not None:
                model._freevideo_refined_text = self.was['refined'].to(rows.device)
            if sparse is not None:
                sparse.active = False       # it was set up for the other question's rows
            if self.laid is not None:
                self.laid(made)
            # Not through the module's own call: what counts steps, and the step's table of times, stay on this step.
            video, _ = model.forward(**dict(kwargs, **made, hidden_states=rows[None], encoder_hidden_states=prompt[None],
                                            timestep_indices=times, return_dict=False))
        finally:
            if refined is not None:
                model._freevideo_refined_text = refined
            if self.laid is not None:
                self.laid(kwargs)
        return video[0]


def changes_steps(data):
    """Whether what the model sees differs from step to step by more than its own drawing: no step may be reused then."""
    return isinstance(data, dict) and 'signal' in data and (data.get('was') is not None or data.get('each') is not None)


def refine_words(engine, data):
    """The words of the second question through the text refiner, before its weights leave."""
    was = data.get('was') if isinstance(data, dict) and 'signal' in data else None
    if was is None:
        return
    import torch
    engine.refined_text_memo_capacity = max(engine.refined_text_memo_capacity, 4)
    engine._prepare_refined_text(was['prompt'].to(engine.device_backend.device, torch.bfloat16), release_weights=False)
    was['refined'] = next(reversed(engine.refined_text_memo.values()))


def engine_sampling(engine, data, seed, canvas):
    """`sampling` for one pass of this engine."""
    from .emphasis import Emphasis
    model, device = engine.transformer, engine.device_backend.device
    words = None
    if data.get('words'):
        cells = [None if one['area'] is None else tokens(one['area']) for one in data['words']]
        words = Emphasis(engine.attention, [dict(rows=one['rows'], strength=one['strength'], until=one['until'], cells=area)
                                            for one, area in zip(data['words'], cells)])
    ask = None if data.get('was') is None else Question(model, data['was'], canvas, engine.attention)
    return sampling(model, data, seed, device, steps_of(engine.steps, engine.shifts['video_shift']), ask=ask, emphasis=words)


def tokens(cells):
    """The smallest pieces the model draws that hold any of these cells."""
    frames, height, width = cells.shape
    return cells.reshape(frames, height // 2, 2, width // 2, 2).any(axis=(2, 4))


def identity(data):
    """What a saved step belongs to: the arrays by their content, and what was asked."""
    import hashlib
    import json
    digest = hashlib.sha256()
    for name in ('original', *NAMES):
        value = data.get(name)
        if value is not None:
            value = np.ascontiguousarray(value)
            digest.update((name + str(value.dtype) + str(value.shape)).encode())
            digest.update(value.tobytes())
    for one in data.get('words') or ():
        digest.update(json.dumps([one['rows'], one['strength'], one['until']]).encode())
        if one['area'] is not None:
            digest.update(np.packbits(one['area']).tobytes())
    was = data.get('was')
    digest.update(json.dumps([data.get('start', 1.), was is not None, data.get('each') is not None]).encode())
    if was is not None:
        digest.update(was['prompt'].float().cpu().numpy().tobytes())
    return digest.hexdigest()


# ---- the request ---------------------------------------------------------------------------------------

STATE_KEYS = {'file', 'sha256', 'start', 'words', 'was', 'each', 'mailbox', 'made'}


def region(value):
    """A region request (region_video.parse) whose area and start are a state file: {clip, first, count, state}."""
    import re
    from pathlib import Path
    from .region_video import span_of
    if set(value) - {'clip', 'first', 'count', 'sound', 'state', 'frame', 'remove', 'shapes', 'start'}:
        raise StateError('bad_request', 'The state to draw from has an unknown key')
    state = value['state']
    if not isinstance(state, dict) or set(state) - STATE_KEYS:
        raise StateError('bad_request', 'The state to draw from could not be read')
    given = state.get('file')
    if not isinstance(given, str) or not Path(given).is_absolute():
        raise StateError('bad_request', 'The state file must be given by its absolute path', 'file')
    if not isinstance(state.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', state['sha256']):
        raise StateError('bad_request', 'The state file must be named with its sha256', 'sha256')
    words = [{key: one[key] for key in one if key != 'rows'} if isinstance(one, dict) else one for one in state.get('words') or []]
    plain = parse(dict({key: state[key] for key in ('start', 'was', 'each') if key in state}, words=words))
    for one, asked in zip(plain['words'], state.get('words') or []):
        rows = asked.get('rows')
        if rows is not None:
            if not isinstance(rows, list) or not rows or any(type(row) is not int or row < 0 for row in rows):
                raise StateError('bad_request', 'The rows of a word are whole numbers', 'words')
            one['rows'] = rows
    made = state.get('made')
    if made is not None and (not isinstance(made, str) or not Path(made).is_absolute()):
        raise StateError('bad_request', 'What was made must be given by its absolute path', 'made')
    mailbox = state.get('mailbox')
    if plain['each'] and (not isinstance(mailbox, str) or not Path(mailbox).is_absolute()):
        raise StateError('bad_request', 'Looking at each step needs a folder to ask through', 'each')
    return dict(clip=value['clip'], frame=0, remove=False, shapes=[], start=0., **span_of(value),
                state=dict(plain, file=given, sha256=state['sha256'], **({'mailbox': mailbox} if plain['each'] else {}),
                           **({'made': made} if made is not None else {})))


def said(value, error):
    """Leaves what went wrong with a state beside what would have been made, for the program that asked: the reports of a run
    keep only its line."""
    import json
    from pathlib import Path
    made = value['state'].get('made') if isinstance(error, StateError) else None
    if made:
        about = error.about if isinstance(error.about, (str, int, float, dict, list)) else None
        try:
            Path(made).with_suffix('.error.json').write_text(json.dumps(dict(code=error.code, text=str(error), about=about)), encoding='utf-8')
        except OSError:
            pass            # the error itself still ends the run


def keep(value, latents, data):
    """Writes the state this pass ended in, which another pass can start from. `latents`: (1, C, T, H, W)."""
    from pathlib import Path
    from safetensors.numpy import save_file
    from . import shared_file
    made = value['state'].get('made')
    if made is None:
        return
    arrays = dict(signal=latents[0].permute(1, 2, 3, 0).float().contiguous().cpu().numpy(), area=data['area_made'])
    if data.get('noise_made') is not None:
        arrays['noise'] = data['noise_made']
    made = Path(made)
    save_file({name: np.ascontiguousarray(one) for name, one in arrays.items()}, str(made.with_suffix('.part')),
              metadata=dict(zip(('first', 'steps'), map(str, data['started']))))
    shared_file.replace(made.with_suffix('.part'), made)


def area_of(value, data):
    """Where the finished pictures may differ. A run that goes on after its drawing was done reads what that left."""
    if data.get('area_made') is not None:
        return data['area_made']
    from pathlib import Path
    from safetensors import safe_open
    made = value['state'].get('made')
    if made is not None and Path(made).is_file():
        with safe_open(made, framework='numpy') as arrays:
            return arrays.get_tensor('area')
    return data['area']


def with_rows(value, prompt, tokenizer=None):
    """The request with the place of each word in the prompt that is encoded; a word it does not say stops here."""
    from .emphasis import rows_of
    state = value['state']
    words = []
    for one in state['words']:
        rows = rows_of(prompt, one['text'], tokenizer)
        if not rows:
            raise StateError('word_not_in_prompt', f'The prompt does not say {one["text"]!r}', one['text'])
        words.append(dict(one, rows=rows))
    return dict(value, state=dict(state, words=words))


def load(value, latent, conditioning):
    """What `sampling` takes, from a checked request and the clip's own latent (1, C, T, H, W)."""
    import hashlib
    import torch
    from pathlib import Path
    from safetensors.numpy import load as arrays_of
    state = value['state']
    original = latent[0].permute(1, 2, 3, 0).float().contiguous().cpu().numpy()
    names = sorted({one['area'] for one in state['words'] if one['area'] is not None})
    shape = original.shape
    size = int(np.prod(shape))
    allowed = 8 * size + (5 + len(names)) * (size // shape[3]) + 2 ** 16
    path = Path(state['file'])
    try:
        found = path.stat().st_size
        raw = path.read_bytes() if found <= allowed else b''
    except OSError as error:
        raise StateError('bad_state', 'The state file could not be read') from error
    # The very bytes that were named are the ones that are checked and used.
    if not raw or hashlib.sha256(raw).hexdigest() != state['sha256']:
        raise StateError('bad_state', 'The state file is not the one that was named')
    try:
        arrays = arrays_of(raw)
    except Exception as error:
        raise StateError('bad_state', 'The state file could not be read') from error
    arrays = checked(arrays, shape, names)
    data = dict(original=original, start=state['start'], clear=state['was'] is None, **{name: arrays.get(name) for name in NAMES})
    data['words'] = [dict(one, area=None if one['area'] is None else arrays[one['area']]) for one in state['words']]
    if state['was'] is not None:
        second = torch.load(conditioning, map_location='cpu', weights_only=True).get('second')
        if second is None:
            raise StateError('not_here', 'The words for what is there now were not encoded', 'was')
        data['was'] = dict(prompt=second['prompt_embeds'], tags=second['text_token_tags'])
    if state['each']:
        data['each'] = Mailbox(state['mailbox'], shape)
    return data


class Mailbox:
    """Asks the author's function after a step, through a folder: `ask-<n>.safetensors` here, `answer-<n>.safetensors` with
    what was changed, or `answer-<n>.json` {"error": code, "about": line} back. <n> is the noise left, in millionths.

    An answer stays: a pass that starts over takes the one it was given, and does not ask twice.
    """
    LIMIT = 60.

    def __init__(self, folder, shape, *, limit=None, clock=None, sleep=None):
        import time
        from pathlib import Path
        self.folder, self.shape = Path(folder), tuple(shape)
        self.limit = self.LIMIT if limit is None else limit
        self.clock, self.sleep = clock or time.monotonic, sleep or time.sleep

    def __call__(self, step):
        import os
        from safetensors.numpy import save_file
        name = '%07d' % round(step.left * 1e6)
        answer, error = self.folder / f'answer-{name}.safetensors', self.folder / f'answer-{name}.json'
        if not answer.is_file() and not error.is_file():
            asked = self.folder / f'ask-{name}.safetensors'
            part = asked.with_suffix('.part')
            save_file(dict(picture=np.ascontiguousarray(step.picture), noise=np.ascontiguousarray(step.noise),
                           area=np.ascontiguousarray(step.area)), str(part), metadata={'left': repr(step.left)})
            os.replace(part, asked)
            until = self.clock() + self.limit
            while not answer.is_file() and not error.is_file():
                if (self.folder / 'closed').exists():
                    raise StateError('step_lost', 'The program that looks at each step has gone')
                if self.clock() > until:
                    raise StateError('step_too_long', 'Looking at a step took longer than %d seconds' % self.limit)
                self.sleep(.01)
        return self._read(step, answer, error)

    def _read(self, step, answer, error):
        import json
        from safetensors.numpy import load as arrays_of
        if error.is_file():
            try:
                said = json.loads(error.read_text(encoding='utf-8')[:65536])
                about = str(said.get('about') or '')[:400]
            except (OSError, ValueError, AttributeError):
                about = ''
            raise StateError('step_failed', 'Looking at a step ended in an error' + (': ' + about if about else ''), about)
        size = int(np.prod(self.shape))
        try:
            if answer.stat().st_size > 8 * size + size // self.shape[3] + 2 ** 16:
                raise ValueError('too large')
            arrays = arrays_of(answer.read_bytes())
        except Exception as cause:
            raise StateError('bad_state', 'What came back after a step could not be read') from cause
        if set(arrays) - {'picture', 'noise', 'area'}:
            raise StateError('bad_state', 'What came back after a step has an unknown array')
        for name, value in arrays.items():
            setattr(step, name, value)
        return step


# ---- opening a clip, and the finished pictures ----------------------------------------------------------

def opened(value, canvas, base, seed, destination, *, device='cuda'):
    """Encode a clip as a state file: its signal, and the noise the sampler would give this seed. Returns the grid."""
    import torch
    from pathlib import Path
    from safetensors.numpy import save_file
    from . import redo_audio, region_video, shared_file
    clip = region_video.read(value, canvas)
    latent = redo_audio.encode([clip['pictures']], base, device=device)[0]
    signal = latent[0].permute(1, 2, 3, 0).float().contiguous().cpu().numpy()
    noise = torch.randn(latent.shape, generator=torch.Generator(device).manual_seed(seed), device=device, dtype=torch.float32)
    noise = noise[0].permute(1, 2, 3, 0).contiguous().cpu().numpy()
    destination = Path(destination)
    part = destination.with_suffix('.part')
    save_file(dict(signal=signal, noise=noise), str(part))
    shared_file.replace(part, destination)
    return grid(signal.shape, clip['frames'], clip['pictures'].shape[0])


def grid(shape, count, drawn):
    """What a node is told about a state of `shape` that shows `count` pictures of the `drawn` ones."""
    frames, height, width, channels = shape
    return dict(frames=count, height=height * 16, width=width * 16, cell=16, block=32, channels=channels,
                time=[min(frames - 1, index * frames // drawn) for index in range(count)])


FEATHER = 12        # pixels inside the edge of the area over which the drawing comes in


def alphas(area, frames):
    """How much of the drawing each picture shows, by picture: 0 outside `area`, up to 1 inside it."""
    count, last = area.shape[0], (None, None)
    for index in range(frames):
        now = min(count - 1, index * count // frames)
        # A picture beside a border between two cells of time shows both.
        if last[0] != now:
            last = (now, _soft(np.repeat(np.repeat(area[now], 16, axis=0), 16, axis=1)))
        yield last[1]


def put_back(drawn, value, clip, area, output):
    """The whole film as it was, with what was drawn inside `area` over its part: its own size, frame rate, length and sound.
    `drawn`: the decoded sample (an MP4 at 24 fps); `clip`: the part as read (region_video.read)."""
    import av
    from fractions import Fraction
    from PIL import Image
    from pathlib import Path
    from . import picture_size, shared_file, video_colour, video_threads
    from .continuation_tail import _picture
    from .image_gen.region_edit import composite
    from .plugin_upright import sound_into
    from .region_video import _pictures
    output = Path(output)
    temporary = output.with_name(output.stem + '.part.mp4')
    first, count, rate = value.get('first', 0), clip['frames'], clip['source']['fps']
    size = clip['source']['width'] // 2 * 2, clip['source']['height'] // 2 * 2
    made, softness, held = _pictures(drawn), alphas(area, clip['pictures'].shape[0]), (None, None, None)
    written = changed = 0
    try:
        with av.open(value['clip']) as reader, \
                av.open(str(temporary), 'w', format='mp4', options={'movflags': 'use_metadata_tags+faststart'}) as writer:
            shown, pixel = reader.streams.video[0], reader.streams.video[0].sample_aspect_ratio
            stream = video_colour.written(writer.add_stream('libx264', rate=shown.average_rate or Fraction(rate).limit_denominator(1001)))
            stream.width, stream.height, stream.pix_fmt = *size, 'yuv420p'
            stream.time_base = stream.codec_context.time_base = shown.time_base
            stream.options = {'crf': '16'}
            video_threads.pin(stream)      # after the options: it adds to them
            sound = reader.streams.audio[0] if reader.streams.audio else None
            write_sound = sound_into(writer, sound)
            number = -1
            for packet in reader.demux(*(one for one in (shown, sound) if one is not None)):
                if packet.stream.type == 'audio':
                    write_sound(packet)
                    continue
                for frame in packet.decode():
                    number += 1
                    video_colour.told(reader, frame)
                    picture, index = _picture(frame, pixel), round(number * 24 / rate) - first
                    if picture.size != size:
                        picture = picture.crop((0, 0, *size))
                    if 0 <= index < count:
                        while held[0] is None or held[0] < index:
                            held = 0 if held[0] is None else held[0] + 1, next(made, None), next(softness)
                            if held[1] is None:
                                raise ValueError('The drawn part is shorter than the original')
                        alpha = held[2]
                        if alpha.any():
                            if alpha.shape != (size[1], size[0]):
                                # Nothing beyond the area's own edge, whatever the resizing does to it.
                                inside = np.asarray(Image.fromarray(alpha > 0).resize(size, Image.Resampling.NEAREST))
                                alpha = np.where(inside, np.asarray(picture_size.resize(Image.fromarray(alpha), size, Image.Resampling.BILINEAR)), 0)
                            drawing = held[1] if held[1].size == size else picture_size.resize(held[1], size, Image.Resampling.LANCZOS)
                            picture = composite(picture, drawing, np.clip(alpha, 0, 1).astype(np.float32))
                            changed += 1
                    fresh = av.VideoFrame.from_image(picture)
                    fresh.pts, fresh.time_base = frame.pts, shown.time_base
                    if fresh.pts is None:
                        fresh.pts = round(number / rate / shown.time_base)
                    for one in stream.encode(fresh):
                        writer.mux(one)
                    written += 1
            for one in stream.encode(None):
                writer.mux(one)
            sounds = bool(writer.streams.audio)
        shared_file.replace(temporary, output)
    finally:
        made.close()
        temporary.unlink(missing_ok=True)
    return dict(frames=written, changed_frames=changed, sound_kept=sounds)


def _soft(selected):
    height, width = selected.shape
    inside = np.pad(selected, 1, mode='edge')
    total = inside[1:-1, 1:-1].astype(np.float32)
    for _ in range(FEATHER):
        less = inside.copy()
        less[1:] &= inside[:-1]
        less[:-1] &= inside[1:]
        less[:, 1:] &= inside[:, :-1]
        less[:, :-1] &= inside[:, 1:]
        inside = np.pad(less[1:-1, 1:-1], 1, mode='edge')
        total += inside[1:-1, 1:-1]
    return total / (FEATHER + 1)

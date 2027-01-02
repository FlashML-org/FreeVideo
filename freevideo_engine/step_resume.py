"""Resume a native first pass from its last completed sampling step.

A sampling pass that Metal or the unified-memory allocator stops is attempted
again in a fresh process. Without a saved state that attempt repeats every
completed step, which on a slow Mac is most of the lost time. This module saves
the generated video and audio rows after every step of the plain first pass and
lets the retry continue from them.

The vendored sampler is not changed. It is bound to the engine's scheduler, so
a resumed scheduler iterates only the remaining steps on the original sigma grid
(the step index comes from the begin index), the scheduler's observer keeps the
rows each update returns, and a one-shot forward hook writes the saved rows into
the sampler's input tensors before the first resumed forward. That first update
then verifies that the saved rows are what the sampler stepped from; if the
sampler no longer shares those tensors the pass stops with `ResumeRejected` and
the controller starts the pass over.

The text-to-video pass, and the one from a first and/or last picture (its
keyframe rows come first and are pinned, so only the generated rows are saved
and written back after them), are resumable, with the model-level step cache or none
(that cache's state is saved with each step and put back before the first
continued one), and as the continuation of an earlier part. A continuation's
prefix hook writes the known frames, and the earlier part's sound at this step's
noise, into the sampler's input before every forward; the saved rows are kept
as the next step starts from them (the frames restored), the injection runs
before that hook, and only the video rows are checked against the sampler's
input. A continuation that keeps its own original sound runs the reference
sampler: the reference rows (its pictures) come before the generated ones and
are never stepped, and the sound is written in clean before every step and never
stepped either, so only the generated video rows are saved (`fixed_audio`).
A pass with reference pictures, videos or voices saves and restores the generated rows alone in the same way; a
reference that leaves early has left again before the first continued step. The fastest mode's pass is saved too: its
pixel head reads the last step only. A pass that redraws a region puts its kept tokens back on the original's noised path
before every forward, from the sampler's starting noise: that noise is taken before the saved rows are written in, and
the held clip and selection are part of what a saved step belongs to.
"""
import os
from functools import partial
from pathlib import Path
import threading
import time

from . import shared_file

VERSION = 1


class ResumeRejected(RuntimeError):
    """The saved step could not be applied; the pass must start from step one."""


class StepState:
    """Saves the rows after each step, and applies a matching saved step once."""

    def __init__(self, path, identity, steps, grouping=None):
        self.path, self.identity, self.steps = Path(path), identity, steps
        # How this pass groups its work, and whether any step before was made in other groups (decode_resume.step_identity).
        self.grouping, self.mixed = grouping, False
        self._made = None       # which rows the scheduler made last is for
        self.saved = self.resume = None
        self.start = 0
        self.previous_seconds = []
        self.finished = 0
        self.written = 0        # the step the file on disk goes on after
        self._rows = {}
        self._hook = None
        self._verified = set()
        self.failed = None
        # A step cache whose state goes with every saved step; `with_cache` is (kind, threshold, steps) of the
        # pass's cache or None, set before loading: a saved step continues only a pass with the same cache.
        self.cache, self.with_cache = None, None
        # A continuation's prefix (continuation.Prefix) when the pass continues an earlier part.
        self.prefix = None
        # The held clip (video_mask.Hold) when the pass redraws a region of it.
        self.hold = None
        # The pass's sound is fixed (written in, never stepped): only the video rows are saved and put back.
        # Set before loading: a saved step continues only a pass of the same kind.
        self.fixed_audio = False
        # The file is written beside the next steps: only the copy to the CPU holds the sampler up. One write at a
        # time, so the file on disk is the last step written whole; a stop during a write keeps the one before.
        # A step that finishes while the disk is still busy waits here, and a newer one takes its place.
        self._writer, self._next = None, None
        self._turn = threading.Lock()
        self.save_seconds = []   # how long the sampler waited for each save

    def load(self):
        """The saved state when it belongs to this pass, else None."""
        import torch
        try:
            saved = torch.load(self.path, map_location='cpu', weights_only=True)
        except Exception:
            # A missing, truncated or foreign file is just no saved step.
            return None
        if not isinstance(saved, dict):
            return None
        cache = saved.get('step_cache')
        if (None if cache is None else (cache.get('kind'), cache.get('threshold'), cache.get('steps'))
                if isinstance(cache, dict) else False) != self.with_cache:
            return None
        identity, grouping = saved.get('identity'), saved.get('grouping')
        if 'grouping' not in saved:
            from .decode_resume import split_identity
            identity, grouping = split_identity(identity)
        done = saved.get('completed')
        if (saved.get('fixed_audio', False) is not self.fixed_audio or saved.get('version') != VERSION
                or identity != self.identity
                or saved.get('steps') != self.steps or type(done) is not int
                or not 0 < done < self.steps or len(saved.get('step_seconds', ())) != done
                or not all(isinstance(saved.get(key), torch.Tensor) and bool(saved[key].isfinite().all())
                           for key in self._kinds())):
            return None
        self.resume, self.start = saved, done
        self.mixed = saved.get('mixed') is True or grouping != self.grouping
        self.previous_seconds = [float(seconds) for seconds in saved['step_seconds']]
        self.finished = self.written = done
        return saved

    def scheduler(self, shift=12., **options):
        """The engine scheduler for the sampler: resumed, and observed."""
        from .step_grid import scheduler
        # The samplers make the one of the video first, then that of the sound. Their time shifts do not tell which is which:
        # an acceleration LoRA brings its own.
        kind = 'audio' if self._made == 'video' else 'video'
        self._made = kind
        return scheduler(shift, start=self.start, observer=partial(self._observe, kind), **options)

    def _observe(self, kind, scheduler, sample, updated):
        if self.resume is not None and kind not in self._verified and not (self.prefix is not None and kind == 'audio'):
            import torch
            # `sample` is the sampler's own tensor, overwritten right after this
            # update; compare it now, before the sampler stores the result.
            # A redrawn region's kept tokens were put back since: then it is the model's input, those included.
            expected = (self.hold.current[-sample.shape[0]:].detach().cpu() if self.hold is not None and kind == 'video'
                        else self.resume[kind])
            if not torch.equal(sample.detach().cpu(), expected):
                raise ResumeRejected('The saved ' + kind + ' rows were not the sampler input')
            self._verified.add(kind)
        self._rows[kind] = updated

    def attach(self, model, device):
        """Write the saved rows into the first forward's inputs; no-op without a saved step."""
        if self.resume is None:
            return
        def inject(module, args, kwargs):
            self._hook.remove()
            if self.hold is not None:
                self.hold.take_noise(kwargs)
                if self.resume.get('hold') is not None:
                    self.hold.restore(self.resume['hold'])
            for name, key in (('hidden_states', 'video'), ('audio_hidden_states', 'audio')):
                if key not in self._kinds():
                    continue
                target, rows = kwargs[name][0], self.resume[key]
                # Keyframe rows (a first or last picture) come first and are never stepped: the saved rows are the
                # generated ones after them.
                if tuple(target.shape[1:]) != tuple(rows.shape[1:]) or target.shape[0] < rows.shape[0]:
                    raise ResumeRejected('The saved rows do not fit the sampler input')
                target[target.shape[0] - rows.shape[0]:].copy_(rows.to(device=target.device, dtype=target.dtype))
        # Before the hook of a continuation's prefix or a held clip, which then writes its rows as it does every step.
        self._hook = model.register_forward_pre_hook(inject, with_kwargs=True,
                                                     prepend=self.prefix is not None or self.hold is not None)

    def restore_cache(self, device):
        """Put the saved step cache state into this pass's cache; no-op without a saved step."""
        if self.resume is not None and self.cache is not None:
            from .step_cache import restore
            try:
                restore(self.cache, self.resume['step_cache'], device)
            except (KeyError, ValueError, TypeError) as error:
                raise ResumeRejected(str(error)) from None

    def detach(self):
        if self._hook is not None:
            self._hook.remove()
            self._hook = None
        self._wait()

    def _wait(self):
        writer = self._writer
        if writer is not None:
            writer.join()

    def _write_all(self):
        while True:
            with self._turn:
                value, self._next = self._next, None
                if value is None or self.failed:
                    self._writer = None
                    return
            self._write(value)

    def _write(self, value):
        temporary = self.path.with_name(self.path.name + '.partial')
        try:
            import torch
            torch.save(value, temporary)
            shared_file.replace(temporary, self.path)
            self.written = value['completed']
        except Exception as error:
            # Saving is an optimization: without it a retry starts over. A failed
            # write is an OSError from the rename but a RuntimeError from torch.save.
            self.failed = str(error) or type(error).__name__
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def completed(self, seconds):
        """A step finished: keep its rows so a retry can continue after it."""
        import torch
        self.finished += 1
        self.previous_seconds.append(float(seconds))
        if self.failed or self.finished >= self.steps or set(self._rows) != set(self._kinds()):
            return
        tick = time.perf_counter()
        try:
            # Copies now: the sampler updates its tensors in place during the next step.
            extra = {}
            if self.cache is not None:
                from .step_cache import snapshot
                extra['step_cache'] = snapshot(self.cache)
            if hasattr(self.hold, 'saved'):
                extra['hold'] = self.hold.saved()       # what a state somebody else made has become (video_state)
            video = self._rows['video'].detach().to('cpu', copy=True)
            if self.prefix is not None:
                # As the next step starts: the step callback puts the known frames back after each update.
                # The saved rows are the generated ones, which begin with those frames whatever references came before.
                video[:self.prefix.video_rows.shape[0]] = self.prefix.video_rows.to('cpu')
            if self.fixed_audio:
                extra['fixed_audio'] = True
            else:
                extra['audio'] = self._rows['audio'].detach().to('cpu', copy=True)
            value = dict(version=VERSION, identity=self.identity, steps=self.steps, completed=self.finished,
                         step_seconds=list(self.previous_seconds), video=video, grouping=self.grouping,
                         mixed=self.mixed, **extra)
        except Exception as error:
            self.failed = str(error) or type(error).__name__
            self._rows = {}
            return
        self._rows = {}
        with self._turn:
            self._next = value
            if self._writer is None:
                self._writer = threading.Thread(target=self._write_all, name='step-save', daemon=True)
                self._writer.start()
        self.save_seconds.append(time.perf_counter() - tick)

    def _kinds(self):
        return ('video',) if self.fixed_audio else ('video', 'audio')

    def clear(self):
        self._wait()
        for path in (self.path, self.path.with_name(self.path.name + '.partial')):
            path.unlink(missing_ok=True)


def step_path(artifacts):
    return Path(artifacts) / 'first-pass-step.pt'


def steps_kept(metrics, state=None):
    """After how many steps of its video another try goes on, by what this one wrote down: all, the first pass and some of the second's, or some of the first."""
    from .two_pass import steps
    plan = metrics.get('sampling_plan')
    if metrics.get('sampling_checkpoint_complete') is True or metrics.get('sampling_reused') is True:
        return steps(plan)
    if metrics.get('refine_checkpoint_complete') is True or metrics.get('first_pass_reused') is True:
        return plan['base_steps'] + max(metrics.get('refine_steps_saved') or 0, (metrics.get('refine_resume') or {}).get('steps_reused') or 0)
    return state.written if state is not None else 0


def discard(artifacts):
    """Remove a pass's saved step; a new pass must never meet an older one's."""
    path = step_path(artifacts)
    for stale in (path, path.with_name(path.name + '.partial')):
        stale.unlink(missing_ok=True)

"""A step cache that a plugin brought, in the place of the engine's own (step_cache): its file decides which steps of a pass take
what an earlier one left. A video is never lost to it: where it fails, the step is computed and it is not asked again in this video.

The plugin's file has one class:

    class StepCache:
        def __init__(self, steps): ...                       # a pass begins; the second pass of a video has one of its own
        def skip(self, video, audio, step): ...              # (video, audio) for this step, or None: the model computes it
        def record(self, video, audio, video_out, audio_out, step): ...     # what the model made of a step that was computed
        def drop(self): ...                                  # optional: let go of what it holds on the card; it may be asked again after

`video` and `audio` are the rows of the latents and of what the model makes of them, a row for each patch. `step` says `index`, `steps`,
`noise` (how much is left in the video and in the audio, 1 to 0) and `new` (where another video goes on: the rows that are made now, of the
video and of the audio; else None). What is handed over are copies: nothing the plugin does to them reaches the video.
"""
from types import SimpleNamespace

from .plugin_in_pass import Guarded, Refused

GUARD = 1       # the reports of this rule carry it


class PluginCache(Guarded):
    """The engine's side of it, with what the model and the runtime ask of a step cache."""
    what, block_level, threshold = 'step cache', False, None

    def __init__(self, maker, steps, *, name, offloader=None, disabled_reason=None):
        self.offloader, self.hits, self.made = offloader, [], None
        super().__init__(maker, steps, name, disabled_reason)

    def begin(self, video_indices, audio_indices):
        self.step += 1

    def _step(self, sigmas):
        return SimpleNamespace(index=self.step, steps=self.steps, noise=tuple(sigmas), new=self.made)

    def skip_forward(self, video_in, audio_in, sigmas):
        import torch

        def ask():
            made = self.plugin.skip(video_in.clone(), audio_in.clone(), self._step(sigmas))
            if made is None:
                return None
            if not isinstance(made, (tuple, list)) or len(made) != 2 or not all(type(rows) is torch.Tensor for rows in made):       # a kind of its own would go on running its code
                raise Refused('skip() gives back (video, audio) or None')
            taken = []
            for name, rows, given in zip(('video', 'audio'), made, (video_in, audio_in)):
                if rows.shape != given.shape or rows.device != given.device or not rows.is_floating_point():
                    raise Refused('the %s of a skipped step is %s %s on %s, not %s on %s' % (
                        name, rows.dtype, tuple(rows.shape), rows.device, tuple(given.shape), given.device))
                # Its own again: what it keeps of them may change before the sampler has read them.
                taken.append(rows.detach().to(given.dtype, copy=True))
                if not bool(torch.isfinite(taken[-1]).all()):
                    raise Refused('the %s of a skipped step has values that are no numbers in %s' % (name, given.dtype))
            return tuple(taken)
        made = self._guarded(ask)
        if made is not None:
            self.hits.append(self.step)
        return made

    def record_forward(self, video_in, audio_in, sigmas, video_out, audio_out):
        self._guarded(lambda: self.plugin.record(*(rows.clone() for rows in (video_in, audio_in, video_out, audio_out)), self._step(sigmas)))

    def saved(self):
        """What a pass that goes on after a completed step needs of it: no more than which steps were reused."""
        return dict(kind=self.kind, steps=self.steps, step=self.step, hits=list(self.hits))

    def restore(self, value):
        """The plugin has seen nothing of the steps before: the rest of the pass is computed in full, which costs time and no quality."""
        if not isinstance(value, dict) or (value.get('kind'), value.get('steps')) != (self.kind, self.steps):
            raise ValueError('The saved step cache belongs to another pass')
        self.step, self.hits = value['step'], list(value['hits'])
        self.drop()
        self.plugin, self.disabled_reason = None, 'resumed'
        if self.call is not None:
            self.call.close()

    def stats(self):
        return dict(kind=self.kind, threshold=None, steps=self.steps, cached_steps=list(self.hits),
                    cached_share=round(len(self.hits) / self.steps, 3) if self.steps else 0., full_forwards=self.steps - len(self.hits),
                    decisions=[], source='plugin', disabled_reason=self.disabled_reason, guard=GUARD,
                    **({'fault': self.fault} if self.fault else {}))


def begin(name, steps, **more):
    """The cache of a pass from the name of a plugin's file. A file that cannot be had or read is a plugin that failed: the video is made."""
    from .plugin_code import load
    return PluginCache(lambda: load(name), steps, name=name, **more)

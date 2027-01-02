"""A step rule that a plugin brought: how a pass goes from one noise level to the next, in the place of the straight step (step_grid).
The levels stay those that were asked for. A video is never lost to it: where it fails, the rest of the pass is made with straight steps
from the last good rows.

The plugin's file has one class:

    class StepRule:
        def __init__(self, steps): ...                       # a pass begins; the second pass of a video has one of its own
        def step(self, which, rows, clean, step): ...        # the rows at the next level, in the shape and kind of `rows`
        def drop(self): ...                                  # optional: let go of what it holds on the card; it may be asked again after

`which` is 'video' or 'audio': each is asked in every step, the video first. `rows` are the latents now, a row for each patch; `clean` is the
finished film the model sees in them. `step` says `index`, `steps`, `noise` (the level of `rows`), `next` (the level to reach), `random()` (new
noise in the shape of `rows`, the same each time the video is made) and `straight` (what the straight step gives, as good as a rule without
a past). The last step goes to `clean` and is not asked. A video that goes on after a stop begins with a rule that has seen nothing of the
steps before. What is handed over are copies: nothing the plugin does to them reaches the video.
"""
from contextlib import contextmanager
from types import SimpleNamespace

from .plugin_in_pass import Guarded, Refused

GUARD = 1       # the reports of this rule carry it
AUDIO_ROW = 32  # the width of a row of sound; those of the picture are wider


class PluginRule(Guarded):
    what = 'step rule'

    def __init__(self, maker, steps, *, name, seed=0):
        self.seed, self.made = seed, [0, 0]       # steps of the video and of the audio that are the rule's
        super().__init__(maker, steps, name)

    def _random(self, rows, index):
        """Drawn by the seed, the step, the kind of rows and how often it was asked in this step, not by a running generator."""
        import torch
        asked = []

        def draw():
            asked.append(None)
            start = (int(self.seed) * 1000003 + index * 131 + rows.shape[-1] + len(asked) * 7368787) % 2 ** 63
            return torch.randn(rows.shape, generator=torch.Generator(rows.device).manual_seed(start), device=rows.device, dtype=torch.float32)
        return draw

    def next(self, index, rows, clean, noise, level, straight):
        """The rows at `level`: the rule's, or `straight` once it has failed."""
        import torch
        audio = rows.shape[-1] == AUDIO_ROW
        self.step = index

        def ask():
            said = SimpleNamespace(index=index, steps=self.steps, noise=noise, next=level, random=self._random(rows, index), straight=straight.clone())
            made = self.plugin.step('audio' if audio else 'video', rows.clone(), clean.clone(), said)
            if type(made) is not torch.Tensor:       # a kind of its own would go on running its code
                raise Refused('step() gives back the rows at the next level')
            if made.shape != rows.shape or made.device != rows.device or not made.is_floating_point():
                raise Refused('the rows of a step are %s %s on %s, not %s on %s' % (made.dtype, tuple(made.shape), made.device, tuple(rows.shape), rows.device))
            taken = made.detach().to(straight.dtype, copy=True)      # its own again: what the plugin keeps of them may change
            if not bool(torch.isfinite(taken).all()):
                raise Refused('the rows of a step have values that are no numbers in %s' % straight.dtype)
            return taken
        made = self._guarded(ask)
        if made is None:
            return straight
        self.made[audio] += 1
        return made

    def stats(self):
        return dict(kind=self.kind, steps=self.steps, made=dict(video=self.made[0], audio=self.made[1]), guard=GUARD,
                    **({'fault': self.fault} if self.fault else {}))


def begin(name, steps, seed):
    """The rule of a pass from the name of a plugin's file. A file that cannot be had or read is a plugin that failed: the video is made."""
    from .plugin_code import load
    return PluginRule(lambda: load(name, 'StepRule'), steps, name=name, seed=seed)


@contextmanager
def sampling(name, steps, seed):
    """A pass whose steps are that rule's. Whether it went well is kept for the next video, unless the pass was stopped."""
    from .step_grid import ruled
    rule = begin(name, steps, seed)
    try:
        with ruled(rule):
            yield rule
    except BaseException:
        if rule.call is not None:
            rule.call.close()
        raise
    rule.ended()

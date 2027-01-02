"""The H3 step grid, computed the same way on every CPU.

The scheduler builds linspace(1, 0, steps + 1) in float32. PyTorch computes the
first half of a linspace as start + step * i, and whether that multiply and add
are fused depends on the CPU kernel it dispatches to and on the compiler that
built it. The two results differ by one float32 unit at some points: at 20
steps point 9 is 0.55000001 fused and 0.54999995 unfused, and the audio
timestep of step 10 is then 0.21428561 fused and 0.21428573 unfused. Published
sampling tables are selected by their exact timesteps, so on a machine that
does not fuse, the tables for 9, 13, 15, 17, 18, 20, 21, 23, 24 and 26 to 30
steps never matched: the request downloaded the 26 GB of original projections
and recomputed them.

Every schedule the engine builds therefore takes its grid from here. The
values are the fused ones, which the published tables were made with.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache

# Unshifted points of a schedule that is not the uniform grid (fast_tier.RAW_GRID).
_RAW_GRID = ContextVar('freevideo_raw_grid', default=None)
# The seed of a request whose steps draw new noise (renoising).
_RENOISE = ContextVar('freevideo_renoise', default=None)
# What a plugin brought to go from one level to the next (step_rule_plugin).
_RULE = ContextVar('freevideo_step_rule', default=None)


@contextmanager
def using(points):
    """Sample on these unshifted points; None keeps the uniform grid."""
    token = _RAW_GRID.set(points)
    try:
        yield
    finally:
        _RAW_GRID.reset(token)


@contextmanager
def renoising(seed):
    """Each step goes to the finished picture the model sees and puts new noise on it, in place of one step along the
    model's direction: how a LoRA distilled on such steps (DMD, LCM) has to be sampled. None: the ordinary steps."""
    token = _RENOISE.set(seed)
    try:
        yield
    finally:
        _RENOISE.reset(token)


@contextmanager
def ruled(rule):
    """Each step but the last goes where this rule says; None: the straight steps."""
    token = _RULE.set(rule)
    try:
        yield
    finally:
        _RULE.reset(token)


def points(value, steps=None):
    """The unshifted noise levels a LoRA was distilled at, from 1 down to 0, one more than there are steps. None: evenly spaced."""
    if value is None:
        return None
    if (not isinstance(value, (list, tuple)) or len(value) < 2 or any(type(n) not in (int, float) for n in value)
            or value[0] != 1 or value[-1] != 0 or any(not a > b for a, b in zip(value, value[1:]))):
        raise ValueError('The noise levels of the steps go down from 1 to 0')
    if steps is not None and len(value) != steps + 1:
        raise ValueError('The noise levels do not match the step count')
    return tuple(map(float, value))


def check_options(shifts, renoise, step_cache, fast_mode, step_points=None, steps=None, step_rule=None):
    """Raise for sampling settings that do not go together, before anything is loaded."""
    points(step_points, steps)
    if shifts:
        from .base_model import HYBRID, shifts as usable
        usable(HYBRID, shifts)
    if fast_mode and (shifts or renoise or step_points or step_rule):
        raise ValueError('The fastest mode samples on its own points')
    if renoise and step_cache is not None:
        raise ValueError('A step cache takes over what one step leaves to the next; steps that draw new noise leave nothing')
    if renoise and step_rule:
        raise ValueError('Steps that draw new noise are a rule of their own; another one cannot take their place')


def _with(result, sample):
    if isinstance(result, tuple):
        return (sample, *result[1:])
    result.prev_sample = sample
    return result


def refined(scheduler, model_output, timestep, sample):
    """One step of the second pass, whose schedule is not made here: the upstream step, or one with new noise."""
    result = scheduler.step(model_output, timestep, sample, return_dict=False)
    seed = _RENOISE.get()
    if seed is not None and not isinstance(scheduler, _scheduler_class()):      # that one has done it already
        result = _with(result, _renoised(scheduler, model_output, timestep, sample, seed))
    if _RULE.get() is not None and not isinstance(scheduler, _scheduler_class()):
        result = _by_rule(scheduler, model_output, timestep, sample, result)
    return result


def _by_rule(scheduler, model_output, timestep, sample, result):
    """The step of a plugin's rule in the place of `result`. `scheduler` has moved on: its step index is that of the level to reach."""
    import torch
    index = scheduler.step_index
    if index == len(scheduler.sigmas) - 1:
        return result       # to the finished film
    straight = result[0] if isinstance(result, tuple) else result.prev_sample
    held = 1 - timestep.to(device=sample.device, dtype=torch.float32)
    rule = _RULE.get()
    # Counted in the pass: a second one may take the last levels of a longer schedule.
    return _with(result, rule.next(index - (len(scheduler.sigmas) - rule.steps), sample, sample.float() + held * model_output.float(),
                                   float(scheduler.sigmas[index - 1]), float(scheduler.sigmas[index]), straight))


def _renoised(scheduler, model_output, timestep, sample, seed):
    """The next sample. `scheduler` has moved on: its step index is that of the noise level to reach."""
    import torch
    index = scheduler.step_index
    level = scheduler.sigmas[index].to(device=sample.device, dtype=torch.float32)
    held = 1 - timestep.to(device=sample.device, dtype=torch.float32)
    clean = sample.float() + held * model_output.float()
    if index == len(scheduler.sigmas) - 1:
        return clean.to(sample.dtype)
    # By the seed, the step and the kind of rows (their last size), not by a running generator: a request that goes on
    # after a stop draws what it would have drawn.
    generator = torch.Generator(sample.device).manual_seed((int(seed) * 1000003 + index * 131 + sample.shape[-1]) % 2 ** 63)
    noise = torch.randn(sample.shape, generator=generator, device=sample.device, dtype=torch.float32)
    return (level * noise + (1 - level) * clean).to(sample.dtype)


def uniform(steps):
    """linspace(1, 0, steps + 1) in float32, each point rounded once from its exact value."""
    import torch
    if type(steps) is not int or steps < 1:
        raise ValueError('A step grid needs at least one step')
    points = steps + 1
    step = torch.tensor(-1. / steps, dtype=torch.float32).item()
    halfway = points // 2
    # A float32 step times a small integer, and one plus that, are exact in a
    # Python float (below 2**28 steps), so the conversion to float32 is the only
    # rounding. That is what a fused multiply-add returns.
    return torch.tensor([1. + step * index if index < halfway else 0. - step * (points - 1 - index)
                         for index in range(points)], dtype=torch.float32)


@lru_cache(maxsize=1)
def _scheduler_class():
    from diffusers import MiniMaxH3Scheduler

    class Scheduler(MiniMaxH3Scheduler):
        # A request resuming after step `start` iterates only the steps still to
        # run, on the unchanged sigma grid; `observer` sees every update.
        start = 0
        observer = None

        def set_timesteps(self, num_inference_steps=None, device=None, sigmas=None):
            if sigmas is None and type(num_inference_steps) is int and num_inference_steps >= 1:
                points = _RAW_GRID.get()
                if points is None:
                    base = uniform(num_inference_steps)
                    # The scheduler's own shift, applied to a grid it did not build.
                    sigmas = self._shift * base / (1 + (self._shift - 1) * base)
                else:
                    import torch
                    if len(points) != num_inference_steps + 1:
                        raise ValueError('The sampling grid does not match the step count')
                    base = torch.tensor(points, dtype=torch.float64)
                    sigmas = (self._shift * base / (1 + (self._shift - 1) * base)).float()
            super().set_timesteps(num_inference_steps, device=device, sigmas=sigmas)
            if self.start:
                if not 0 < self.start < len(self.timesteps):
                    raise ValueError('A resumed schedule must start inside its steps')
                # The step index then comes from this begin index; the sigmas keep
                # their original positions.
                self.timesteps = self.timesteps[self.start:]
                self.set_begin_index(self.start)

        def step(self, model_output, timestep, sample, return_dict=True):
            # Read-only: the frame preview looks at the prediction, then the
            # upstream update runs exactly as before.
            from .frame_preview import observe
            observe(model_output, timestep, sample)
            result = super().step(model_output, timestep, sample, return_dict=return_dict)
            seed = _RENOISE.get()
            if seed is not None:
                result = _with(result, _renoised(self, model_output, timestep, sample, seed))
            if _RULE.get() is not None:
                result = _by_rule(self, model_output, timestep, sample, result)
            if self.observer is not None:
                self.observer(self, sample, result[0] if isinstance(result, tuple) else result.prev_sample)
            return result

    return Scheduler


def scheduler(shift=12., *, start=0, observer=None):
    """A MiniMaxH3Scheduler whose step grid is `uniform`; explicit sigmas pass through.

    `start` resumes a schedule after that many completed steps; `observer(scheduler,
    sample, updated)` is called after each update."""
    made = _scheduler_class()(shift=shift)
    if start:
        made.start = start
    if observer is not None:
        made.observer = observer
    return made

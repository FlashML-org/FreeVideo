"""What every piece of a plugin's code goes through that runs inside a pass (step_cache_plugin, step_rule_plugin): it is asked with the
settings and the random numbers of the process put back after it, what it holds of the card is counted, and once it failed it is let go and
not asked again in this video, whose passes count as one. What the person waits for is made without it."""
import sys
import threading

STOPS = (KeyboardInterrupt, GeneratorExit)       # the person's, and Python's own: they go on through a plugin's code
MOST_HELD = 256 * 2 ** 20       # of the card between two steps: the placement leaves no more than that open


class Refused(Exception):
    """What the plugin gave back cannot be a step."""


AHEAD = 'FreeVideo decode ahead'        # the thread that puts the decoders on the card beside the second pass (decode_ahead)
VIDEO = {}      # the files that were asked in this video: the kind of error each failed with, None while it did well
LEFT = []       # what plugins changed of this process or failed with: it makes no second video (resident_worker)


def begin_video():
    """What the video before left here is not this one's."""
    VIDEO.clear()


def end_video():
    """All its passes are made: what did well in every one of them has nothing held against it any more. One that was stopped says nothing."""
    from . import plugin_trouble
    for sha256, kind in VIDEO.items():
        if kind is None:
            plugin_trouble.note(sha256, False)
    VIDEO.clear()


def _default_device(*mode):
    """The mode that makes new tensors on a device somebody chose for all; None while nobody did. With one: that is it again (_modes puts
    it back in its place among the others, which torch.set_default_device() would not for the same one)."""
    import torch
    from torch.utils import _device
    if mode:
        torch._GLOBAL_DEVICE_CONTEXT.device_context = mode[0]
        _device.CURRENT_DEVICE = mode[0].device if mode[0] is not None else None
    return getattr(torch._GLOBAL_DEVICE_CONTEXT, 'device_context', None)


def _modes(kept=None):
    """The modes that see every call of torch in this thread, oldest first; with `kept` they are put back to those."""
    import torch
    from torch.utils import _python_dispatch as dispatch
    overrides = torch.overrides
    now = overrides._get_current_function_mode_stack(), dispatch._get_current_dispatch_mode_stack()
    if kept is not None:
        for stack, was, pop, push in zip(now, kept, (overrides._pop_mode, dispatch._pop_mode), (overrides._push_mode, dispatch._push_mode)):
            if not _same(stack, was):
                for _ in stack:
                    pop()
                for mode in was:
                    push(mode)
    return now


def _same(one, other):
    return len(one) == len(other) and all(a is b for a, b in zip(one, other))


def _settings():
    """{name: (what it is now, how to set it)} of what holds for the whole process in PyTorch and the plugin's code could change."""
    import torch
    cuda, cudnn = torch.backends.cuda, torch.backends.cudnn
    found = dict(device=(_default_device(), _default_device),
                 dtype=(torch.get_default_dtype(), torch.set_default_dtype), grad=(torch.is_grad_enabled(), torch.set_grad_enabled),
                 threads=(torch.get_num_threads(), torch.set_num_threads), precision=(torch.get_float32_matmul_precision(), torch.set_float32_matmul_precision),
                 deterministic=(torch.are_deterministic_algorithms_enabled(), torch.use_deterministic_algorithms),
                 benchmark=(cudnn.benchmark, lambda value: setattr(cudnn, 'benchmark', value)),
                 tf32=(cuda.matmul.allow_tf32, lambda value: setattr(cuda.matmul, 'allow_tf32', value)),
                 flash=(cuda.flash_sdp_enabled(), cuda.enable_flash_sdp), math=(cuda.math_sdp_enabled(), cuda.enable_math_sdp),
                 saving=(cuda.mem_efficient_sdp_enabled(), cuda.enable_mem_efficient_sdp),
                 autocast_cache=(torch.is_autocast_cache_enabled(), torch.set_autocast_cache_enabled))
    for kind in ('cuda', 'cpu'):
        found['autocast ' + kind] = torch.is_autocast_enabled(kind), lambda value, kind=kind: torch.set_autocast_enabled(kind, value)
        found['autocast type ' + kind] = torch.get_autocast_dtype(kind), lambda value, kind=kind: torch.set_autocast_dtype(kind, value)
    return found


def _functions():
    """[(a part of torch, {name: what can be called there})]: what a plugin could put its own in the place of, and everything after would use."""
    import torch
    found = [(part, {name: made for name, made in vars(part).items() if callable(made)})
             for part in (torch, torch.Tensor, torch.nn.functional, torch.cuda, torch.random, torch.nn.Module)]
    if 'torch._dynamo' not in sys.modules:
        found[0][1].pop('manual_seed', None)        # torch wraps that one itself as its compiler is loaded, on its first use
    return found


def _functions_back(before):
    """Puts back what was there; the names that had changed. What torch itself adds to a part on its first use stays."""
    import torch
    changed = []
    for part, was in before:
        now = vars(part)
        for name, made in was.items():
            if now.get(name) is not made:
                setattr(part, name, made)
                changed.append(name)
        if part is torch.Tensor or part is torch.nn.Module:
            for name in [name for name, made in now.items() if name not in was and callable(made)]:
                delattr(part, name)
                changed.append(name)
    return changed


class _Before:
    """The random numbers, the settings, the modes and the functions of torch as they were before a plugin's code was asked."""

    def __init__(self):
        import torch
        self.settings, self.modes, self.functions = _settings(), _modes(), _functions()
        self.random, self.card = torch.random.get_rng_state(), torch.cuda.get_rng_state() if torch.cuda.is_initialized() else None

    def back(self):
        """Everything as it was; what had been changed, without the random numbers: to draw some is no fault."""
        import torch
        changed = _functions_back(self.functions)        # first, then the modes: what is asked below is torch's own again
        if not all(_same(now, was) for now, was in zip(_modes(self.modes), self.modes)):
            changed.append('modes')
        for name, (value, _) in _settings().items():
            was, put = self.settings[name]
            if value != was:
                put(was)
                changed.append(name)
        torch.random.set_rng_state(self.random)
        if self.card is not None:
            torch.cuda.set_rng_state(self.card)
        return changed


def _alone(ask):
    """What `ask` gives, with the random numbers and what holds for the whole process as they were before; Refused when it changed any of
    that. What ends the asking itself, a stop of the person's too, goes on as it is."""
    before = _Before()
    try:
        made = ask()
    except BaseException:
        if before.back():
            LEFT.append('changed')
        raise
    changed = before.back()
    if changed:
        raise Refused('it changed what holds for the whole process: ' + ', '.join(changed[:8]))
    return made


def _kind(error):
    """The name of an error where Python, torch or this program has it; a plugin's own class is called by none of its words."""
    try:
        kind = type(error)
        home = sys.modules.get(kind.__module__)
        ours = kind.__module__.partition('.')[0] in ('builtins', 'torch', __package__, *sys.stdlib_module_names)
        return kind.__name__ if ours and getattr(home, kind.__name__, None) is kind else 'PluginError'
    except BaseException:       # noqa: B036 - its class can be made to answer with anything, or to fail
        return 'PluginError'


class Guarded:
    """`plugin`: the plugin's own object, None where there is none or it has failed; `fault` then says at which step and of what kind."""
    what = 'code'           # of a plugin, in the log

    def __init__(self, maker, steps, name, disabled_reason=None):
        """`maker`: what gives the class of the plugin's file. `name`: what the request calls it (plugin_code)."""
        from .plugin_code import about
        self.kind, self.steps, self.disabled_reason = name, steps, disabled_reason
        self.step, self.fault, self.plugin, self.held, self.call = -1, None, None, 0, None
        from . import plugin_guard
        self.libraries = plugin_guard.snapshot_modules()
        if not disabled_reason:
            from . import plugin_trouble
            self.sha256 = about(name)['sha256']
            if plugin_trouble.ended_in(self.sha256):
                plugin_trouble.note(self.sha256, True)
                VIDEO[self.sha256] = 'ProcessEnded'
            if VIDEO.get(self.sha256):
                self.fault = dict(step=0, kind=VIDEO[self.sha256])      # in this pass or in the one before
            elif plugin_trouble.given_up(self.sha256):
                self.fault = dict(step=0, kind='GivenUp')
            else:
                self.call = plugin_trouble.Call(self.sha256)
                self._guarded(lambda: setattr(self, 'plugin', maker()(steps)))

    def _guarded(self, ask):
        """What `ask` gives, or None once the plugin has failed: it is let go and not asked again."""
        if self.fault:
            return None
        try:
            return self._asked(ask)
        except BaseException as error:      # noqa: B036 - one of a kind of its own would end the video
            if type(error) in STOPS:
                raise
            self._failed(error)
        self.drop()
        self.plugin = None
        return None

    def _asked(self, ask):
        import torch
        card = torch.cuda.is_initialized()
        if card:
            torch.cuda.synchronize()        # the model's own work is still in the card's queue: waiting for it is no time of the plugin's
        before = torch.cuda.memory_allocated() if card else 0
        beside = any(thread.name == AHEAD for thread in threading.enumerate())
        with self.call:
            made = _alone(ask)
        if card and not beside:         # else what that thread put there would count as the plugin's
            given = sum(rows.nbytes for rows in (made if isinstance(made, tuple) else (made,)) if hasattr(rows, 'nbytes'))        # the sampler's, and gone after its step
            self.held = max(0, self.held + torch.cuda.memory_allocated() - before - given)
            if self.held > MOST_HELD:
                raise Refused('it holds %d MB of the card between two steps, more than %d' % (self.held >> 20, MOST_HELD >> 20))
        return made

    def _failed(self, error):
        """The log says at which step and of what kind: its end goes into a report that is sent to others. Which plugin it was and what it
        said are its author's to read, in a file of its own beside the kept code."""
        import logging
        from . import plugin_trouble
        if self.fault is None:
            self.fault = dict(step=max(self.step, 0), kind=_kind(error)[:80])
            LEFT.append(self.kind)
            try:
                text = '%s: %s' % (type(error).__name__, error)
            except BaseException:       # noqa: B036 - its own words are its code too
                text = ''
            plugin_trouble.say(self.kind, self.fault['step'] + 1, text)
            logging.warning('[FreeVideo] The %s of a plugin is not used any more in this video (step %d, %s)', self.what,
                            self.fault['step'] + 1, self.fault['kind'])

    def drop(self):
        """What it holds on the card is given back; it may go on afterwards."""
        try:
            if self.plugin is not None and self.call is not None:
                self._asked(getattr(self.plugin, 'drop', lambda: None))
        except BaseException as error:      # noqa: B036 - as in _guarded
            if type(error) in STOPS:
                raise
            self._failed(error)
            self.plugin = None

    def forget(self):
        self.drop()

    def ended(self):
        """The pass is over. Where it failed that is kept at once, once for a video; that it went well when the whole video is made
        (end_video). Want of memory is not held against it."""
        from . import plugin_guard, plugin_trouble
        if self.call is not None:
            self.call.close()
            moved = plugin_guard.changed(dict(modules=self.libraries, versions={}), versions=False)
            if moved:
                self._failed(Refused('; '.join(moved)))
            kind = (self.fault or {}).get('kind')
            if not self.disabled_reason and not VIDEO.get(self.sha256):
                VIDEO[self.sha256] = kind
                if kind not in (None, 'OutOfMemoryError'):
                    plugin_trouble.note(self.sha256, True)
        self.plugin = None

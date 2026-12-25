"""Whether every sampling step gave usable numbers.

A calculation that goes wrong gives values that are not finite, and they spread to every later step. Nothing after that
step can become a video, so the pass stops there instead of finishing its steps and failing at the end.

The model's output is read once a step, after the step timer has synchronized. Each layer's output is read in a few
evenly spaced rows only; those results stay on the card and are looked at when a step went wrong, to name the first
layer where it showed. A bad value reaches the other rows through attention, so it may have begun a layer earlier.
Tensors are only read: the numbers of a pass are the same with and without this.
"""
from contextlib import contextmanager

ROWS = 128   # read of each layer's output
WORDS = 'Sampling gave values that are not finite numbers'
# The same finding where it was made later: at the end of a pass, or at the latent upscale's input or result.
SAID = (WORDS.lower(), 'non-finite video/audio latents', 'non-finite first-pass latents',
        'latent upscaling requires finite', 'latent upscaler produced nonfinite values')


def text_says_so(text):
    text = str(text).lower()
    return any(words in text for words in SAID)


class NotFinite(RuntimeError):
    """`record`: the pass, its step (from 1) and the first layer (from 1) whose output showed it, None when none did."""

    def __init__(self, record):
        layer = record.get('layer')
        super().__init__('%s (step %d of %d, %s)' % (WORDS, record['step'], record['steps'],
                         'first seen in layer %d of %d' % (layer, record['layers']) if layer else 'after the last layer'))
        self.record = record


def clean(record):
    """A record as a report keeps it: known words and small whole numbers, or None."""
    if not isinstance(record, dict) or record.get('pass') not in ('first', 'refine'):
        return None
    whole = {key: record[key] for key in ('step', 'steps', 'layer', 'layers')
             if type(record.get(key)) is int and 0 < record[key] <= 1000}
    return {'pass': record['pass'], **whole} if 'step' in whole else None


def _rows(output):
    """A few rows of a layer's output: a tensor, a batch of one as a list, or the residual offload's state."""
    import torch
    value = getattr(output, 'tensor', output)
    if isinstance(value, (tuple, list)):
        value = value[0]
    if not torch.is_tensor(value) or not value.is_floating_point() or value.ndim < 2:
        return None
    count = value.shape[-2]
    return value.detach()[..., ::max(1, count // ROWS), :]


class Watch:
    def __init__(self, steps, layers, *, offset=0, refining=False):
        self.steps, self.count, self.offset, self.refining = steps, layers, offset, refining
        self.done = 0
        self.layers, self.outputs = [], []

    def entered(self, _module, _args):
        self.layers, self.outputs = [], []

    def layer(self, index, output):
        rows = _rows(output)
        if rows is not None:
            import torch
            # A sum keeps a value that is not finite, and needs no memory beside its result.
            self.layers.append((index, rows.sum(dtype=torch.float32)))

    def left(self, _module, _args, output):
        import torch
        values = output if isinstance(output, (tuple, list)) else [getattr(output, name, None) for name in ('sample', 'audio_sample')]
        self.outputs = [torch.isfinite(value.detach()).all() for value in values
                        if torch.is_tensor(value) and value.is_floating_point()]

    def step_done(self):
        """Raise NotFinite when the step that just ended gave unusable numbers."""
        import torch
        self.done += 1
        layers, outputs = self.layers, self.outputs
        self.layers, self.outputs = [], []
        if not outputs or all(bool(value) for value in outputs):
            return
        first = None
        if layers:
            bad = (~torch.isfinite(torch.stack([value for _, value in layers]))).tolist()
            first = next((index for (index, _), wrong in zip(layers, bad) if wrong), None)
        raise NotFinite({'pass': 'refine' if self.refining else 'first', 'step': self.offset + self.done,
                         'steps': self.steps, 'layer': first, 'layers': self.count})


@contextmanager
def watching(transformer, steps, *, offset=0, refining=False):
    """Watch one pass of `steps` steps, `offset` of them made before."""
    blocks = transformer.transformer_blocks
    watch, handles = Watch(steps, len(blocks), offset=offset, refining=refining), []
    if not hasattr(transformer, 'register_forward_hook'):
        yield watch   # not a module: nothing to read
        return
    try:
        handles.append(transformer.register_forward_pre_hook(watch.entered))
        for index, block in enumerate(blocks, 1):
            def after(_module, _args, output, index=index):
                watch.layer(index, output)
            handles.append(block.register_forward_hook(after))
        handles.append(transformer.register_forward_hook(watch.left))
        yield watch
    finally:
        for handle in handles:
            handle.remove()

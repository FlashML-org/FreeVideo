"""Learned block-sparse attention for the video blocks of H3 as published, as a setting of a request.

A selector file scores blocks of 128 rows and only the best ones are read; which attention operator computes the other
layers does not change. Settings: {"path", "sha256", "ratio" or "tiles", "dense_layers", "dense_steps", "min_frame_rows"}.
A pass is sparse only where a latent frame has at least min_frame_rows rows: in a small first pass choosing blocks costs
more than it saves. Rows other than the generated video are always read in full."""
import json
import types
from pathlib import Path

DENSE_LAYERS = (0, 1, 49)
MIN_FRAME_ROWS = 600
KEEP = .11
NAMES = {'path', 'sha256', 'ratio', 'tiles', 'dense_layers', 'dense_steps', 'min_frame_rows'}


def requested(settings):
    """The settings in full, or None. Raises before anything is loaded."""
    if settings is None:
        return None
    if not isinstance(settings, dict) or set(settings) - NAMES or not isinstance(settings.get('path'), str):
        raise ValueError('Sparse attention takes the path of its selector and: ' + ', '.join(sorted(NAMES - {'path'})))
    if 'ratio' in settings and 'tiles' in settings:
        raise ValueError('Sparse attention keeps a share or a number of blocks, not both')
    result = dict(settings)
    if 'tiles' in result:
        if type(result['tiles']) not in (int, float) or not result['tiles'] >= 1:
            raise ValueError('Sparse attention keeps at least one block')
    else:
        result.setdefault('ratio', KEEP)
        if type(result['ratio']) not in (int, float) or not 0 < result['ratio'] <= 1:
            raise ValueError('The share of blocks kept is above 0 and at most 1')
    for name, usual in (('dense_layers', DENSE_LAYERS), ('dense_steps', ())):
        value = result.get(name, usual)
        if not isinstance(value, (list, tuple)) or any(type(n) is not int or n < 0 for n in value):
            raise ValueError(name + ' is a list of numbers from 0')
        result[name] = sorted(set(value))
    result.setdefault('min_frame_rows', MIN_FRAME_ROWS)
    if type(result['min_frame_rows']) is not int or result['min_frame_rows'] < 0:
        raise ValueError('min_frame_rows is a number of rows')
    return result


def for_weights(file, cache):
    """The settings in this JSON file, for the prepared weights in `cache`. A selector path is relative to the file."""
    settings = json.loads(Path(file).read_text(encoding='utf-8'))
    if requested(settings) is None:
        return None
    from . import base_model
    if base_model.describe(json.loads((Path(cache) / 'manifest.json').read_text(encoding='utf-8')))['attention'] != 'full':
        raise ValueError('Sparse attention is for H3 as published')
    selector = (Path(file).resolve().parent / settings['path']).resolve()
    if not selector.is_file():
        raise ValueError('The selector of the sparse attention is missing: ' + selector.name)
    from .media_request import digest_receipt
    if 'sha256' in settings and digest_receipt(selector) != settings['sha256']:
        raise ValueError('The selector of the sparse attention is damaged: ' + selector.name)
    return dict(settings, path=str(selector))


class HeadPlan:
    """The plan of some heads of a layer, numbered from the first of them."""

    def __init__(self, plan, start, end):
        self.plan, self.start, self.end, self.groups = plan, start, end, {}

    def head_groups(self, layer, device):
        if layer not in self.groups:
            taken = []
            for group in self.plan.head_groups(layer, device):
                heads = group.heads[(group.heads >= self.start) & (group.heads < self.end)] - self.start
                if len(heads):
                    taken.append(type(group)(group.shape, heads))
            self.groups[layer] = taken
        return self.groups[layer]


class SparseAttention:
    """One selector, for the life of an engine; `use` takes the settings of a request."""

    def __init__(self, settings, layers, heads):
        from .veda import bundle, engine, h3_layout, kernel, selection
        self.veda = types.SimpleNamespace(engine=engine, layout=h3_layout, kernel=kernel, selection=selection)
        self.path, self.sha256 = settings['path'], settings.get('sha256')
        self.bundle = bundle.load_bundle(self.path)
        if (self.bundle.num_layers, self.bundle.num_heads) != (layers, heads):
            raise ValueError('The selector of the sparse attention is for another model')
        self.settings = None
        self.forget()

    def forget(self):
        self.key = self.engine = self.spec = self.plan = None
        self.parts, self.active = {}, False
        self.restart()

    def restart(self, step=0):
        """Start a pass at this step, and its record."""
        self.step, self.first_step = step, step
        self.sparse_steps, self.layer_calls, self.reason = 0, 0, None
        if self.engine is not None:
            self.engine.stats = self.veda.engine.Stats()

    def use(self, settings):
        if settings != self.settings:
            self.settings = settings
            self.forget()

    def before(self, module, args, kwargs):
        """Before each call of the transformer: which rows are the generated video, and is this step sparse?"""
        self.active = False
        settings, step = self.settings, self.step
        self.step += 1
        positions, video, audio = (kwargs.get(name) for name in ('position_ids', 'video_indices', 'audio_indices'))
        if positions is None or video is None or audio is None or not len(audio) or not len(video):
            self.reason = 'rows not named'
            return
        rows, first = len(positions), int(audio[-1]) + 1
        grid = self.veda.layout.segment_grid(positions.float(), first, rows)
        if grid is None or int(video[-1]) != rows - 1:
            self.reason = 'the video is not one run of rows'
            return
        if grid[1] * grid[2] < settings['min_frame_rows']:
            self.reason = 'small picture'
            return
        if step in settings['dense_steps']:
            return
        key = (rows, first, grid, positions.device)
        if key != self.key:
            choose = self.veda.selection.Budget
            kept = choose(tiles=settings['tiles']) if 'tiles' in settings else choose(ratio=settings['ratio'])
            stats = self.engine.stats if self.engine is not None else self.veda.engine.Stats()
            self.engine = self.veda.engine.VedaEngine(self.bundle, kept, self.veda.kernel, positions.device)
            self.engine.stats = stats
            self.spec = self.veda.layout.LayoutSpec(rows, self.veda.layout.SpanSpec(first, grid))
            self.plan, self.parts, self.key = self.engine.plan_for(self.spec), {}, key
        self.active, self.reason = True, None
        self.sparse_steps += 1

    def wants(self, layer):
        return self.active and layer not in self.settings['dense_layers']

    def __call__(self, q, k, v, layer, start=0):
        """[rows, heads, size] of the heads from `start` in, the same out. No head reads another's scores: a layer computed in
        groups of heads gives what the whole layer gives."""
        end = start + q.shape[1]
        part = self.parts.get((start, end))
        if part is None:
            part = self.parts[start, end] = HeadPlan(self.plan.plan, start, end)
        self.layer_calls += 1
        return self.engine.attention(q, k, v, layer, self.spec, part, heads=slice(start, end))

    def record(self):
        """What a pass did, once it has ended (reads the counts off the card)."""
        result = dict(selector=Path(self.path).name, steps=self.step - self.first_step, sparse_steps=self.sparse_steps)
        if self.sparse_steps:
            result.update(kept=self.engine.stats.kept_fraction(), work=self.engine.stats.compute_fraction(),
                          head_group_calls=self.layer_calls, trained_size=self.plan.exact)
        elif self.reason:
            result['not_used'] = self.reason
        return result


def select(policy, transformer, settings):
    """Give the attention policy of a loaded model these settings, or none. The selector stays in host memory, so that the
    next request with it reads nothing again."""
    settings = requested(settings)
    kept = getattr(policy, 'sparse_kept', None)
    hook = getattr(policy, 'sparse_hook', None)
    if hook is not None:
        hook.remove()
    policy.sparse = policy.sparse_hook = None
    if settings is None:
        return
    from .full_attention import used
    if not used(transformer):
        raise ValueError('Sparse attention is for H3 as published')
    if kept is None or (kept.path, kept.sha256) != (settings['path'], settings.get('sha256')):
        config = transformer.config
        kept = policy.sparse_kept = SparseAttention(settings, len(transformer.transformer_blocks), config.num_attention_heads)
    kept.use(json.loads(json.dumps(settings)))
    policy.sparse = kept
    policy.sparse_hook = transformer.register_forward_pre_hook(kept.before, with_kwargs=True)

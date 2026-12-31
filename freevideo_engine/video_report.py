"""What a diagnostic report says of a video made by a model of its own (video_part), in the places a reader already looks.

Such a video has none of the engine's receipts: what there is to go by is what the model's process said of itself (its stages,
steps and notes) and the computer as the installation read it. A video of the built-in model is left as it was."""
import math
import re

from .video_models import BUILT_IN

# The process's stages, under the names the report has for the same work.
STAGES = (('text_encoding', '读提示词', ('encode',)), ('model_load', '载入模型', ('load',)), ('sampling', '采样', ('sample',)),
          ('decode_save', '解码与视频保存', ('decode', 'save')))
NAME = re.compile(r'[a-z][a-z0-9_]{0,40}')
ROWS, TEXT, DEPTH = 200, 200, 3
HARDWARE = ('gpu_name', 'system', 'architecture', 'driver_version', 'torch_version', 'cuda_version', 'capability', 'vram_total',
            'vram_free', 'ram_total', 'ram_available')


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def _plain(value, depth=0):
    """A note of the process, which may be of any shape: numbers, yes or no and short words, a few levels deep. Words are
    scrubbed with the rest of the report."""
    if value is None or type(value) is bool:
        return value
    if type(value) in (int, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value[:TEXT]
    if depth < DEPTH and isinstance(value, dict):
        return {key: _plain(item, depth + 1) for key, item in list(value.items())[:ROWS]
                if isinstance(key, str) and NAME.fullmatch(key)}
    if depth < DEPTH and isinstance(value, (list, tuple)):
        return [_plain(item, depth + 1) for item in value[:ROWS]]
    return None


def made_by(request, bridge):
    """What the request says of the model that drew it, or None for the built-in one."""
    used = request.get('video_model') or bridge.get('video_model')
    return used if isinstance(used, dict) and used.get('id') not in (None, '', BUILT_IN) else None


def fill(summary, request, bridge, hardware):
    """Puts into `summary` (support_report.summarize) what such a video has; returns whether it was one.
    `request`: what a finished video saved, empty for one that was not made; `bridge`: the record the run kept."""
    used = made_by(request, bridge)
    if used is None:
        return False
    done = request.get('success') is True
    said = lambda name, other: request.get(name) if done else bridge.get(other or name)
    stages = said('stage_seconds', None)
    stages = stages if isinstance(stages, dict) else {}
    steps = said('step_seconds', None)
    steps = steps if isinstance(steps, list) and all(_number(value) is not None for value in steps) else []
    total = _number(said('request_seconds', 'bridge_seconds'))
    rows = []
    for name, zh, parts in STAGES:
        seconds = [value for value in (_number(stages.get(one)) for one in parts) if value is not None]
        rows.append(dict(stage=name, label_zh=zh, seconds=sum(seconds) if seconds else None))
    measured = sum(row['seconds'] or 0 for row in rows)
    complete = all(row['seconds'] is not None for row in rows)
    if total is not None and measured <= total + .01:
        rows.append(dict(stage='other_or_unmeasured', label_zh='其他／未单独计时', seconds=max(0., total - measured)))
    for row in rows:
        row['request_percent'] = 100 * row['seconds'] / total if total and row['seconds'] is not None and measured <= total + .01 else None
    ranked = sorted((row for row in rows if row['seconds'] is not None), key=lambda row: row['seconds'], reverse=True)
    model = dict(_plain(used), steps=_number(said('steps', None)), kept_model=_plain(said('kept_model', 'kept')),
                 sound=_plain(request.get('sound')), disk_read_bytes=_number(said('disk_read', None)),
                 disk_written_bytes=_number(said('disk_written', None)), notes=_plain(said('part', None)) or {})
    if not done:
        model.update(failed_stage=_plain(bridge.get('stage')), failure=_plain(bridge.get('error_code')))
    summary.update(video_model=model, status='complete' if done else 'incomplete', request_seconds=total, stages=rows,
                   accounting='complete stage timers' if complete else 'partial: missing stage timers',
                   largest_category=ranked[0]['stage'] if ranked else None, step_seconds=steps, completed_nfe=len(steps),
                   seconds_per_completed_nfe=sum(steps) / len(steps) if steps else None,
                   geometry=summary.get('geometry') or bridge.get('geometry'),
                   hardware=summary.get('hardware') or {key: hardware[key] for key in HARDWARE if key in hardware},
                   findings=[])
    return True

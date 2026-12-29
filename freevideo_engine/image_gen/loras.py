"""Shared image LoRA admission; names resolve only through ComfyUI's libraries."""
import json
import math
import os
from pathlib import Path

from . import image_model

MAX_NAME = 512
# The video side's range (comfy_assets.resolve_loras). There is no most of files: each one more takes memory and a little time.
MIN_STRENGTH, MAX_STRENGTH = -100., 100.
ERRORS = frozenset(('invalid_loras', 'invalid_lora_strength', 'duplicate_lora',
                    'lora_not_found', 'invalid_lora_model',
                    'lora_needs_qwen', 'lora_needs_moss', 'mixed_lora_models', 'lora_words_only'))
MESSAGES = {
    'invalid_loras': ('The LoRA selection is invalid. Choose the files again.',
                      'LoRA 设置有误，请重新选择文件。'),
    'invalid_lora_strength': ('LoRA strength must be between -100 and 100.',
                              'LoRA 强度必须在 -100 到 100 之间。'),
    'duplicate_lora': ('Select each LoRA only once. Remove the duplicate.',
                       '同一个 LoRA 只能选择一次，请移除重复项。'),
    'lora_not_found': ('The LoRA file could not be found. Choose it again.',
                       'LoRA 文件找不到，请重新选择。'),
    'invalid_lora_model': ('This LoRA cannot be used for images. Choose another one.',
                           '此 LoRA 不适用于图片生成，请换一个。'),
    'lora_needs_qwen': ('LoRA works with Qwen-Image 2.1. Choose that model, or turn the LoRA off.',
                        'LoRA 用于 Qwen-Image 2.1。请选用该模型，或关闭 LoRA。'),
    'lora_needs_moss': ('LoRA works with MOSS-Image. Choose that model, or turn the LoRA off.',
                        'LoRA 用于 MOSS-Image。请选用该模型，或关闭 LoRA。'),
    'mixed_lora_models': ('These LoRAs were made for different image models. Keep only those for one model.',
                          '这些 LoRA 用于不同的图像模型，请只保留同一个模型的。'),
    'lora_words_only': ('The image model this LoRA was made for works from text alone. Remove the images, or turn the LoRA off.',
                        '此 LoRA 用于只能按文字生成的图像模型。请移除图片，或关闭 LoRA。'),
}
# A request that names another model than its LoRA's is refused with that model's name.
NEEDS = {image_model.QWEN: 'lora_needs_qwen', image_model.MOSS: 'lora_needs_moss'}
MESSAGE_EN = {code: pair[0] for code, pair in MESSAGES.items()}
MESSAGE_ZH = {code: pair[1] for code, pair in MESSAGES.items()}


def validate_selection(value):
    """Canonical active items, with the same checks for HTTP and in-process jobs."""
    if not isinstance(value, list):
        raise ValueError('invalid_loras')
    result, seen = [], set()
    for row in value:
        if not isinstance(row, dict) or set(row) - {'name', 'strength', 'enabled'}:
            raise ValueError('invalid_loras')
        name, strength = row.get('name'), row.get('strength', 1.)
        if type(row.get('enabled', True)) is not bool:
            raise ValueError('invalid_loras')
        if (not isinstance(name, str) or not 1 <= len(name) <= MAX_NAME
                or any(ord(c) < 32 for c in name) or ':' in name
                or any(part in ('', '.', '..') for part in name.replace('\\', '/').split('/'))
                or not name.lower().endswith('.safetensors')):
            raise ValueError('invalid_loras')
        if (type(strength) not in (int, float) or not MIN_STRENGTH <= strength <= MAX_STRENGTH
                or not math.isfinite(strength)):
            raise ValueError('invalid_lora_strength')
        if not row.get('enabled', True):
            continue
        if name in seen:
            raise ValueError('duplicate_lora')
        seen.add(name)
        # Match resolve_loras: zero strength does not load weights or add triggers.
        if strength != 0:
            result.append(dict(name=name, strength=float(strength)))
    return result


def check_file(path):
    """Image counterpart of lora_check.check_installed_file, without exposing paths."""
    from .. import engine_helper
    try:
        result = engine_helper.call('picture_lora', str(path))
    except engine_helper.EngineMissing:
        result = dict(ok=True, reason=None, model=None)   # nothing can use it before the engine is installed, which checks it again
    except (OSError, ValueError, RuntimeError):
        result = dict(ok=False, reason='unreadable')
    usable = bool(result['ok'])
    return dict(usable=usable, reason=None if usable else result['reason'], precision=None,
                **(dict(model=result['model']) if usable and result.get('model') else {}),
                **({} if usable else {'message_zh': '此 LoRA 不适用于图片生成。'}))


def resolve_paths(value, *, folders=None):
    rows = validate_selection(value)
    if not rows:
        return []
    if folders is None:
        from .. import host
        folders = host.folders()
    names = set(folders.get_filename_list('loras'))
    roots = [Path(root).resolve() for root in folders.get_folder_paths('loras')]

    def resolve(name):
        try:
            path = Path(folders.get_full_path_or_raise('loras', name)).resolve(strict=True)
        except (OSError, ValueError, KeyError):
            raise ValueError('lora_not_found') from None
        if not any(path.is_relative_to(root) for root in roots):
            raise ValueError('invalid_loras')
        if not path.is_file():
            raise ValueError('lora_not_found')
        if path.suffix.lower() != '.safetensors':
            raise ValueError('invalid_loras')
        return path

    from ..comfy_assets import listed_lora, resolve_loras
    if any(listed_lora(row['name'], names) is None for row in rows):
        raise ValueError('lora_not_found')
    resolved = resolve_loras(json.dumps(rows), names, resolve)
    return [dict(name=row['name'], **item) for row, item in zip(rows, resolved)]


def resolve_selection(value, *, folders=None):
    """``(items, model)``: the files of a selection, and the picture model they were made for; None when that is not
    known (no engine yet) or nothing is chosen. Files for two models cannot make one picture."""
    result, models = resolve_paths(value, folders=folders), set()
    for item in result:
        found = check_file(item['path'])
        if not found['usable']:
            raise ValueError('invalid_lora_model')
        models.add(found.get('model'))
    models.discard(None)
    if len(models) > 1:
        raise ValueError('mixed_lora_models')
    return result, next(iter(models), None)


def model_for(value, *, folders=None):
    """The picture model a request with these LoRAs needs, or None."""
    return resolve_selection(value, folders=folders)[1] if value else None


_MODELS = {}  # {path: ((size, time changed), model)}: a canvas plan asks about the same files again and again


def file_model(name, *, folders=None):
    """The picture model one file was made for, by its name, or None; read again once the file has changed. Only to say things
    ahead: a request is let in by resolve_selection, which reads the file each time."""
    path = resolve_paths([dict(name=name)], folders=folders)[0]['path']
    state = os.stat(path)
    now, kept = (state.st_size, state.st_mtime_ns), _MODELS.get(str(path))
    if kept is None or kept[0] != now:
        found = check_file(path)
        kept = (now, found.get('model'))
        # Nothing has read it yet (no engine), or the reading failed, which may pass: asked again. That a file is not for
        # pictures is an answer.
        if kept[1] is None and (found['usable'] or found['reason'] == 'unreadable'):
            return None
        if len(_MODELS) >= 256:
            _MODELS.clear()
        _MODELS[str(path)] = kept
    return kept[1]


def check_named_file(name, *, folders=None):
    return check_file(resolve_paths([dict(name=name)], folders=folders)[0]['path'])

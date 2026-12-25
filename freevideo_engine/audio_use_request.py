"""File-backed original-audio preflight for editor and background requests."""
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path

from .original_audio import AudioUseError, audio_use_option, av_errors, fields, inspect, canvas_for, length, only_sound, original
from .chain_plan import MAX_SECONDS


LONGEST_FILE = 12 * 3600  # a file longer than this is not read to its end for a part to be chosen


LEAST_PART = 1.7  # the shortest part the page lets be chosen (refWindowRange.ts, LEAST_AS_IS)


@lru_cache(maxsize=64)
def _whole(path, size, changed):
    return length(path, max_seconds=LONGEST_FILE)


def inside(media, input_directory):
    """A part chosen on the canvas that ends past its file (another version is the current one) goes as far as the file
    does, as the link's label says it (refWindowRange.ts, cutAtEnd). One with too little left stays, and is refused."""
    for item in (media or {}).get('references') or ():
        part, name = item.get('range'), item.get('file')
        if item.get('use') != 'original' or not part or not isinstance(name, str):
            continue
        try:
            root = Path(input_directory).resolve()
            path = (root / name).resolve()
            path.relative_to(root)
            info = path.stat()
            found = _whole(str(path), info.st_size, info.st_mtime_ns)
        except (IndexError, OSError, ValueError, av_errors()):
            continue
        if not found or part['end_sample'] <= found[0] or (found[0] - part['start_sample']) / found[1] < LEAST_PART:
            continue
        if part['start_sample'] <= 0:
            item.pop('range')
        else:
            item['range'] = dict(part, end_sample=found[0])


def refusal(error, value, input_directory):
    """What the page is told: a file too long to use whole also says its length, so that a part of it can be chosen."""
    from .comfy_assets import resolve_assets
    result = error.as_dict()
    if error.code != 'audio_original_limit' or value.get('range') is not None:
        return result
    try:
        row = original(resolve_assets(json.dumps([dict(value, role='reference')]), input_directory))
        found = length(row['path'], max_seconds=LONGEST_FILE)
    except (IndexError, OSError, ValueError, av_errors()):
        return result
    return dict(result, samples=found[0], sample_rate=found[1]) if found else result


def selection(value, input_directory):
    from .comfy_assets import resolve_assets
    if not isinstance(value, dict) or set(value) - {'file', 'use', 'range'}:
        raise AudioUseError('audio_use_invalid')
    assets = resolve_assets(json.dumps([dict(value, role='reference')]), input_directory)
    row = original(assets)
    if row is None:
        return dict(use='reference')
    info = inspect(row, max_seconds=MAX_SECONDS)
    canvas = canvas_for(info, 256, 256, max_seconds=MAX_SECONDS)
    samples, rate = info['end_sample'] - info['start_sample'], info['sample_rate']
    return dict(use='original', source_id=value['file'], sample_rate=rate,
                range=dict(start_sample=info['start_sample'], end_sample=info['end_sample']),
                samples=samples, seconds=samples / rate, frames=canvas['frames'],
                output_frames=(samples * 24 + rate - 1) // rate, source_sha256=info['sha256'])


def _by_the_node(inputs, assets):
    """The place in the panel of the sound that the node's own "use as is" is about, with nothing connected; else None."""
    from .comfy_assets import media_kind
    use = audio_use_option(inputs.get('audio_use'))
    if not isinstance(use, str) or not fields(dict(kind='audio', use=use)) or inputs.get('reference_audio') is not None:
        return None
    on = [index for index, row in enumerate(assets) if isinstance(row, dict) and row.get('enabled', True) and isinstance(row.get('file'), str)]
    at = only_sound([dict({key: assets[index][key] for key in ('use', 'range') if key in assets[index]}, kind=media_kind(assets[index]['file'])) for index in on])
    return None if at is None else on[at]


def graph_audio(prompt, node):
    """Inspect only connected known media nodes; never log the graph or text."""
    from .chain_runner import node_prompt
    from .comfy_assets import media_kind
    rows = []
    for item in node_prompt(prompt, node).values():
        if not isinstance(item, dict):
            continue
        inputs = item.get('inputs') or {}
        kind = item.get('class_type')
        if kind == 'FreeVideoMedia':
            assets = inputs.get('assets', '[]')
            if not isinstance(assets, str):
                continue  # Dynamic sockets are validated when executed.
            assets = json.loads(assets)
            if not isinstance(assets, list):
                raise AudioUseError('audio_use_invalid')
            before = len(rows)
            for asset in assets:
                if not isinstance(asset, dict):
                    raise AudioUseError('audio_use_invalid')
                if not asset.get('enabled', True):
                    continue
                if 'use' in asset or 'range' in asset:
                    options = fields(dict(asset, kind=media_kind(asset.get('file', ''))))
                    if options:
                        rows.append(dict(kind='audio', file=asset['file'], **options))
            use = audio_use_option(inputs.get('audio_use'))
            if isinstance(use, str) and fields(dict(kind='audio', use=use)):
                # With nothing connected, the node's setting repeats a card's choice: one sound, not two.
                if inputs.get('reference_audio') is not None or len(rows) == before:
                    at = _by_the_node(inputs, assets)
                    rows.append(dict(kind='audio', **({} if at is None else dict(file=assets[at]['file'])), use='original'))
        elif kind == 'FreeVideoReference':
            use = audio_use_option(inputs.get('use'))
            if isinstance(use, str) and fields(dict(kind='audio', use=use)):
                rows.append(dict(kind='audio', use='original'))
    original(dict(references=rows))
    return rows


def prepare_chain(payload, input_directory):
    rows = graph_audio(payload['prompt'], payload['node'])
    if not rows:
        return payload
    value = deepcopy(payload)
    # What the node's setting chose is written on the card itself, where every part of the video reads it.
    from .chain_runner import node_prompt
    for key in node_prompt(value['prompt'], value['node']):
        item = value['prompt'][key]
        if isinstance(item, dict) and item.get('class_type') == 'FreeVideoMedia' and isinstance((item.get('inputs') or {}).get('assets', '[]'), str):
            assets = json.loads(item.get('inputs', {}).get('assets', '[]'))
            at = _by_the_node(item.get('inputs') or {}, assets)
            if at is not None:
                assets[at]['use'] = 'original'
                item['inputs']['assets'] = json.dumps(assets, ensure_ascii=False)
    blocks = value.get('blocks')
    if blocks is not None and (not isinstance(blocks, list) or any(not isinstance(row, dict) for row in blocks)):
        raise AudioUseError('audio_original_route')
    if 'file' not in rows[0]:
        # Tensor sockets are resolved in the node, not by the HTTP thread.
        return value
    from .comfy_assets import resolve_assets
    asset = {k: v for k, v in rows[0].items() if k != 'kind'}
    media = resolve_assets(json.dumps([dict(asset, role='reference')]), input_directory)
    info = inspect(original(media), max_seconds=MAX_SECONDS)
    selected = canvas_for(info, 256, 256, max_seconds=MAX_SECONDS)
    value['original_audio'] = dict(file=asset['file'], use='original', info=info)
    if blocks is not None:
        if len(blocks) == 1 and not any(blocks[0].get(k) for k in ('after', 'before')):
            if blocks[0]['frames'] < (info['end_sample'] - info['start_sample']) * 24 / info['sample_rate']:
                raise AudioUseError('audio_original_slot')
            blocks[0]['frames'] = selected['frames']
    else:
        value['seconds'] = (info['end_sample'] - info['start_sample']) / info['sample_rate']
    return value

"""Prepare small, streamable adapter factors for unchanged FP8 or int8 weights, which stay where they are (model_folder)."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import time

import torch
from safetensors.torch import save_file

from .lora_cache import INT8_UNMERGEABLE, MODULATION, _targets, index_adapter, prepare as prepare_fused
from .media_request import digest, verify_files

# Fields every progress event of this module carries; the Fast adapter's own preparation sets fast=True.
EVENT_EXTRA = {}
from .monitoring import save
from .adaln import serial_ops
from . import interval_heads, lora_names, model_folder, online_lora_folders
from .storage import fingerprint
from .tensor_io import open_tensors


def _supported(adapters, linears, skip_modulation=False):
    for adapter in adapters:
        with open_tensors(adapter['path']) as source:
            for key in source.keys():
                for target, _, _ in _targets(lora_names.layer(key)):
                    if target not in linears and '.attn.' in target:
                        target = target.replace('.attn.', '.attn.orig.', 1)
                    if skip_modulation and target not in linears and MODULATION.match(target):
                        continue
                    if target not in linears or not target.startswith(('transformer_blocks.', 'token_refiner.refiner_blocks.')):
                        return False
    return True


def _tidy(cache, output):
    """Record the use, then drop the folders that are not among the last used."""
    online_lora_folders.touch(output)
    for row in online_lora_folders.tidy(cache, keep=output):
        print(json.dumps(row), flush=True)


def _whole(output, saved):
    """Whether the folder still has every factor file it was built with. The model's files are not its own: a missing or
    changed one is an error, never a reason to write the factors again."""
    for group in saved['groups']:
        if group['file'].startswith(model_folder.OWN):
            path = output / group['file']
            try:
                stamp = fingerprint(path)
            except FileNotFoundError:
                return False
            if (not online_lora_folders.same_file(stamp, saved['lora_file_stamps'].get(group['file']))
                    and digest(path) != group['sha256']):
                return False
    return True


def _without_strength(identity):
    return dict(identity, adapters=[{k: v for k, v in row.items() if k != 'strength'} for row in identity['adapters']])


def _same_factors(output, identity):
    """(folder, manifest) of the same LoRA files at other strengths, or None: the factors do not hold the strength.

    Each factor file there is the one its folder recorded, or it is read whole once more; a changed or missing one
    rules the folder out and the factors are built from the LoRA files again."""
    wanted = _without_strength(identity)
    for marker in sorted(output.parent.glob('vdn-online-lora-*/manifest.json')):
        if marker.parent == output:
            continue
        try:
            saved = json.loads(marker.read_text(encoding='utf-8'))
            if _without_strength(saved['lora_identity']) != wanted:
                continue
            for spec in saved['online_lora']['blocks'].values():
                group = next(row for row in saved['groups'] if row['file'] == spec['file'])
                path = marker.parent / spec['file']
                if (not online_lora_folders.same_file(fingerprint(path), saved['lora_file_stamps'].get(spec['file']))
                        and digest(path) != group['sha256']):
                    raise ValueError('Changed factors')
        except (OSError, ValueError, KeyError, TypeError, StopIteration):
            continue
        return marker.parent, saved
    return None


def _take_factors(beside, block, patches, output):
    """This block's factor file from the folder found, under these strengths: (its group row, its modules)."""
    folder, saved = beside
    spec = saved['online_lora']['blocks'][block]
    held, modules = {name: list(rows) for name, rows in spec['modules'].items()}, {}
    for patch in patches:
        rank = held[patch['target']].pop(0)['rank']
        modules.setdefault(patch['target'], []).append(dict(scale=patch['scale'], rank=rank))
    if any(held.values()):
        raise ValueError('Other LoRA branches')
    group = next(row for row in saved['groups'] if row['file'] == spec['file'])
    (output / spec['file']).parent.mkdir(exist_ok=True)
    (output / spec['file']).unlink(missing_ok=True)
    os.link(folder / spec['file'], output / spec['file'])   # Where the volume cannot link, it is built from the LoRA file.
    return group, modules


@serial_ops()
def _factors(patches, linears):
    """(a, b) of every patch, in the order of the patches. A file is opened once for all of its patches: with many
    LoRAs, opening one anew for every layer took longer than reading them. Each step is a small one on the processor, and
    a team of threads that waits for a busy computer at every step takes far longer than one thread (adaln.serial_ops)."""
    found, files = [None] * len(patches), {}
    for place, patch in enumerate(patches):
        files.setdefault(patch['file'], []).append(place)
    for file, places in files.items():
        with open_tensors(file) as source:
            for place in places:
                patch = patches[place]
                dtype = getattr(torch, linears[patch['target']].get('input_dtype', 'bfloat16'))
                a = source.get_tensor(patch['A']).to(dtype=dtype).clone()
                b = source.get_tensor(patch['B'])
                if patch['split'] is not None:
                    b = b.chunk(3, dim=0)[patch['split']]
                if patch['swap']:
                    b = torch.cat(b.chunk(2, dim=0)[::-1], dim=0)
                b = b.to(dtype=dtype).contiguous().clone()
                if not bool(torch.isfinite(a).all() and torch.isfinite(b).all()):
                    raise ValueError('LoRA contains nonfinite or overflowing factors')
                found[place] = a, b
    return found


def _written(output, label, values):
    """Write one file of the folder; its group row."""
    relative = f'lora/{label}.safetensors'
    destination = output / relative
    destination.parent.mkdir(exist_ok=True)
    temporary = destination.with_suffix('.partial')
    save_file(values, temporary)
    if destination.is_file() and digest(destination) == digest(temporary):
        temporary.unlink()      # left by a removal that stopped, and perhaps still open there: Windows would not replace it
    else:
        temporary.replace(destination)
    return dict(group=f'lora/{label}', file=relative, bytes=destination.stat().st_size, sha256=digest(destination))


def _drop_unreadable(parent):
    """Take the notes that cannot be read out of the folders `prepare_fused` made: it stops at one, every time, and makes
    again what has none. (Its own source names those folders, so it stays as it is.) A file whose own note is lost is made
    again too, so it goes with the note."""
    for note in [*parent.glob('vdn-fp8-lora-*/manifest.json'), *parent.glob('vdn-fp8-lora-*/**/*.lora.json')]:
        try:
            if isinstance(json.loads(note.read_bytes()), dict):
                continue
        except OSError:
            continue        # not readable now is not the same as holding nothing
        except ValueError:
            pass
        if note.name != 'manifest.json':
            note.with_name(note.name[:-len('.lora.json')] + '.safetensors').unlink(missing_ok=True)
        note.unlink(missing_ok=True)


@torch.no_grad()
def prepare(cache, adapters, output_root=None):
    cache = Path(cache).resolve()
    adapters = [row for row in adapters if row['strength'] != 0]
    if not adapters:
        return cache, dict(enabled=False)
    verify_files({'loras': adapters})
    manifest = json.loads((cache / 'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('online_lora'):
        raise ValueError('Select the original model when changing the LoRA combination')
    precision = manifest.get('precision')
    # Low-rank branches run beside the base projection, so they need no change
    # to FP8 or ConvRot int8 weights.
    # The int8 package cannot merge AdaLN projections, full differences, biases or
    # layers outside its linear projections, so those patches alone are skipped and
    # counted by category in the report; every low-rank linear patch still applies.
    skip_modulation = precision == 'int8'
    headed = [row for row in adapters if row.get('heads')]
    if headed and (precision != 'int8' or len(headed) > 1):
        raise ValueError('An acceleration LoRA with output heads of its own needs the int8 model, and is the only one of its kind')
    if precision not in ('fp8', 'int8') or (not skip_modulation and not _supported(adapters, manifest.get('linears', {}), False)):
        # Full-difference, bias and modulation patches retain the existing
        # exact preparation path. Never silently omit an unsupported patch.
        _drop_unreadable(Path(output_root or cache.parent))
        path, report = prepare_fused(cache, adapters, output_root)
        return path, dict(report, mode='fused', reason='Adapter includes non-linear or modulation patches')
    identity = dict(online_lora_folders.builders(cache),
        adapters=[{k: v for k, v in row.items() if k != 'path'} for row in adapters],
        arithmetic=('FP8' if precision == 'fp8' else 'ConvRot int8') + ' base plus independent BF16 low-rank branches')
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    output = Path(output_root or cache.parent) / ('vdn-online-lora-' + key[:24])
    marker = output / 'manifest.json'
    saved = online_lora_folders.manifest(output)
    if saved is not None and saved['lora_identity'] != identity:
        saved = None        # it cannot be read, or tells of other LoRAs: this folder is named by these, and is made again
    # Without a file of its own it is made again: its removal stopped where another program had one of them open.
    if saved is not None and _whole(output, saved):
        place = model_folder.entry(output, cache, identity['source_manifest_sha256'])
        refreshed = saved.get(model_folder.KEY) != place
        saved[model_folder.KEY] = place
        known = model_folder.shared(cache)
        for group in saved['groups']:
            noted = saved['lora_file_stamps'].get(group['file'])
            stamp = model_folder.checked(output, cache, group, noted, known)
            if stamp is not noted:
                saved['lora_file_stamps'][group['file']] = stamp
                refreshed = True
        if refreshed:
            # Noted anew once, rather than hashing the model at every use.
            save(marker, saved, durable=True)
        _tidy(cache, output)
        return output, dict(enabled=True, mode='online', cache_hit=True, **saved['online_lora']['summary'])
    targets = {name: dict(shape=spec['weight_shape']) for name, spec in manifest['linears'].items()}
    groups, skipped = {}, []
    for adapter in adapters:
        listed = interval_heads.factors if adapter.get('heads') else index_adapter
        for patch in listed(adapter, targets, skipped if skip_modulation else None):
            block = (patch['target'].split('.')[1] if patch['target'].startswith('transformer_blocks.') else 'root')
            groups.setdefault(block, []).append(patch)
    if skip_modulation and not groups:
        raise ValueError(INT8_UNMERGEABLE)
    output.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    records, specs, block_bytes = [], {}, {}
    beside = _same_factors(output, identity)
    for block, patches in sorted(groups.items()):
        if beside is not None:
            try:
                group, modules = _take_factors(beside, str(block), patches, output)
            except (OSError, ValueError, KeyError, IndexError, StopIteration):
                beside = None   # Built from the LoRA files from here on.
            else:
                records.append(group)
                specs[str(block)] = dict(file=group['file'], modules=modules)
                block_bytes[str(block)] = beside[1]['online_lora']['block_bytes'][str(block)]
                continue
        values, modules = {}, {}
        for patch, (a, b) in zip(patches, _factors(patches, manifest['linears'])):
            branches = modules.setdefault(patch['target'], [])
            prefix = patch['target'] + '._freevideo_lora.' + str(len(branches))
            values[prefix + '.a'], values[prefix + '.b'] = a, b
            branches.append(dict(scale=patch['scale'], rank=a.shape[0]))
        label = f'{int(block):02d}' if block != 'root' else 'root'
        block_bytes[str(block)] = sum(t.numel() * t.element_size() for t in values.values())
        records.append(_written(output, label, values))
        specs[str(block)] = dict(file=records[-1]['file'], modules=modules)
        del values, a, b
        print(json.dumps(dict(event='lora_prepare', done=len(records), total=len(groups), **EVENT_EXTRA)), flush=True)
    heads = {}
    for adapter in headed:
        records.append(_written(output, 'heads', interval_heads.tensors(adapter)))
        heads['heads'] = dict(adapter['heads'], file=records[-1]['file'])
    verify_files({'loras': adapters})
    root_bytes = block_bytes.get('root', 0)
    summary = dict(targets=sum(len(spec['modules']) for spec in specs.values()),
                   adapter_count=len(adapters), skipped_modulation=sum(1 for c, _ in skipped if c == 'modulation'),
                   skipped=dict(sorted(Counter(c for c, _ in skipped).items())), factor_bytes=sum(block_bytes.values()),
                   root_bytes=root_bytes,
                   max_block_bytes=max((v for k, v in block_bytes.items() if k != 'root'), default=0))
    online = dict(version=1, blocks=specs, block_bytes=block_bytes, summary=summary, **heads)
    records, known = list(manifest['groups']) + records, model_folder.shared(cache)
    save(marker, dict(manifest, source_id=key, groups=records, online_lora=online,
        lora_identity=identity, lora_file_stamps={r['file']: model_folder.stamp(output, cache, r['file'], known) for r in records},
        model_folder=model_folder.entry(output, cache, identity['source_manifest_sha256']),
        total_bytes=manifest['total_bytes'] + sum(r['bytes'] for r in records if r['group'].startswith('lora/'))), durable=True)
    _tidy(cache, output)
    return output, dict(enabled=True, mode='online', cache_hit=False,
                        prepare_seconds=time.perf_counter() - started, **summary)

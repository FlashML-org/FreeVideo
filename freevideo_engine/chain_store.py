"""Versioned workflow snapshots and atomic receipts for background chains."""
from copy import deepcopy
import json
import logging
import math
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import tempfile
import time
import uuid

from . import chain_plan, shared_file
from .chain_errors import BLOCK_FIELDS as BLOCK_ERROR_FIELDS, OUTPUT_FIELDS as OUTPUT_ERROR_FIELDS

ACTIVE = ('queued', 'running', 'cancelling')
CHAIN_STATES = (*ACTIVE, 'cancelled', 'failed', 'interrupted', 'done')
BLOCK_STATES = ('pending', 'queued', 'running', 'done', 'cancelled', 'failed', 'interrupted')
OUTPUT_STATES = ('none', 'pending', 'joining', 'done', 'failed')
# pending: split before the first part; given: the request gave one text per part; none: nothing to split.
SPLIT_STATES = ('pending', 'running', 'done', 'failed', 'given', 'none')
SPLIT_REASONS = {
    'model_missing': 'The prompt model is not installed, so the parts took the sentences of the description in order.',
    'busy': 'The prompt model was busy, so the parts took the sentences of the description in order.',
    'memory': 'There was not enough memory to split the description, so the parts took the sentences of the description in order.',
    'unusable': 'The description could not be split into parts, so the parts took the sentences of the description in order.',
    'unavailable': 'Splitting is not available here, so the parts took the sentences of the description in order.',
    'failed': 'Splitting the description failed, so the parts took the sentences of the description in order.',
}
# What the page adds about a split (record['split']['note']; a version without it ignores the key): the story was spread
# over more parts than it fills, or the description was too long for the prompt model (reason 'failed').
SPLIT_NOTES = {
    'spread': 'The description has fewer events than parts, so some parts let the scene go on.',
    'too_long': 'The description is too long for the prompt model, so the parts took the sentences of the description in order.',
}
# A character's voice in the definitions of "@name" (web/cast_mention.js, agent/drama.py), with the ";" before it.
VOICE_TAG = re.compile(r';\s*<Audio \d+> is its voice(?=\.)|\s*<Audio \d+> is its voice\.')
# Parts one video may be continued through: the first part and seven continuations (fewer with a short part).
MAX_PARTS = chain_plan.MAX_PARTS


def reference(value, queue=False):
    if value is None or isinstance(value, str) and value:
        return value
    if isinstance(value, dict) and set(value) == {'work'}:
        path = value['work']
        if isinstance(path, str) and path and '\x00' not in path:
            posix, windows = PurePosixPath(path), PureWindowsPath(path)
            if (not posix.is_absolute() and not windows.drive and not windows.root
                    and '..' not in posix.parts and '..' not in windows.parts
                    and posix.suffix.lower() == '.mp4'):
                return deepcopy(value)
    if queue and isinstance(value, dict) and set(value) == {'chain', 'block'}:
        if (isinstance(value['chain'], str) and re.fullmatch(r'c-[0-9a-f]{12}', value['chain'])
                and isinstance(value['block'], str) and value['block']):
            return deepcopy(value)
    if queue:
        raise ValueError('References must be block IDs, relative MP4 work paths, or queued chain outputs')
    raise ValueError('References must be block IDs or relative MP4 work paths without ..')


def json_value(value):
    """Only ordinary, finite JSON values may enter durable continuation receipts."""
    if value is None or type(value) in (str, bool, int):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(json_value(item) for item in value)
    if type(value) is dict:
        return all(type(key) is str and json_value(item) for key, item in value.items())
    return False


def validate(payload, *, saved=False):
    if not isinstance(payload, dict):
        raise ValueError('A chain object is required')
    node, prompt = payload.get('node'), payload.get('prompt')
    if not isinstance(node, str) or not node or not isinstance(prompt, dict) or node not in prompt:
        raise ValueError('Node must exist in the prompt')
    if not isinstance(prompt[node], dict) or not isinstance(prompt[node].get('inputs'), dict):
        raise ValueError('Node inputs are required')
    if prompt[node].get('class_type') != 'FreeVideoGenerate':
        raise ValueError('Node must be FreeVideoGenerate')
    extra = payload.get('extra_data', {})
    client = payload.get('client_id')
    if not isinstance(extra, dict) or client is not None and not isinstance(client, str):
        raise ValueError('Invalid extra data or client ID')
    if ('blocks' in payload) == ('seconds' in payload):
        raise ValueError('Specify blocks or seconds, not both')
    queue = payload.get('queue', False)
    if type(queue) is not bool:
        raise ValueError('Queue must be a bool')
    planned = split = None
    join = payload.get('join', 'seconds' in payload)
    if type(join) is not bool:
        raise ValueError('Join must be a bool')
    if 'seconds' in payload:
        # 'after' continues a saved video: the plan then counts the first block as a continuation too.
        source = payload.get('after')
        if source is not None and not isinstance(source, dict):
            raise ValueError('A planned video can only continue a saved work')
        if payload.get('original_audio') is not None:
            from .original_audio_chain import plan as audio_plan, selection_info
            planned = audio_plan(selection_info(payload['original_audio']),
                continued=source is not None,
                **{key: payload[key] for key in ('single', 'max_frames', 'single_limit_seconds', 'block_seconds')
                   if key in payload})
        else:
            planned = chain_plan.plan(payload['seconds'], payload.get('single', False), payload.get('max_frames'),
                                      payload.get('single_limit_seconds'), payload.get('block_seconds'),
                                      continued=source is not None)
        inputs = prompt[node]['inputs']
        text, seed = payload.get('text', inputs.get('text')), payload.get('seed', inputs.get('seed'))
        if not isinstance(text, str):
            raise ValueError('Text must be a string')
        if type(seed) is not int or seed < 0:
            raise ValueError('A nonnegative integer seed is required')
        # Each part plays its own share of the description; one text for all parts replays the story
        # from the start in every part. Without texts the runner splits it before the first part.
        texts = payload.get('texts')
        if texts is not None and (not isinstance(texts, list) or len(texts) != len(planned['blocks'])
                                  or any(not isinstance(row, str) or not row.strip() for row in texts)):
            raise ValueError('Texts must give one description for each planned part')
        rows = [dict(id='b%s' % (index + 1), after='b%s' % index if index else source,
                     frames=row['frames'], text=texts[index] if texts else text, seed=seed + index)
                for index, row in enumerate(planned['blocks'])]
        if len(rows) > 1:
            split = dict(state='given' if texts else 'pending' if text.strip() else 'none', reason=None)
    elif 'texts' in payload:
        raise ValueError('Texts are given with seconds; blocks carry their own text')
    else:
        rows = payload['blocks']
    if not isinstance(rows, list) or not 1 <= len(rows) <= chain_plan.MAX_BLOCKS:
        raise ValueError('A chain requires 1 to %s blocks' % chain_plan.MAX_BLOCKS)
    from .audio_use_request import graph_audio
    from .original_audio import AudioUseError
    if graph_audio(prompt, node) and payload.get('original_audio') is None and (len(rows) != 1 or not isinstance(rows[0], dict)
                                    or any(rows[0].get(k) for k in ('after', 'before'))):
        raise AudioUseError('audio_original_route')
    blocks, ids = [], set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError('A block object is required')
        identity = row.get('id')
        if not isinstance(identity, str) or not identity or identity in ids:
            raise ValueError('Block IDs must be unique strings')
        part = row.get('part', identity)
        if not isinstance(part, str):
            raise ValueError('Block part must be a string')
        after, before = reference(row.get('after'), queue), reference(row.get('before'), queue)
        text, frames = row.get('text'), row.get('frames')
        if not isinstance(text, str):
            raise ValueError('Block text must be a string')
        if type(frames) is not int or frames < 1:
            raise ValueError('Block frames must be a positive integer')
        # A count off the model's grid is not refused: the block has the next count the model makes,
        # and keeps the number it was given.
        from .continuation import used_frames
        requested_frames, frames = frames, used_frames(frames)
        if 'seconds' in row:
            raise ValueError('Use frames for block length')
        seed = row.get('seed') if 'seed' in row else prompt[node]['inputs'].get('seed')
        if type(seed) is not int or seed < 0:
            raise ValueError('A nonnegative integer seed is required')
        if 'seed' not in row:
            seed += index
        for key, supported in (('fill', 'both'), ('context', 'saved')):
            if key in row and row[key] != supported:
                raise ValueError('This version does not support %s other than %s' % (key, supported))
        blocks.append(dict(id=identity, part=part, index=index, after=after, before=before,
                           fill='both', context='saved', inputs=dict(text=text, frames=frames, seed=seed),
                           **(dict(requested_frames=requested_frames) if requested_frames != frames else {}),
                           new_frames=frames - chain_plan.OVERLAP if after or before else frames,
                           state='pending', prompt_id=None, attempts=0, started=None,
                           finished=None, seconds=None, output=None, report_id=None, error=None,
                           fraction=0., remaining_seconds=None, continuation=None,
                           skip_frames=0, skip_audio_samples=0))
        ids.add(identity)
    dependencies = {row['id']: [row[key] for key in ('after', 'before')
                               if isinstance(row[key], str)] for row in blocks}
    visiting, visited = set(), set()
    def visit(identity):
        if identity not in ids:
            raise ValueError('Referenced block must belong to this chain')
        if identity in visiting:
            raise ValueError('Block references cannot contain a cycle or self reference')
        if identity not in visited:
            visiting.add(identity)
            for source in dependencies[identity]:
                visit(source)
            visiting.remove(identity)
            visited.add(identity)
    for identity in ids:
        visit(identity)
    now = time.time()
    record = dict(version=1, id='c-' + uuid.uuid4().hex[:12], node=node, created=now,
                  updated=now, state='queued', client_id=client,
                  snapshot=dict(prompt=deepcopy(prompt), extra_data=deepcopy(extra)), blocks=blocks,
                  plan=planned, join=join, output=None, output_state='pending' if join else 'none',
                  output_error=None, output_blocks=0, split=split)
    if queue:
        record['queue'] = True
    if payload.get('original_audio') is not None:
        from .original_audio_chain import bind
        bind(record, payload['original_audio'])
    try:
        json.dumps(record, allow_nan=False)
    except (ValueError, TypeError, OverflowError) as error:
        raise ValueError('Chain data must be valid JSON') from error
    return record


def leading_blocks(record):
    blocks = []
    for row in record['blocks']:
        if row['state'] != 'done':
            break
        blocks.append(row)
    return blocks


def summary(record):
    blocks = record['blocks']
    current = next((row['id'] for row in blocks if row['state'] in ('queued', 'running')), None)
    return dict({key: deepcopy(record[key]) for key in
                 ('version', 'id', 'node', 'created', 'updated', 'state',
                  'join', 'output', 'output_state', 'output_error', 'output_blocks')},
                output_seams=deepcopy(record.get('output_seams')),
                output_unrepaired=deepcopy(record.get('output_unrepaired')), split=deepcopy(record.get('split')),
                redo_of=deepcopy(record.get('redo_of')),
                **{key: record[key] for key in OUTPUT_ERROR_FIELDS if isinstance(record.get(key), str)},
                count=len(blocks), done=sum(row['state'] == 'done' for row in blocks),
                current=current, elapsed_seconds=sum(row['seconds'] or 0 for row in blocks if row['state'] == 'done'),
                last_report_id=record.get('last_report_id') or next((row['report_id'] for row in reversed(blocks)
                                     if row['report_id'] is not None), None))


def sent_references(record):
    """The media rows in use when the chain was sent, so a page can tell whether they were changed since; None when the
    record cannot say."""
    prompt = record['snapshot']['prompt']
    link = prompt[record['node']]['inputs'].get('media')
    if link is None:
        return []
    try:
        media = prompt[str(link[0])]
        rows = json.loads(media['inputs'].get('assets') or '[]') if media['class_type'] == 'FreeVideoMedia' else None
        return [row for row in rows if row.get('enabled', True)]
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None


def reworks(record):
    """Whether the chain works on a video already made: its second pass, or a region of it drawn again."""
    inputs = record['snapshot']['prompt'][record['node']]['inputs']
    return bool(inputs.get('refine_from') or inputs.get('region_edit'))


def redrawn_from(record):
    """Where the part begins in a video drawn again in a selected area (region_video.seams); nothing for any other chain."""
    asked = record['snapshot']['prompt'][record['node']]['inputs'].get('region_edit')
    if not asked:
        return {}
    from . import region_video
    try:
        return region_video.seams(json.loads(asked) if isinstance(asked, str) else asked)
    except (AttributeError, TypeError, ValueError):
        return {}


def divided(texts):
    """Whether part texts that were given were once divided from one description: every part after the first goes on from the one before."""
    from .prompt_vlm.rules import CONTINUE
    return len(texts) > 1 and all(CONTINUE + ' ' in text for text in texts[1:])


def detail(record):
    value = dict(summary(record), blocks=deepcopy(record['blocks']), plan=deepcopy(record['plan']),
                 references=sent_references(record), reworks=reworks(record),
                 generation_size={key: record['snapshot']['prompt'][record['node']]['inputs'].get(key)
                                  for key in ('width', 'height')})
    texts = [str(row['inputs'].get('text', '')) for row in record['blocks']]
    state = (record.get('split') or {}).get('state')
    if state in ('done', 'failed') or state == 'given' and divided(texts):
        # Split parts repeat words put there by code; the page lists and edits only each part's own. A failed
        # split's blocks hold the sentence fallback, which repeats the opening sentence the same way.
        from .prompt_vlm.rules import own_words
        value['part_words'] = own_words(texts)
    if record.get('original_audio') is not None:
        selected = record['original_audio']
        info = selected['info']
        value['original_audio'] = dict(file=selected['file'], use='original',
            range={key: info[key] for key in ('start_sample', 'end_sample')},
            sample_rate=info['sample_rate'], source_sha256=info['sha256'])
    return value


def save(directory, record):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (record['id'] + '.json')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=directory,
                                         prefix=record['id'] + '.', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(record, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        shared_file.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


# A finished chain keeps its words (every part's text, the plan, the ids of what it made) only this long.
RECORD_RETENTION = 30 * 24 * 3600
# Old records are written over a few at a time, the rest later: many files changed at once look like a program that takes a
# person's files, and one that guards the computer may stop it for that.
FORGET_AT_ONCE, FORGET_AGAIN_SECONDS = 20, 60.


def forget_record(record):
    """What a chain keeps once it is forgotten: its id, state, times and the work ids it made, nothing it was
    asked or told. Pure: the argument is not changed. A forgotten chain is never run or resumed again."""
    blocks = record.get('blocks') if isinstance(record.get('blocks'), list) else []
    made = record.get('output_blocks') if type(record.get('output_blocks')) is int else 0
    outputs = [row['output'] for row in blocks[:made] if isinstance(row, dict) and isinstance(row.get('output'), str)]
    value = dict(version=1, id=record.get('id'), forgotten=True, state=record.get('state'),
                 created=record.get('created'), updated=record.get('updated'),
                 output=record.get('output') if isinstance(record.get('output'), str) else None,
                 segments=outputs)
    return value


def _forgotten(record):
    return (isinstance(record, dict) and record.get('forgotten') is True and record.get('version') == 1
            and isinstance(record.get('id'), str) and re.fullmatch(r'c-[0-9a-f]{12}', record['id']) is not None)


def load_forgotten(directory):
    """The work ids kept by forgotten chains, by chain id: {id: {output, segments}}."""
    found = {}
    for path in Path(directory).glob('c-*.json'):
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if _forgotten(record) and path.stem == record['id']:
            found[record['id']] = dict(output=record['output'],
                                       segments=[row for row in record.get('segments', []) if isinstance(row, str)])
    return found


def old(directory, now, retention=RECORD_RETENTION):
    """What is kept of each finished chain older than the retention whose file still says everything: {id: forget_record}.
    A running chain is never one of them. Nothing is written; that is forget's part."""
    found = {}
    for path in Path(directory).glob('c-*.json'):
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
            if (not isinstance(record, dict) or _forgotten(record) or record.get('state') not in CHAIN_STATES
                    or record.get('state') in ACTIVE or path.stem != record.get('id')):
                continue
            stamp = record.get('updated', record.get('created'))
            if type(stamp) not in (int, float) or stamp > now - retention:
                continue
            found[record['id']] = forget_record(record)
        except (OSError, ValueError, TypeError):
            continue
    return found


def forget(directory, kept):
    """Write one of them over its file; its kept seam sound goes. False: not now, the next start finds it again."""
    try:
        save(directory, kept)
    except (OSError, ValueError, TypeError):
        return False
    remove_leads(directory, kept['id'])
    return True


def purge(directory, now, retention=RECORD_RETENTION):
    """All of them at once. Returns the ids forgotten."""
    return [identity for identity, kept in old(directory, now, retention).items() if forget(directory, kept)]


def remove_leads(directory, identity):
    try:
        for path in Path(directory).glob(identity + '.*.lead.npz'):
            path.unlink(missing_ok=True)
    except OSError:
        logging.warning('[FreeVideo] Chain seam sound could not be removed')


def discard(directory, identity):
    """Remove one chain's record and its kept seam sound."""
    remove_leads(directory, identity)
    try:
        (Path(directory) / (identity + '.json')).unlink(missing_ok=True)
    except OSError:
        logging.warning('[FreeVideo] A chain record could not be removed')


def load_all(directory, limit=200, *, identity=None, visitor=None):
    if identity is not None and (not isinstance(identity, str) or not re.fullmatch(r'c-[0-9a-f]{12}', identity)):
        return []
    records = []
    paths = []
    for path in Path(directory).glob(identity + '.json' if identity is not None else '*.json'):
        try:
            paths.append((path.stat().st_mtime_ns, path))
        except OSError:
            logging.warning('[FreeVideo] Skipping inaccessible chain file: %s', path.name)
    paths.sort(key=lambda row: (row[0], row[1].name), reverse=True)
    for position, (_, path) in enumerate(paths):
        if limit is not None and position >= limit and visitor is None:
            break
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
            if _forgotten(record):
                continue  # kept only for the work ids it names; see load_forgotten
            if not isinstance(record, dict) or record.get('version') != 1:
                raise ValueError('Unsupported chain version')
            identity = record.get('id')
            if not isinstance(identity, str) or not re.fullmatch(r'c-[0-9a-f]{12}', identity) or path.stem != identity:
                raise ValueError('Invalid chain ID')
            for key, value in dict(plan=None, join=False, output=None, output_state='none', output_error=None).items():
                record.setdefault(key, value)
            if type(record['join']) is not bool or record['output_state'] not in OUTPUT_STATES:
                raise ValueError('Invalid chain output state')
            if any(record[key] is not None and not isinstance(record[key], str) for key in ('output', 'output_error')):
                raise ValueError('Invalid chain output')
            # The readable failure sentences are only words for the page: a malformed one is dropped, not the chain.
            for row in (record, *(row for row in record.get('blocks') or () if isinstance(row, dict))):
                for key in OUTPUT_ERROR_FIELDS if row is record else BLOCK_ERROR_FIELDS:
                    if key in row and not isinstance(row[key], str):
                        row.pop(key)
            record.setdefault('output_blocks', len(record['blocks']) if record['output_state'] == 'done' else 0)
            if (type(record['output_blocks']) is not int or not 0 <= record['output_blocks'] <= len(record['blocks'])
                    or record['output'] is None and record['output_blocks'] != 0):
                raise ValueError('Invalid chain output block count')
            if ('output_parts' in record) != ('output_short' in record):
                raise ValueError('Invalid output lineage')
            if 'output_parts' in record and (type(record['output_parts']) is not int or record['output_parts'] < 1
                                               or type(record['output_short']) is not bool):
                raise ValueError('Invalid output lineage')
            split = record.setdefault('split', None)
            if split is not None and (not isinstance(split, dict) or not {'state', 'reason'} <= set(split)
                                      or split['state'] not in SPLIT_STATES
                                      or split['reason'] is not None and split['reason'] not in SPLIT_REASONS):
                raise ValueError('Invalid chain split')
            if split is not None and split.get('note') not in (None, *SPLIT_NOTES):
                split.pop('note')  # Only words for the page: an unknown one is dropped, not the chain.
            if split is not None and split['state'] == 'running':
                split['state'] = 'pending'  # Stopped while splitting: split again when resumed.
            seams = record.get('output_seams')
            if seams is not None and (not isinstance(seams, dict) or set(seams) != {'expected', 'kept'}
                                      or any(type(value) is not int or value < 0 for value in seams.values())):
                raise ValueError('Invalid chain seam count')
            unrepaired = record.get('output_unrepaired')
            if unrepaired is not None and (not isinstance(unrepaired, list) or any(
                    not isinstance(row, dict) or set(row) != {'index', 'reason'}
                    or type(row['index']) is not int or row['index'] < 1
                    or not isinstance(row['reason'], str) or not 0 < len(row['reason']) <= 80
                    for row in unrepaired)):
                raise ValueError('Invalid chain seam list')
            redo = record.get('redo_of')
            if redo is not None and (not isinstance(redo, dict) or set(redo) != {'chain', 'block'}
                                     or not isinstance(redo['chain'], str)
                                     or not re.fullmatch(r'c-[0-9a-f]{12}', redo['chain'])
                                     or not isinstance(redo['block'], str) or not redo['block']):
                raise ValueError('Invalid chain redo source')
            if record.get('join_final_state', 'done') not in ('done', 'cancelled', 'failed', 'interrupted'):
                raise ValueError('Invalid chain join final state')
            if record['plan'] is not None:
                planned = record['plan']
                # The plan was made for a device limit that is not kept; only its shape is checked.
                if (not isinstance(planned, dict) or not json_value(planned) or type(planned.get('single')) is not bool
                        or any(type(planned.get(key)) is not int or planned[key] < 0 for key in ('frames', 'hide_frames'))):
                    raise ValueError('Invalid chain plan')
            for row in record['blocks']:
                if 'frames' not in row['inputs'] and 'seconds' in row['inputs']:
                    # Step-one receipts used seconds. Preserve their effective
                    # geometry and results while exposing the new block contract.
                    from .geometry import geometry
                    context = row.get('context', {})
                    if not isinstance(context, dict) or context.get('source', 'tail') not in ('tail', 'frames'):
                        raise ValueError('Invalid legacy block context')
                    row['inputs']['frames'] = geometry(seconds=row['inputs'].pop('seconds'))['frames']
                    row.update(part=row['id'], before=None, fill='both', context='saved',
                               fraction=1. if row['state'] == 'done' else 0., remaining_seconds=None,
                               continuation=None, skip_frames=0, skip_audio_samples=0)
            snapshot = record['snapshot']
            normalized = validate(dict(node=record['node'], client_id=record['client_id'], **snapshot,
                queue=record.get('queue', False), blocks=[{key: row[key] for key in ('id', 'part', 'after', 'before', 'fill', 'context')}
                        | row['inputs']
                        for row in record['blocks']], join=record['join'],
                **({'original_audio': record['original_audio']} if 'original_audio' in record else {})), saved=True)
            if record['state'] not in CHAIN_STATES:
                raise ValueError('Invalid chain state')
            for row, clean in zip(record['blocks'], normalized['blocks']):
                if record.get('original_audio') is not None and row.get('original_audio') != clean['original_audio']:
                    raise ValueError('Invalid original audio block range')
                row.setdefault('new_frames', clean['new_frames'])
                if type(row['new_frames']) is not int or row['new_frames'] != clean['new_frames']:
                    raise ValueError('Invalid block new frame count')
                if row['state'] not in BLOCK_STATES or row['index'] != clean['index']:
                    raise ValueError('Invalid block state or index')
                if type(row['attempts']) is not int or row['attempts'] < 0:
                    raise ValueError('Invalid attempt count')
                for key in ('started', 'finished', 'seconds'):
                    value = row[key]
                    if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
                        raise ValueError('Invalid block timing')
                for key in ('prompt_id', 'output', 'report_id', 'error'):
                    if row[key] is not None and not isinstance(row[key], str):
                        raise ValueError('Invalid block result')
                if (type(row['fraction']) not in (int, float) or not 0 <= row['fraction'] <= 1
                        or row['remaining_seconds'] is not None and
                        (type(row['remaining_seconds']) not in (int, float)
                         or not math.isfinite(row['remaining_seconds']) or row['remaining_seconds'] < 0)):
                    raise ValueError('Invalid block progress')
                if not json_value(row['continuation']) or any(
                        type(row[key]) not in (int, float) or not math.isfinite(row[key]) or row[key] < 0
                        for key in ('skip_frames', 'skip_audio_samples')):
                    raise ValueError('Invalid continuation receipt')
                if row['state'] != 'pending' and (not row['prompt_id'] or row['attempts'] == 0):
                    raise ValueError('Submitted blocks require a prompt ID and attempt')
                if row['state'] == 'done' and (row['seconds'] is None or row['finished'] is None):
                    raise ValueError('Completed blocks require timing')
            for key in ('created', 'updated'):
                if type(record[key]) not in (int, float) or not math.isfinite(record[key]):
                    raise ValueError('Invalid chain timestamp')
            if visitor is not None:
                visitor(record)
            if limit is None or position < limit:
                records.append(record)
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            # Keep the file for inspection; never log its workflow or sentences.
            logging.warning('[FreeVideo] Skipping invalid chain file: %s', path.name)
    return records

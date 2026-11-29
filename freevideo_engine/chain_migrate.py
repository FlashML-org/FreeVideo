"""An old chain record read as a generate request: the record keeps the ComfyUI graph it was
submitted with (record['snapshot']['prompt']); this reads it back with spec.from_comfy, in memory. The file on disk is
never rewritten.

What a chain was made with comes from two places: the graph gives the size, quality, pictures, LoRAs and the whole
description; each part's own words, length and seed are in its block (record['blocks'][i]['inputs']), since the page
split the chain before it was submitted. A request has one seed, so a chain of several parts is a remake with the same
settings, seeded by its first part, and is said to differ from the original; a chain of one
part that continues nothing is the same request and can be made again bit for bit on the same machine.

migrate(record) -> dict(state, request, exact, notes, missing, open_in_comfy, reason):
  state 'ready'          request is a valid generate request
        'open_in_comfy'  the generator is fed by nodes FreeVideo cannot read; open_in_comfy names them
        'unreadable'     the record kept no generation settings that can be read; reason says so (never guessed)
"""
import re

from . import chain_plan

# A work's file in the output folder: FreeVideo/<day>/<id>/video.mp4 is the library's <day>/<id>.
WORK_FILE = re.compile(r'^FreeVideo/(\d{4}-\d{2}-\d{2})/([0-9a-f]{32})/[^/]+\.mp4$')
MAX_PART_PROMPTS = 5

UNREADABLE = ('This video kept no readable generation settings, so it cannot be generated again.',
              '这个视频没有保存可读取的生成设置，无法重新生成。')
UNSUPPORTED = ('This version no longer accepts this video\'s settings as they are (for example, it is longer than one '
               'generation allows), so it cannot be generated again exactly as before.',
               '当前版本不再按原样接受这个视频的设置（例如时长超过单次生成的上限），无法按原样重新生成。')
DIFFERENT = ('Each part had its own seed. Generated again from the first part\'s seed, the result will differ from the original.',
             '各段的种子不同；按第一段的种子重新生成，结果会与原视频不同。')


def work_of(path):
    """The library id of a work file named by its output path, or None."""
    found = WORK_FILE.match(str(path or '').replace('\\', '/'))
    return '%s/%s' % found.groups() if found else None


def _unreadable(error=None, words=UNREADABLE):
    return dict(state='unreadable', request=None, exact=False, notes=[], missing=[], open_in_comfy=[],
                reason=dict(en=words[0], zh=words[1]), **({'detail': str(error)} if error else {}))


def migrate(record, *, resolve=None, work=work_of):
    """The generate request an old chain record stands for. ``resolve(file)`` brings a picture of ComfyUI's input
    folder into the library (None: missing), as spec.from_comfy takes it; ``work(path)`` names the library work of a
    video the chain continued (None: kept as a note)."""
    from .agent import schema as contract
    from .agent.spec import SpecError
    from .agent.spec_comfy import OPEN_IN_COMFY, OpenInComfy, from_comfy
    snapshot = record.get('snapshot') if isinstance(record, dict) else None
    blocks = record.get('blocks') if isinstance(record, dict) else None
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('prompt'), dict) or not isinstance(blocks, list) or not blocks:
        return _unreadable()
    try:
        read = from_comfy(snapshot['prompt'], resolve=resolve)
    except OpenInComfy as error:
        return dict(state='open_in_comfy', request=None, exact=False, notes=[], missing=[],
                    open_in_comfy=list(error.nodes), reason=dict(en=OPEN_IN_COMFY[0], zh=error.message_zh))
    except (SpecError, ValueError, TypeError, KeyError) as error:
        return _unreadable(error)
    request, notes = dict(read['request']), []
    # The graph's own length, seed and continuation are the template's, not the chain's: the blocks have them.
    notes += [note for note in read['notes'] if not set(note) & {'continue_from', 'frames'}]
    ordered = sorted(blocks, key=lambda row: row.get('index', 0) if isinstance(row, dict) else 0)
    try:
        parts = [row['inputs'] for row in ordered]
        texts = [str(part['text']) for part in parts]
        frames = [int(part['frames']) for part in parts]
        seeds = [int(part['seed']) for part in parts]
        new = [int(row.get('new_frames', part['frames'])) for row, part in zip(ordered, parts)]
    except (KeyError, TypeError, ValueError) as error:
        return _unreadable(error)
    first = ordered[0]
    request['seed'] = seeds[0]
    if len(parts) == 1:
        request['seconds'] = frames[0] / chain_plan.FPS
        request['prompt'] = texts[0] or request['prompt']
    else:
        request['seconds'] = sum(new) / chain_plan.FPS
        if len(parts) <= MAX_PART_PROMPTS and all(text.strip() for text in texts):
            request['part_prompts'] = texts
        else:
            # More parts than a request names, or a part without words: the whole description stands, and each part's
            # words are kept for the page to show.
            notes.append(dict(part_texts=texts))
        if len(set(seeds)) > 1:
            notes.append(dict(seeds_differ=True, en=DIFFERENT[0], zh=DIFFERENT[1]))
    # Where the chain began and ended: a video of the library, another chain's output, or none.
    continued = False
    for key, name in (('after', 'continue_from'), ('before', 'continue_to')):
        source = first.get(key) if key == 'after' else ordered[-1].get(key)
        if isinstance(source, dict) and 'work' in source:
            continued = True
            library = work(source['work']) if key == 'after' and work else None
            if library:
                request['continue_from'] = {'library': library}
                # A continuation takes only references; its first and last frames came from the video.
                media = request.get('media')
                if isinstance(media, dict):
                    media = {k: v for k, v in media.items() if k == 'references'}
                    if media:
                        request['media'] = media
                    else:
                        request.pop('media', None)
            else:
                notes.append({name: source['work']})
        elif isinstance(source, dict) and 'chain' in source:
            continued = True
            notes.append({name: dict(source)})
    # Bit for bit only for one part joined to nothing: continue_to (before) has no field in a request either.
    exact = len(parts) == 1 and not continued
    try:
        contract.validate_job(request, local=True)
    except Exception as error:  # A record whose values the request no longer takes (too long, say) is said, not guessed.
        return _unreadable(error, UNSUPPORTED)
    return dict(state='ready', request=request, exact=exact, notes=notes, missing=read['missing'], open_in_comfy=[],
                reason=None)

"""A work's own recipe: how it was made, kept beside the video so the same request can be sent again.

recipe.json in the work's folder, in the project file's recipe format (project_file.recipe):
- request: the task request the work was submitted with ({"v": 1, "kind", "params"}), its seed fixed and every
  reference to another job replaced by the saved work that job made, so sending it again unchanged asks for the
  same video;
- run: what the engine was started with, without file locations: two runs of one request have the same run;
- resolved, models, loras, engine, machine, inputs, output: what the run recorded (project_export);
- card: the ordinal of the card it ran on, as nvidia-smi numbers this computer's cards (never the card's name or
  serial): the same request samples differently on another card, so two runs are compared only on the same card.

It holds no location on this computer: a picture or clip the request named by its path is written by content,
{sha256, name, bytes} (the file's own name, no folder), and its path is kept apart in recipe.local.json beside it,
which only making the work again on this computer reads: no route answers it, and no export, report or share takes it.

Both are new files: a version that does not know them never reads them, and deleting the work removes them with the
folder. Writing it never starts a generation, never changes the video and never fails the job that made the work.
"""
import copy
import json
import logging
import threading

from . import project_export as pe, project_file as pf, shared_file, video_request

NAME = pe.RECIPE_NAME
LOCAL_NAME = 'recipe.local.json'
LOCAL_FORMAT = 'freevideo-recipe-local'
MAX_BYTES = 4 << 20
# The fields of a queue job's generate request that are settings of the video; the rest say how to queue it. Each is
# written when the request holds it with a value other than its default (False, or True for add_trigger_words).
SETTINGS = ('first_frame_reference', 'part_prompts', 'label', 'project', 'allow_empty_prompt', 'single',
            'block_seconds')
DEFAULT_TRUE = ('add_trigger_words',)
_writes = threading.Lock()


class Unresolved(ValueError):
    """The request names a job whose result is not known here, so it cannot be written to stand alone."""


# ----- the request ------------------------------------------------------------------------------------------------

def _stand_alone(value, work_of, notes, where):
    """``value`` with each {'from_job': id} replaced by {'library': the work that job saved}."""
    if isinstance(value, list):
        return [_stand_alone(item, work_of, notes, '%s/%d' % (where, index)) for index, item in enumerate(value)]
    if not isinstance(value, dict):
        return value
    result = {key: _stand_alone(item, work_of, notes, '%s/%s' % (where, key)) for key, item in value.items()
              if key != 'from_job'}
    if 'from_job' in value:
        work = work_of(value['from_job']) if work_of else None
        if work is None:
            # The media of a job that saved no work (an imported picture, a job since removed): kept as it is, and
            # said, since the request then still needs that job.
            result['from_job'] = value['from_job']
            notes.append(dict(needs_job=where))
        else:
            result['library'] = work
    return result


def task_request(spec, *, work_of=None, text_of=None):
    """(task request document, notes) for a queue job's normalized generate request (agent/spec.normalize).

    work_of(job id) -> the saved work that job made, or None; text_of(job id) -> the prompt text that job wrote.
    The document holds settings only: nothing of how the job was queued (after, takes, force_regenerate). Raises
    Unresolved when the prompt or the preview it continues comes from a job that cannot be resolved."""
    if not isinstance(spec, dict) or spec.get('kind') != 'generate':
        raise Unresolved('not a generate request')
    notes = []
    if spec.get('refine_from'):
        ref = spec['refine_from']
        work = ref.get('library') or (work_of(ref.get('from_job')) if work_of else None)
        if not isinstance(work, str):
            raise Unresolved('the preview this continues')
        params = dict(work=work)
        for key in ('label', 'project'):
            if spec.get(key) is not None:
                params[key] = copy.deepcopy(spec[key])
        return dict(v=1, kind='refine', params=params), notes
    prompt = spec.get('prompt')
    if isinstance(prompt, dict):
        from .canvas_words import written_for
        written = text_of(prompt.get('from_job')) if text_of else None
        prompt = written_for(spec, written) if isinstance(written, str) else written
    if not isinstance(prompt, str):
        raise Unresolved('the prompt')
    params = dict(prompt=prompt, width=spec['width'], height=spec['height'], seconds=spec['seconds'], seed=spec['seed'])
    if video_request.named(spec):       # another model: its level and its steps, and none of the ways that are H3's
        params.update(video_model=spec['video_model'], quality=spec.get('quality') or 'light', sampling=dict(base_steps=spec['base_steps']))
        media = _stand_alone(spec.get('media') or {}, work_of, notes, '/media')
        params.update({**({'media': media} if media else {}), **{key: copy.deepcopy(spec[key]) for key in ('label', 'project', 'allow_empty_prompt', 'fps') if spec.get(key) not in (None, False)}})
        return dict(v=1, kind='video', params=params), notes
    # The level by its name when the plan is that level's own; any other plan by its steps.
    plan = dict(two_pass=spec['two_pass'], base_steps=spec['base_steps'], refine_steps=spec['refine_steps'])
    try:
        from .agent import schema, spec as specs
        # The quality levels, and the fastest mode where this version has it (a level of its own, not of the table).
        fast = getattr(schema, 'FAST', None)
        named = spec.get('quality') in specs.QUALITY or (fast is not None and spec.get('quality') == fast)
    except Exception:  # noqa: BLE001 - without the levels table every plan is written by its steps
        specs, fast, named = None, None, False
    if named:
        params.update(specs.said_as_made(spec['quality']))
    else:
        params['sampling'] = plan
    if specs is not None and not (fast is not None and spec.get('quality') == fast):
        again = specs.sampling(params, ours=True)
        for key in ('two_pass', 'base_steps', 'refine_steps', 'step_cache', 'upscale_factor'):
            if again.get(key) != spec.get(key):
                # A plan the request cannot say (a level changed since, a cache with custom steps): said, never guessed.
                notes.append(dict(sampling={key: spec.get(key)}))
    if spec.get('preview'):
        params['preview'] = True
    media = _stand_alone(spec.get('media') or {}, work_of, notes, '/media')
    if media:
        params['media'] = media
    if spec.get('loras'):
        params['loras'] = [dict(name=row['name'], strength=row.get('strength', 1.)) for row in spec['loras']
                           if row.get('enabled', True)]
    if spec.get('continue_from'):
        params['continue_from'] = _stand_alone(spec['continue_from'], work_of, notes, '/continue_from')
    for key in SETTINGS:
        if spec.get(key) not in (None, False):
            params[key] = copy.deepcopy(spec[key])
    for key in DEFAULT_TRUE:
        if spec.get(key) is False:
            params[key] = False
    return dict(v=1, kind='video', params=params), notes


ASPECTS = ('16:9', '9:16', '1:1', '4:3', '3:4', '21:9', '2:3', '3:2')


def aspect_of(width, height):
    """The page's aspect button for a size: the named one it rounds to (sides are multiples of 32, so 1344x768 is 16:9 and
    896x576 is 3:2, 3.7 % off, the most at the sizes the page offers), else the size itself as W:H in lowest terms."""
    import math
    def off(name):
        a, b = map(int, name.split(':'))
        return abs(math.log(width * b / (height * a)))
    name = min(ASPECTS, key=off)
    if off(name) < .04:
        return name
    common = math.gcd(width, height) or 1
    return '%d:%d' % (width // common, height // common)


def _previewed(quality, factor):
    """The level a preview is of: a preview of an earlier version was sampled for 2x whatever its level, so as Light."""
    from . import tiers
    if quality in tiers.TIERS and tiers.TIERS[quality]['two_pass'] and tiers.TIERS[quality]['upscale'] != factor:
        return next((name for name, row in tiers.TIERS.items() if row['two_pass'] and row['upscale'] == factor), quality)
    return quality


def card_settings(document):
    """A canvas shot card's settings for "reuse settings" (app/API.md, Cards: the request's own names), from a recipe's
    request and the values its run resolved; None for a second pass, which has no settings of its own. References are
    not settings (links make them), so media is left out."""
    request = (document or {}).get('request') or {}
    params, resolved = request.get('params') or {}, (document or {}).get('resolved') or {}
    if request.get('kind') != 'video' or not isinstance(params.get('prompt'), str):
        return None
    settings = {key: params[key] for key in ('prompt', 'seconds', 'seed', 'width', 'height', 'first_frame_reference',
                                             'single', 'block_seconds') if params.get(key) is not None}
    if isinstance(params.get('width'), int) and isinstance(params.get('height'), int):
        settings['aspect'] = aspect_of(params['width'], params['height'])
    sampling = params.get('sampling') or {}
    two_pass = sampling.get('two_pass', resolved.get('two_pass'))
    if params.get('quality'):
        settings['quality'] = params['quality'] if not params.get('preview') or not resolved.get('two_pass') else \
            _previewed(params['quality'], resolved.get('upscale_factor') or 2)
        if two_pass is None:
            try:
                from .agent.spec import QUALITY
                two_pass = QUALITY[params['quality']][0]
            except (ImportError, KeyError, IndexError, TypeError):
                pass
    else:
        for key in ('base_steps', 'refine_steps'):
            if sampling.get(key) is not None:
                settings[key] = sampling[key]
        if resolved.get('step_cache'):
            settings['step_cache'] = resolved['step_cache']
        if resolved.get('upscale_factor') not in (None, 2, 2.):
            settings['upscale_factor'] = '%g' % resolved['upscale_factor']
    settings['pass'] = 'preview' if params.get('preview') else 'on' if two_pass is not False else 'off'
    if params.get('loras'):
        settings['loras'] = [dict(name=row['name'], strength=row.get('strength', 1.), enabled=True)
                             for row in params['loras'] if isinstance(row, dict) and isinstance(row.get('name'), str)]
    return settings

# ----- the file ---------------------------------------------------------------------------------------------------

class MediaMissing(ValueError):
    """A file the recipe names by content is not on this computer as it was (gone, or changed since)."""
    def __init__(self, name):
        super().__init__('A file of the recipe is missing or changed: %s' % name)
        self.name = name


def _media_items(params):
    """Every media item of a request's params, in place: first, last, middle[], references[]."""
    media = params.get('media') if isinstance(params.get('media'), dict) else {}
    for role in ('first', 'last'):
        if isinstance(media.get(role), dict):
            yield media[role]
    for role in ('middle', 'references'):
        for item in media.get(role) if isinstance(media.get(role), list) else ():
            if isinstance(item, dict):
                yield item


def by_content(request):
    """(request, {sha256: path}): each media item that names a file by its path names it by content instead,
    {sha256, name, bytes}; the paths come back separately for recipe.local.json. A path that is no longer a file
    keeps only its name and is said in the item (missing)."""
    request = copy.deepcopy(request)
    paths = {}
    from pathlib import Path
    for item in _media_items((request or {}).get('params') or {}):
        if not isinstance(item.get('path'), str):
            continue
        source = Path(item.pop('path'))
        item['name'] = source.name
        try:
            item['sha256'] = pf.file_sha256(source)
            item['bytes'] = source.stat().st_size
            paths[item['sha256']] = str(source)
        except OSError:
            item['missing'] = True
    return request, paths


def local_paths(output_root, library_id):
    """{sha256: path} kept for making the work again on this computer; {} when there is none."""
    try:
        path = pe.work_folder(output_root, library_id) / LOCAL_NAME
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return {}
        value = json.loads(path.read_text('utf-8'))
        paths = value.get('paths') if isinstance(value, dict) and value.get('format') == LOCAL_FORMAT else None
        return {key: item for key, item in paths.items() if pf.SHA256.fullmatch(key) and isinstance(item, str)} \
            if isinstance(paths, dict) else {}
    except (pe.ExportError, OSError, ValueError):
        return {}


def with_local_files(request, paths):
    """The request with each media item named by content back on its file of this computer: the kept path when the
    file there still has that content. Raises MediaMissing (with the file's name) otherwise; another file is never
    put in its place."""
    request = copy.deepcopy(request)
    for item in _media_items(request.get('params') or {}):
        if item.get('missing') is True and 'sha256' not in item:
            # Already gone when the recipe was written: only its name is known.
            raise MediaMissing(item.get('name') or 'file')
        if 'sha256' not in item or any(key in item for key in ('file', 'library', 'from_job', 'path')):
            continue
        path = paths.get(item['sha256'])
        try:
            same = isinstance(path, str) and pf.file_sha256(path) == item['sha256']
        except OSError:
            same = False
        if not same:
            raise MediaMissing(item.get('name') or item['sha256'][:12])
        for key in ('sha256', 'name', 'bytes', 'missing'):
            item.pop(key, None)
        item['path'] = path
    return request


def read(output_root, library_id):
    """The recipe kept with a saved work, or None (no such work, none kept, or not a recipe this version reads)."""
    try:
        path = pe.work_folder(output_root, library_id) / NAME
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        document = json.loads(path.read_text('utf-8'))
        if not isinstance(document, dict):
            return None
        pf.migrate(document, 'recipe')
        request = document.get('request')
        if not isinstance(request, dict) or not isinstance(request.get('params'), dict):
            return None
        return document
    except (pe.ExportError, pf.ProjectError, OSError, ValueError):
        return None


CARDS_SECONDS = 600
_cards = dict(at=None, ordinals={})
_cards_lock = threading.Lock()


def _ordinals():
    """{card id: nvidia-smi ordinal}, asked at most every CARDS_SECONDS (the cards of a computer rarely change). An
    empty answer (nvidia-smi failed or timed out) is not kept: the next recipe asks again, so a passing failure does
    not leave recipes without their card, which would let a gate compare runs of two cards. While the list is being
    asked, other recipes wait for it (once per CARDS_SECONDS)."""
    import time
    with _cards_lock:
        now = time.monotonic()
        if _cards['at'] is None or now - _cards['at'] > CARDS_SECONDS:
            from .gpu_pool import enumerate_devices
            ordinals = {device.uuid: device.index for device in enumerate_devices()}
            if not ordinals:
                return {}
            _cards.update(at=now, ordinals=ordinals)
        return dict(_cards['ordinals'])


def card_of(folder):
    """The ordinal of the card a work ran on (nvidia-smi's index of the card its run recorded), or None."""
    try:
        report = json.loads((folder / 'video.request.json').read_text('utf-8'))
        uuid = (report.get('gpu_card') or {}).get('gpu_uuid') or (report.get('runtime_hardware') or {}).get('gpu_uuid')
        if not isinstance(uuid, str) or not uuid.startswith('GPU-'):
            return None
        return _ordinals().get(uuid)
    except Exception:  # noqa: BLE001 - no record, no nvidia-smi (a Mac): the card is not known
        return None


def build(output_root, library_id, request, *, notes=(), parts=None, source='request', card=None):
    """The recipe of a saved work for the request it was made from: the request as given, the rest from the run's
    own record. A work whose run left no record (a video joined from parts) still gets its request and its hash."""
    folder = pe.work_folder(output_root, library_id)
    notes = list(notes)
    try:
        document, _ = pe.recipe_from_work(output_root, library_id, rehash=False)
        document['request'] = copy.deepcopy(request)
        document['source'] = source
    except pe.ExportError as error:
        notes.append(dict(record=error.code))
        output = 'media/%s.mp4' % pf.file_sha256(folder / 'video.mp4')
        document = pf.recipe(request, output=dict(media=output), work=library_id, source=source)
    if notes:
        document['notes'] = notes
    if parts:
        document['parts'] = list(parts)
    card = card_of(folder) if card is None else card
    if card is not None:
        document['card'] = card
    return document


def _write_beside(folder, files):
    """Write {name: document} into a work's folder, only while the work is still there.

    Under the library's delete lock (comfy_library._PENDING, which a delete holds from its checks to moving the folder
    into the trash), so a delete either comes first, and nothing is written (the folder is never made again), or comes
    after, and the recipe goes with the work like any file FreeVideo writes there (comfy_library._OWNED_FILE). Each file
    is written to name.<8 letters>.tmp beside it and renamed over, so no half file is ever read.
    Returns whether the files were written."""
    import os
    import secrets
    import string
    from .comfy_library import _PENDING
    with _PENDING:
        if not (folder / 'video.mp4').is_file() or (folder / NAME).exists() or (folder / NAME).is_symlink():
            return False
        for name, document in files.items():
            text = json.dumps(document, ensure_ascii=False, indent=1, sort_keys=True, allow_nan=False) + '\n'
            temporary = folder / ('%s.%s.tmp' % (name, ''.join(secrets.choice(string.ascii_lowercase) for _ in range(8))))
            try:
                with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600),
                          'w', encoding='utf-8') as stream:
                    stream.write(text)
                    stream.flush()
                    os.fsync(stream.fileno())
                shared_file.replace(temporary, folder / name)
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
        return True


def keep(output_root, library_id, request, *, notes=(), parts=None, source='request'):
    """Write the work's recipe unless it already has one (a result used again keeps the recipe it was made with).
    Returns the document written, or None."""
    folder = pe.work_folder(output_root, library_id)
    path = folder / NAME
    if path.exists() or path.is_symlink():
        return None
    # The card is found before the lock, so a slow nvidia-smi holds up no other work's recipe.
    card = card_of(folder)
    with _writes:
        if path.exists() or path.is_symlink():
            return None
        request, paths = by_content(request)
        document = build(output_root, library_id, request, notes=notes, parts=parts, source=source, card=card)
        # recipe.local.json first: a recipe on disk never names content whose file this computer cannot find again.
        files = {LOCAL_NAME: dict(format=LOCAL_FORMAT, v=1, work=library_id, paths=paths)} if paths else {}
        files[NAME] = document
        if not _write_beside(folder, files):
            return None
    return document


def remember(output_root, row, *, work_of=None, text_of=None, wait=False):
    """After a generate job of the queue succeeded: keep the recipe of the work it saved. The request is taken from
    the job now; the files are read on a thread of their own, so the queue never waits for a hash. Never raises:
    a work without a recipe is still a work. Returns the thread (joined already with ``wait``), or None."""
    try:
        result = row.get('result') or {}
        library_id = result.get('library_id')
        if row.get('kind') != 'generate' or not isinstance(library_id, str) or result.get('reused'):
            return None
        request, notes = task_request(row['spec'], work_of=work_of, text_of=text_of)
        parts = [block.get('library_id') for block in result.get('blocks') or []
                 if isinstance(block, dict) and isinstance(block.get('library_id'), str)]
        parts = parts if len(parts) > 1 else None
    except Exception as error:  # noqa: BLE001
        logging.info('[FreeVideo] No recipe was kept for a finished job (%s).', type(error).__name__)
        return None

    def write():
        try:
            keep(output_root, library_id, request, notes=notes, parts=parts)
        except Exception as error:  # noqa: BLE001 - only the kind of failure is logged, nothing of the request
            logging.info('[FreeVideo] No recipe was kept for a finished job (%s).', type(error).__name__)

    thread = threading.Thread(target=write, name='freevideo-recipe', daemon=True)
    thread.start()
    if wait:
        thread.join()
    return thread


# ----- older works: the graph their video keeps ------------------------------------------------------------------

def converted(output_root, library_id, *, input_root=None):
    """(recipe document, answer) for a saved work made before recipes, from the ComfyUI graph its video or folder
    keeps (restore.restore_work, the same reader as dropping the video on the page). The document is None when the
    graph cannot be read as a request; the answer says why (restore's state and reason). The request carries the
    reader's notes, and the input pictures are named as the graph names them, files of the input folder."""
    try:
        from . import restore
    except ImportError:
        return None, dict(state='unavailable')
    answer = restore.restore_work(library_id, output_root=output_root, input_root=input_root)
    if answer.get('state') != 'ready' or not isinstance(answer.get('request'), dict):
        return None, answer
    params = {key: value for key, value in answer['request'].items() if key not in ('kind', 'force_regenerate')}
    request = dict(v=1, kind='video', params=params)
    notes = [dict(converted=dict(reader=answer.get('version')))] + list(answer.get('notes') or [])
    if answer.get('missing'):
        notes.append(dict(missing=answer['missing']))
    if answer.get('repaired'):
        notes.append(dict(repaired=answer['repaired']))
    return build(output_root, library_id, request, notes=notes, source='converted'), answer


def for_work(output_root, library_id, *, input_root=None):
    """The recipe of a saved work: the one kept with it; else, for an older work, the one converted from the graph its
    video keeps, which is then kept beside it (a new file) so it reads the same next time; else the one put together
    from its run's record, not kept. None when there is none (an import, a video that keeps nothing)."""
    document = read(output_root, library_id)
    if document is not None:
        return document
    document, _ = converted(output_root, library_id, input_root=input_root)
    if document is not None:
        folder = pe.work_folder(output_root, library_id)
        with _writes:
            if not ((folder / NAME).exists() or (folder / NAME).is_symlink()):
                document['request'], paths = by_content(document['request'])
                files = {LOCAL_NAME: dict(format=LOCAL_FORMAT, v=1, work=library_id, paths=paths)} if paths else {}
                files[NAME] = document
                _write_beside(folder, files)
        return read(output_root, library_id) or document
    try:
        document, _ = pe.recipe_from_work(output_root, library_id, rehash=False)
        return document
    except pe.ExportError:
        return None


# ----- two runs of one request ------------------------------------------------------------------------------------

def same_run(first, second):
    """Whether two recipes are two runs of the same thing: [] when the engine was started with the same arguments on
    the same inputs, models, engine and machine; else what differs, as [{'what', 'name', 'first', 'second'}].
    Only then are the two videos expected to be the same bit for bit."""
    differences = []

    def differ(what, name, a, b):
        if a != b:
            differences.append(dict(what=what, name=name, first=a, second=b))

    def by_name(rows):
        return {row.get('name'): row.get('sha256') or row.get('git_blob') for row in rows or [] if isinstance(row, dict)}

    if first.get('card') is not None and second.get('card') is not None and first['card'] != second['card']:
        # Another card samples differently: two runs on different cards are not compared (see cross_card).
        differences.append(dict(what='card', name='ordinal', first=first['card'], second=second['card']))
    sources = [(doc.get('resolved') or {}).get('continuation_source') for doc in (first, second)]
    if any(sources) and sources[0] != sources[1]:
        # Two continuations of one video are made again exactly when both took its tail the same way: both from the
        # tail latents it saved, or both by encoding its MP4 again (measured: the same file gives the same tail, in a new
        # process or from the cache). One of each differs by design (encoding again is lossy): not judged (unjudged).
        differences.append(dict(what='continuation', name='source', first=sources[0], second=sources[1]))
    if first.get('run') is None or second.get('run') is None:
        differ('run', 'recorded', first.get('run') is not None, second.get('run') is not None)
    else:
        a, b = (dict((pair[0], pair[1]) for pair in doc['run']) for doc in (first, second))
        for option in sorted(set(a) | set(b)):
            differ('run', option, a.get(option), b.get(option))
    for what in ('models', 'loras'):
        a, b = by_name(first.get(what)), by_name(second.get(what))
        for name in sorted(set(a) | set(b), key=str):
            if a.get(name) is None or a.get(name) != b.get(name):  # an unknown hash promises nothing
                differences.append(dict(what=what[:-1], name=name, first=a.get(name), second=b.get(name)))
    a = [(row.get('role'), row.get('media')) for row in first.get('inputs') or []]
    b = [(row.get('role'), row.get('media')) for row in second.get('inputs') or []]
    differ('inputs', 'media', a, b)
    for key in ('version', 'code'):
        differ('engine', key, (first.get('engine') or {}).get(key), (second.get('engine') or {}).get(key))
    for key in pf.MACHINE:
        differ('machine', key, (first.get('machine') or {}).get(key), (second.get('machine') or {}).get(key))
    return differences


def cross_card(differences):
    """Whether two runs ran on different cards, so a gate does not judge them (neither same nor different)."""
    return any(row.get('what') == 'card' for row in differences or [] if isinstance(row, dict))


def unjudged(differences):
    """Why a gate does not judge two runs (neither same nor different), or None: 'cross_card' when they ran on
    different cards, 'continuation_source' when they continued a video taking its tail in two different ways."""
    if cross_card(differences):
        return 'cross_card'
    if any(row.get('what') == 'continuation' for row in differences or [] if isinstance(row, dict)):
        return 'continuation_source'
    return None

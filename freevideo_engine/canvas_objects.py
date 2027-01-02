"""What the cards of a canvas show, and how a card runs.

A card names durable objects by reference: a job (``job:<id>``), a saved video (``work:<date>/<hex>``), a saved picture
(``image:<name>``) or a cast card (``cast:<id>``). This module turns references into the small views the page draws
(title, poster, video, state, progress), builds a first canvas from what an installation already holds, and compiles
cards into one batch for Jobs: each card's request draft plus what its incoming links fill. It keeps nothing of its
own: the canvas store keeps the cards, Jobs keeps the jobs, the library keeps the works.
"""
from __future__ import annotations

import collections
from contextlib import nullcontext
from datetime import datetime, timezone
from functools import lru_cache
import math
import functools
import hashlib
import json
import logging
import re
import threading
from pathlib import Path
from urllib.parse import urlencode

from . import canvas_cast, canvas_nodes, canvas_origin, canvas_rewrite, canvas_sent, canvas_words, request_paths, video_colour, video_request
from .agent import canvas_words as plugin_words
from .canvas_box import DEFAULT_FRAME, card_size
from .canvas_store import (ENHANCED_KEY, RESULT_EACH, RESULTS, TURN, TURN_NAME, CanvasError, is_node, is_result_ref,
                           named_jobs as jobs_named, results, running_jobs)
from .geometry import LONGEST_SIDE
from .picture_open import open_picture, shown_size
from .run_still import TOLD
from .tasks.service import stopping

REF = re.compile(r'^(job|work|image|cast|input|import):(.{1,300})$')
JOB_ID = re.compile(r'^j[0-9a-f]{12}$')
WORK_ID = re.compile(r'^\d{4}-\d{2}-\d{2}/[0-9a-f]{32}$')
# A progress phase as the engine names it (jobs_view.CODE): a short word, never a sentence or a path.
PHASE = re.compile(r'[a-z][a-z0-9_-]{0,47}')
EXCEPTION = re.compile(r'[A-Z]\w{0,70}( -?\d{1,10})?')
IMAGE_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._ -]{0,199}\.(?:png|jpe?g|webp)$', re.IGNORECASE)
CAST_ID = re.compile(r'^c[0-9a-f]{12}$')
# A file in ComfyUI's input folder: relative, no '..', no backslash or colon, a known media type.
INPUT_PATH = re.compile(r'^(?!.*(?:^|/)\.\.?(?:/|$))[A-Za-z0-9_][A-Za-z0-9._ /-]{0,254}\.(png|jpe?g|webp|bmp|tiff?|mp4|mov|webm|mkv|m4v|wav|flac|m4a|mp3|ogg|aac|opus)$', re.IGNORECASE)
IMPORT_ID = re.compile(r'^[A-Za-z0-9_-]{1,80}$')
IMPORT_STATES = {'preparing': 'running', 'ready': 'done', 'failed': 'failed'}
INPUT_KINDS = dict(png='image', jpg='image', jpeg='image', webp='image', bmp='image', tif='image', tiff='image',
                   mp4='video', mov='video', webm='video', mkv='video', m4v='video',
                   wav='audio', flac='audio', m4a='audio', mp3='audio', ogg='audio', aac='audio', opus='audio')
IMAGE_FOLDER = 'freevideo-image'
# Jobs' states as the page shows them: one marker per card (plan, section 5).
STATES = {'waiting': 'waiting', 'queued': 'queued', 'running': 'running', 'cancelling': 'running',
          'succeeded': 'done', 'failed': 'failed', 'interrupted': 'failed', 'cancelled': 'cancelled'}
ACTIVE = ('waiting', 'queued', 'running')
TITLE_CHARACTERS = 80


class ObjectError(ValueError):
    """A reference that is not one this module reads."""


def parse(ref):
    """('job' | 'work' | 'image' | 'cast', identity) of a well-formed reference; ObjectError otherwise."""
    match = REF.match(ref) if isinstance(ref, str) else None
    if not match:
        raise ObjectError('Not an object reference: %r' % (ref,))
    kind, identity = match.groups()
    pattern = {'job': JOB_ID, 'work': WORK_ID, 'image': IMAGE_NAME, 'cast': CAST_ID, 'input': INPUT_PATH, 'import': IMPORT_ID}[kind]
    if not pattern.match(identity):
        raise ObjectError('Not a %s reference: %r' % (kind, ref))
    return kind, identity


def view_url(subfolder, filename, kind):
    """The page's address of a file the server already serves (/view answers range requests)."""
    return '/view?' + urlencode(dict(filename=filename, subfolder=subfolder, type=kind))


def input_poster_url(relative, info):
    """The address of an input video's first picture, or of an input picture's small copy; it changes when the file does."""
    return PREFIX + '/inputs/poster?' + urlencode(dict(name=relative, v='%x-%x' % (info.st_size, info.st_mtime_ns)))


POSTER_SIZE = (384, 256)  # as the editor's import posters
# A picture of the history (freevideo-image/<image-date-time-nn.png|jpg, or an older 32-hex .png>), as
# work_thumbnails.PICTURE and the old page's worksThumbnailURL name them.
HISTORY_PICTURE = re.compile(r'freevideo-image/(?:image-\d{8}-\d{6}-\d{2}\.(?:png|jpg|gif|webp)|[0-9a-f]{32}\.png)')


# Small posters made here, kept in memory: a few tens of KB each, so a few hundred canvas cards take some MB.
POSTERS_KEPT = 512
_posters = collections.OrderedDict()
_posters_lock = threading.Lock()
PICTURE_POSTER = (640, 360)  # covered, not fitted: a card's picture box and the panel's, on a 2x display
PICTURE_LARGE = 1280  # the long side of the larger copy a card seen large asks for (&edge=1280), as work_thumbnails.LARGE
SOUND_POINTS = 96  # a sound card's waveform: one bar every few pixels of its width
_sounds = collections.OrderedDict()  # kept as the posters are (and under their lock)


def picture_poster_bytes(path, edge=None):
    """A small WebP of a picture (made in memory, nothing written): scaled down until it just covers PICTURE_POSTER,
    so a tall picture keeps the width a card crops it to, or to `edge` on its long side; transparency kept."""
    import io
    from PIL import Image, ImageOps
    with open_picture(path) as image:
        image = ImageOps.exif_transpose(image)
        # A strip's copy stops at the 16383 pixels a side that WebP holds.
        scale = min(edge / max(image.width, image.height) if edge else
                    max(PICTURE_POSTER[0] / image.width, PICTURE_POSTER[1] / image.height),
                    16383 / max(image.width, image.height))
        if scale < 1:
            image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.Resampling.LANCZOS)
        target = io.BytesIO()
        image.convert('RGBA' if image.mode in ('RGBA', 'LA', 'P') else 'RGB').save(target, format='WEBP', quality=80, method=4)
    return target.getvalue()


def seconds_value(value):
    """A length of time worth saying: a positive finite number of seconds."""
    return type(value) in (int, float) and 0 < value < float('inf')


def picture_seconds(input_root, name):
    """How long a picture FreeVideo made took (image_gen keeps it in image-records.json beside it), or None."""
    try:
        rows = json.loads((Path(input_root) / IMAGE_FOLDER / 'image-records.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    row = rows.get(name) if isinstance(rows, dict) else None
    took = row.get('seconds') if isinstance(row, dict) else None
    return round(took, 1) if seconds_value(took) else None


def first_frame_poster(path, edge=None):
    """A video's first picture, upright, as a small JPEG, or up to `edge` on its long side; made in memory (nothing is written)."""
    import io
    import av
    from PIL import Image
    from .editor_frames import display_frame
    with av.logging.Capture(local=True), av.open(str(path)) as reader:
        stream = reader.streams.video[0]
        stream.thread_count = 1
        image = video_colour.rgb(display_frame(next(video_colour.frames(reader, stream)), stream.sample_aspect_ratio)).to_image()
    image.thumbnail((edge, edge) if edge else POSTER_SIZE, Image.Resampling.LANCZOS)
    target = io.BytesIO()
    image.convert('RGB').save(target, format='JPEG', quality=80)
    return target.getvalue()


def last_frame_poster(path, edge=None):
    """A video's last picture as first_frame_poster gives its first: what a shot that starts from the video begins with."""
    import io
    from PIL import Image
    from .canvas_bridge import read_frame
    image = Image.fromarray(read_frame(path)[0])
    image.thumbnail((edge, edge) if edge else POSTER_SIZE, Image.Resampling.LANCZOS)
    target = io.BytesIO()
    image.convert('RGB').save(target, format='JPEG', quality=80)
    return target.getvalue()


@functools.lru_cache(maxsize=512)
def media_length(path, size, mtime_ns):
    """The seconds an input video or sound lasts, from its header, or None where the file does not say. Kept by name,
    size and time, so a canvas read again opens no file."""
    try:
        import av
        with av.logging.Capture(local=True), av.open(path) as reader:
            return round(reader.duration / av.time_base, 3) if reader.duration and reader.duration > 0 else None
    except Exception:  # the card is shown whatever the file holds
        return None


@functools.lru_cache(maxsize=512)
def media_shape(path, size, mtime_ns):
    """{width, height, frames, fps} of an input video as a player shows it: upright, its pixels square. ValueError for a file that
    is none. Kept as the lengths are, but asked only where the size is needed: its first picture has to be decoded."""
    from .agent.media import inspect
    from .frame_upscale import counted
    found = inspect(path)
    if found['kind'] != 'video':
        raise ValueError('Not a video')
    frames, fps = found.get('frames'), found.get('fps')
    if not frames or not fps:
        frames, fps = counted(path)     # a recording of a browser says neither how long it is nor how many pictures it has
    return dict(width=found['width'], height=found['height'], frames=frames, fps=round(fps or 24., 3))


def work_urls(identity):
    return dict(poster='/freevideo/library/thumbnail?' + urlencode(dict(id=identity)),
                video=view_url('FreeVideo/' + identity, 'video.mp4', 'output'))


_VISUAL_FIELD = re.compile(r'(?m)^[ \t]*integrated_multimodal_description[ \t]*:[ \t]*')
_NEXT_FIELD = re.compile(r'(?m)^[ \t]*[a-z][a-z_]*[ \t]*:')
_SHOT_MARK = re.compile(r'^\s*(\[[^\]\n]{1,40}\]\s*)+')


def readable(text):
    """What a person reads of a prompt: a structured prompt (the fields a script or a production writes) is shown by
    its picture description, without the field names or the [Shot n] marks; any other text as it is."""
    text = str(text or '')
    field = _VISUAL_FIELD.search(text)
    if not field:
        return text
    rest = text[field.end():]
    end = _NEXT_FIELD.search(rest)
    return _SHOT_MARK.sub('', rest[:end.start()] if end else rest)


# The longest a run waits for the English of its shots' texts being asked now (prompt_english.waiting); after it, a text
# still on the way goes in as written and the request says so.
ENGLISH_WAIT = 120
TYPED_KEPT = 2000  # characters of a typed prompt kept with a run, within the request's metadata limit


def title_of(text, fallback):
    text = ' '.join(readable(text).split())
    if not text:
        return fallback
    return text if len(text) <= TITLE_CHARACTERS else text[:TITLE_CHARACTERS - 1].rstrip() + '…'


OP_REFS = 200  # the most references one change's views are worked out for
RESTORING = ('undo', 'redo', 'restore')  # the changes that bring back what their patches name
RESTORING_OPS = ('restore', 'restore_version')  # operations that take a card or a version back from the bin


def op_refs(ops):
    """The object references a change names (every "ref" string in its operations), in order, each once."""
    found, stack = [], [ops]
    while stack and len(found) < OP_REFS:
        value = stack.pop()
        if isinstance(value, dict):
            made = value.get('outputs')   # a plugin node's card: each output a reference or a list of them
            earlier = value.get('earlier')   # and what its runs before gave, which it gives again at an earlier version
            runs = [made, *(earlier['runs'] if isinstance(earlier, dict) and isinstance(earlier.get('runs'), list) else ())]
            running = value.get('running')   # and the runs it shows without a version: the page needs their views
            jobs = running.get('jobs') if isinstance(running, dict) else None
            for ref in [value.get('ref'), *('job:' + job for job in (jobs if isinstance(jobs, list) else ()) if isinstance(job, str)), *(each for run in runs if isinstance(run, dict) for item in run.values()
                                            for each in canvas_nodes.as_list(item) if is_result_ref(each))]:
                if isinstance(ref, str) and ref and ref not in found:
                    found.append(ref)
            stack.extend(reversed([v for v in value.values() if isinstance(v, (dict, list))]))
        elif isinstance(value, list):
            stack.extend(reversed([v for v in value if isinstance(v, (dict, list))]))
    return found


def missing(kind):
    return dict(kind=kind, state='missing')


SENT_INTO = re.compile(r'input:freevideo/([0-9a-f]{32})/media\.\w+')


def on_its_way(ref):
    """Whether a page is sending this file now (comfy_upload `into`)."""
    from .comfy_upload import receiving
    found = SENT_INTO.fullmatch(ref)
    return found is not None and found[1] in receiving


class Objects:
    """Views of the objects cards point at. ``jobs`` is the agent's Jobs (None while the agent is off);
    ``work`` reads one saved video's summary (comfy_library.saved_work); the two roots are ComfyUI's output and
    input folders."""

    def __init__(self, jobs, output_root, input_root, *, work=None, queue=None, imports=None):
        # `jobs` is the agent's Jobs, None, or a callable that returns it (the agent may start after the canvas).
        self.jobs_source = jobs if callable(jobs) and not hasattr(jobs, 'get') else (lambda: jobs)
        self.output_root, self.input_root = Path(output_root), Path(input_root)
        if imports is None:
            from .comfy_editor import _read_import as imports
        self.import_record = imports
        # The unified queue's feed (server._freevideo_queue) when the task interface is on: its place for a job is the
        # one every page and the Agent see; without it the job view's own queue note is used. A callable is asked
        # each time, as the queue starts after the canvas.
        self.queue_source = queue if callable(queue) and not hasattr(queue, 'place') else (lambda: queue)
        if work is None:
            from .comfy_library import saved_work as work
        self.work_summary = work

    @property
    def jobs(self):
        return self.jobs_source()

    @property
    def queue(self):
        return self.queue_source()

    def views(self, refs, unread=None):
        """{ref: view} for every distinct reference; one that cannot be read is a 'missing' view, never an error. `unread`:
        a set that is given those a file or a database kept from being read, which may be over in a moment."""
        from .agent.jobs import JobError
        result = {}
        for ref in dict.fromkeys(refs):
            try:
                kind, identity = parse(ref)
            except ObjectError:
                result[ref] = missing('unknown')
                continue
            try:
                result[ref] = getattr(self, 'imported' if kind == 'import' else kind)(identity)
            except (KeyError, LookupError, OSError, ValueError, JobError) as error:  # JobError: a character deleted from the library
                # A file another page is sending is not gone: what shows it says it is on its way.
                result[ref] = dict(missing(kind), state='waiting', arriving=True) if on_its_way(ref) else missing(kind)
                if unread is not None and isinstance(error, (OSError, ValueError)) and not isinstance(error, FileNotFoundError):
                    unread.add(ref)
            except (AttributeError, TypeError):  # a field of an old record is not of the kind it should be
                logging.getLogger(__name__).warning('[FreeVideo] A record the canvas shows could not be read', exc_info=True)
                result[ref] = missing(kind)
        return result

    def waits_for_rewrite(self, row):
        """Whether a job that has not started yet is held back by a prompt enhance rewrite that is still at work."""
        if row.get('status') not in ('waiting', 'queued'):
            return False
        for dependency in row.get('depends_on') or ():
            try:
                other = self.jobs.get(dependency)
            except (KeyError, LookupError):
                continue
            if other.get('kind') == 'enhance' and STATES.get(other.get('status')) in ACTIVE:
                return True
        return False

    def job(self, identity):
        if self.jobs is None:
            return missing('job')
        row = self.jobs.get(identity)
        # The detailed view is the one that says where a waiting generation stands in the queue.
        view = self.jobs.view(row, detail=True)
        spec = row.get('spec') or {}
        node = row['kind'] == 'plugin_node'
        kind = 'image' if row['kind'] == 'image' else 'video'
        prompt = spec.get('prompt') if isinstance(spec.get('prompt'), str) else None
        value = dict(kind=kind, state=STATES.get(view['status'], 'failed'), created_at=view.get('created_at'),
                     title=title_of(spec.get('label') or prompt, 'Video' if kind == 'video' else 'Picture'),
                     width=spec.get('width'), height=spec.get('height'), seconds=spec.get('seconds'))
        origin = (spec.get('metadata') or {}).get('canvas') if isinstance(spec.get('metadata'), dict) else None
        if isinstance(origin, dict) and origin.get('second_pass_of'):
            # The second pass of a preview of the same card: it is called and shaped as that preview is.
            value['second_pass_of'] = origin['second_pass_of']
            source = (spec.get('refine_from') or {}).get('library') if isinstance(spec.get('refine_from'), dict) else None
            first = self.views(['work:' + source])['work:' + source] if source else {}
            value.update({key: first[key] for key in ('title', 'width', 'height', 'seconds') if first.get(key) is not None})
        by = plugin_words.wrote(row).get('title')
        if by:
            value['title_by'] = by     # the plugin whose words the title is the beginning of
        if node:
            value['node'] = True   # a plugin's: a picture, a video or a sound, known when it is made
            made = row.get('result') if value['state'] == 'done' and isinstance(row.get('result'), dict) else {}
            main = canvas_nodes.on_canvas((made.get('outputs') or {}).get(made.get('main')))
            if is_result_ref(main):
                shown = self.views([main])[main]
                # A video's names its saved work from the first, as a generation's does below: what is offered beside it comes with it.
                return {**shown, 'state': 'done', 'node': True, 'created_at': value['created_at'],
                        **({'work': main} if main.startswith('work:') and shown.get('video') else {})}
        progress = view.get('progress') or {}
        if value['state'] in ACTIVE and (view['status'] == 'cancelling' or stopping(row)):
            # Told to stop: how far it was and how long it had left say nothing any more. It ends when its work has.
            value['stopping'] = True
        elif value['state'] in ACTIVE:
            if isinstance(progress.get('fraction'), (int, float)):
                value['fraction'] = max(0., min(1., float(progress['fraction'])))
            if isinstance(progress.get('remaining_seconds'), (int, float)) and progress['remaining_seconds'] > 0:
                value['eta_s'] = round(progress['remaining_seconds'])
            value.update({key: progress[key] for key in ('step', *TOLD) if value['state'] == 'running' and progress.get(key) is not None})
            if self.waits_for_rewrite(row):
                value['rewriting'] = True  # its prompt is being written first: the card says so instead of "queued"
            place = self.place(identity)
            if value['state'] == 'running':
                # The engine's own time left wins; else the queue's (this machine's measured estimate less time spent).
                if 'eta_s' not in value and place is not None and isinstance(place.get('remaining_seconds'), (int, float)) \
                        and place['remaining_seconds'] > 0:
                    value['eta_s'] = round(place['remaining_seconds'])
                place = None
            if place is not None:
                # Counted among the waiting ones, as the queue panel numbers them: the card and the panel agree.
                turn = place.get('turn', place.get('position'))
                if isinstance(turn, int):
                    value['queue_position'] = turn
                if isinstance(place.get('wait_seconds'), (int, float)):
                    value['eta_s'] = round(place['wait_seconds'])
                if place.get('paused') or place.get('held'):
                    value['held'] = True
                band = place.get('wait_range')
                if 'eta_s' in value and not value.get('held') and isinstance(band, (list, tuple)) and len(band) == 2 \
                        and all(type(n) in (int, float) for n in band):
                    value['eta_range'] = [round(band[0]), round(band[1])]
            else:
                queue = view.get('queue') if isinstance(view.get('queue'), dict) else {}
                ahead = queue.get('ahead', progress.get('queue_position'))
                if isinstance(ahead, int):
                    value['queue_position'] = ahead
                if isinstance(queue.get('estimated_wait_seconds'), (int, float)):
                    value['eta_s'] = round(queue['estimated_wait_seconds'])
        if value['state'] == 'running':
            preview = self.frame_preview(identity, row)
            if preview:
                value['frame_preview'] = preview
        result = view.get('result') if isinstance(view.get('result'), dict) else {}
        # Why an upscale used the quick route, said while it runs and when it is done.
        route = progress.get('route_note') if value['state'] in ACTIVE else (
            result.get('upscale_route') or result.get('level_note')) if value['state'] == 'done' else None
        if isinstance(route, str):
            value['route_note'] = route
        # A video made from the original prompt because its rewrite did not come through: the code of why.
        if value['state'] == 'done' and view.get('prompt_fallback') and isinstance(view.get('prompt_fallback_code'), str):
            value['enhance_fallback'] = view['prompt_fallback_code']
        library = result.get('library_id')
        if value['state'] == 'done':
            took = self.job_seconds(row, library, result)
            if took is not None:
                value['took_s'] = took
        if value['state'] == 'done' and isinstance(library, str) and WORK_ID.match(library):
            value.update(work_urls(library), work='work:' + library)
        elif value['state'] == 'done' and kind == 'image' and isinstance(result.get('file'), str):
            # A picture job keeps its file in ComfyUI's input folder (assets.view(relative, 'input')).
            relative = Path(result['file'])
            try:
                self.input_file(relative.as_posix())
            except FileNotFoundError:  # deleted from the library: the card says so, as image() does, and nothing takes it
                return missing(kind)
            value['image'] = view_url(relative.parent.as_posix().strip('.'), relative.name, 'input')
            value['poster'] = self.picture_poster(relative.as_posix(), value['image'])
            value['file'] = relative.as_posix()  # what a picture card after it sends as one of its pictures
            value.update(width=result.get('width', value['width']), height=result.get('height', value['height']))
            # Made smaller than asked for, which the card says; a picture changed in one part has its photo's size. Results
            # of 0.7.11 and before kept no reason: nothing is said of those, rather than the wrong one.
            asked = result.get('requested')
            if isinstance(asked, dict) and asked.get('reason') in ('model', 'memory') and not (spec or {}).get('mask'):
                value['fitted'] = dict(width=value['width'], height=value['height'], reason=asked['reason'])
        if value['state'] == 'cancelled' and view.get('started_at'):
            value['stopped'] = True  # it was at work: stopped, not only taken out of the queue
        # The seed one that did not come was asked for with, for the card's Try again.
        if value['state'] in ('failed', 'cancelled') and type(spec.get('seed')) is int:
            value['seed'] = spec['seed']
        error = view.get('error')
        if value['state'] == 'failed' and isinstance(error, dict):
            value.update(failure(error, node=node))
            # The phase it stopped in (its last progress message): an unexplained stop is named by it on the card. A job
            # that has a reason of its own keeps it: the card would say the phase in its place.
            phase = error.get('phase') or progress.get('phase') or progress.get('stage')
            if isinstance(phase, str) and PHASE.fullmatch(phase) and unexplained(value):
                value['phase'] = phase
            # What stopped it by name (a class and its number), for a card that finds no cause to say.
            name = error.get('exception')
            if isinstance(name, str) and EXCEPTION.fullmatch(name) and unexplained(value):
                value['exception'] = name
            # The line of ours that gave up, for the report alone: the card never says it.
            from .failure_details import RAISED_AT
            line = error.get('raised_at')
            if isinstance(line, str) and RAISED_AT.fullmatch(line):
                value['raised_at'] = line
        changed = self.cast_changes(spec)
        if changed:
            value['cast_updated'] = changed
        return value

    def job_seconds(self, row, library, result):
        """How long a finished job took this computer, as its work says it (the video's report, the picture's record), else
        from its start to its end; None when not known."""
        took = None
        if isinstance(library, str) and WORK_ID.match(library):
            try:
                took = self.work_summary(self.output_root, library).get('request_seconds')
            except (OSError, ValueError, KeyError, TypeError):
                took = None
        elif isinstance(result.get('file'), str):
            took = picture_seconds(self.input_root, Path(result['file']).name)
        if not seconds_value(took):
            started, finished = row.get('started_at'), row.get('finished_at')
            took = finished - started if type(started) in (int, float) and type(finished) in (int, float) else None
        return round(took, 1) if seconds_value(took) else None

    def frame_preview(self, identity, row):
        """The newest picture of a run being made, as the task interface gives it (the same picture the creation page
        shows): its facts and the address of the picture, or None. A video's is a strip of frames side by side (`frames`
        of them), a picture's one step picture. It never names the run's report, and a preview that cannot be read is no
        preview: the card stays what it was."""
        from .tasks.model import PREFIX, picture_state, preview_state
        try:
            if row.get('kind') == 'image':
                if not row.get('_image'):
                    return None
                facts = (picture_state(self.jobs.port.image_status(row['_image'])) or {}).get('preview')
            elif row.get('kind') == 'generate':
                handle = self.jobs.task_handle(row)
                facts = preview_state(self.jobs.executor_for(row).preview(handle) or {}) if handle is not None else None
            else:
                return None
            if not facts:
                return None
            return dict(facts, url='%s/%s/preview?serial=%d' % (PREFIX, identity, facts['serial']))
        except Exception:   # noqa: BLE001 - a preview is optional
            return None

    def imported(self, identity):
        """A file brought into the editor: preparing (with its fraction), ready, or failed."""
        record = self.import_record(self.output_root, identity)
        state = IMPORT_STATES.get(record.get('state'), 'failed')
        kind = 'audio' if record.get('kind') == 'audio' else 'video'
        value = dict(kind=kind, state=state, title=title_of(record.get('name'), 'Video' if kind == 'video' else 'Sound'),
                     width=record.get('width'), height=record.get('height'))
        if isinstance(record.get('frames'), int) and record.get('fps'):
            value['seconds'] = round(record['frames'] / record['fps'], 3)
            value['fps'] = record['fps']
        if state == 'running' and isinstance(record.get('fraction'), (int, float)):
            value['fraction'] = max(0., min(1., float(record['fraction'])))
        if state == 'done':
            value['poster'] = '/freevideo/editor/media?' + urlencode(dict(id=identity, file='thumbnail'))
            value[kind] = '/freevideo/editor/media?' + urlencode(dict(id=identity, file='preview'))
        if state == 'failed':
            value.update(error_code='import_failed', error=record.get('reason') or 'The file could not be read.')
        return value

    def cast_changes(self, spec):
        """Cast cards this version used that changed since: [{cast, title, from, to, at}] (never a reshoot by itself)."""
        from .agent.jobs import JobError
        used = ((spec.get('metadata') or {}).get('cast_revisions')) or {}
        changed = []
        for identity, revision in used.items() if isinstance(used, dict) else ():
            try:
                card = self.jobs.cast.get(identity)
            except (KeyError, LookupError, ValueError, AttributeError, JobError):  # JobError: deleted since; the version stays
                continue
            if isinstance(card.get('revision'), int) and isinstance(revision, int) and card['revision'] > revision:
                changed.append({'cast': identity, 'title': title_of(card.get('name'), 'Character'), 'from': revision,
                                'to': card['revision'], 'at': card.get('updated_at')})
        return changed

    def place(self, identity):
        if self.queue is None:
            return None
        try:
            place = self.queue.place(identity)
        except Exception:  # the queue is a view; a failure there must not hide the card
            return None
        return place if isinstance(place, dict) else None

    def work(self, identity):
        summary = self.work_summary(self.output_root, identity)
        geometry = summary.get('geometry') or {}
        value = dict(kind='video', state='done', title=title_of(summary.get('typed') or summary.get('prompt'), 'Video'),
                     width=geometry.get('width'), height=geometry.get('height'), seconds=geometry.get('seconds'),
                     created_at=summary.get('created_at'), favorite=bool(summary.get('favorite')), **work_urls(identity))
        # What a card's menu needs to offer a larger copy (the library's upscale rows): length, rate, and whether the
        # video is a preview or was made without a request of its own.
        value.update({key: geometry[key] for key in ('frames', 'fps') if key in geometry})
        # How long this computer took to make it (the card says it beside its name).
        took = summary.get('request_seconds')
        if seconds_value(took):
            value['took_s'] = round(took, 1)
        if summary.get('preview'):
            value['preview_only'] = True
            from .comfy_library import second_pass_state
            state = second_pass_state(self.output_root, identity)
            if state:       # 'made': the whole video is there; 'gone': it cannot be gone on from
                value['second_pass'] = state
        if summary.get('saved_request') is False:
            value['saved_request'] = False
        # A copy of it can carry the words it was made with (the card's menu: Download with prompt and settings).
        if summary.get('prompt'):
            value['prompted'] = True
        # Its diagnostic report (the card's menu: Download report), as the library's row has it.
        if isinstance(summary.get('report_id'), str):
            value['report_id'] = summary['report_id']
        return value

    def image(self, name):
        path = self.input_root / IMAGE_FOLDER / name
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError(name)
        created = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
        url = view_url(IMAGE_FOLDER, name, 'input')
        value = dict(kind='image', state='done', title=title_of(Path(name).stem, 'Picture'), poster=self.picture_poster(IMAGE_FOLDER + '/' + name, url), image=url,
                    created_at=created)
        # How long this computer took to make it, kept with a picture FreeVideo made (image_gen: image-records.json).
        took = picture_seconds(self.input_root, name)
        if took is not None:
            value['took_s'] = took
        return value

    def picture_poster(self, relative, url):
        """A picture card's poster, never the full picture (that stays the view's `image`): a picture of the history
        has the engine's small copy (/freevideo/library/picture-thumbnail, kept on disk); any other picture in the
        input folder a small copy made here (inputs/poster, WebP covering PICTURE_POSTER); else the picture itself."""
        if isinstance(relative, str) and HISTORY_PICTURE.fullmatch(relative):
            return '/freevideo/library/picture-thumbnail?' + urlencode(dict(file=relative))
        try:
            info = self.input_file(relative).stat()
        except (FileNotFoundError, OSError):
            return url
        return input_poster_url(relative, info) if INPUT_KINDS.get(relative.rsplit('.', 1)[-1].lower()) == 'image' else url

    def input_file(self, relative):
        """The input folder's own file `relative`: no link, nothing outside the folder; FileNotFoundError otherwise."""
        if not request_paths.relative(relative):
            raise FileNotFoundError(relative)
        root = self.input_root.resolve()
        path = self.input_root / relative
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
            raise FileNotFoundError(relative)
        return path

    def input(self, relative):
        path = self.input_file(relative)
        kind = INPUT_KINDS[relative.rsplit('.', 1)[1].lower()]
        parent, name = relative.rpartition('/')[0], relative.rpartition('/')[2]
        url = view_url(parent, name, 'input')
        info = path.stat()
        value = dict(kind=kind, state='done', title=title_of(Path(name).stem, name),
                     created_at=datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat())
        # A video brought in without settings shows its first picture (input_poster), as the editor's imports do.
        # No browser draws a TIFF: the picture shown is the server's own copy of it (/view's preview); the file stays.
        shown = url + '&' + urlencode(dict(preview='webp;95')) if name.lower().endswith(('.tif', '.tiff')) else url
        value.update(dict(image=shown, poster=self.picture_poster(relative, shown)) if kind == 'image' else
                     dict(video=url, poster=input_poster_url(relative, info)) if kind == 'video' else dict(audio=url))
        if kind != 'image':
            length = media_length(str(path), info.st_size, info.st_mtime_ns)
            if length:
                value['length'] = length
        return value

    def input_shape(self, relative):
        """The size and length of an input video, for what makes it larger; FileNotFoundError or ValueError for anything else."""
        path = self.input_file(relative)
        info = path.stat()
        return media_shape(str(path), info.st_size, info.st_mtime_ns)

    def input_poster_tag(self, relative, large=False, last=False):
        """The poster's ETag, from the file's name, size and time, so an unchanged one answers without decoding."""
        info = self.input_file(relative).stat()
        name = f'{relative}:{info.st_size}:{info.st_mtime_ns}' + (':large' if large else '') + (':last' if last else '')
        return '"%s"' % hashlib.sha256(name.encode()).hexdigest()[:32]

    def input_poster(self, relative, large=False, last=False):
        """A small JPEG of an input video's first picture, or a small WebP of an input picture (picture_poster_bytes);
        FileNotFoundError for anything else. Kept in memory by name, size and time (POSTERS_KEPT, least recently used
        out first), so a canvas opened again or by a second browser does not decode its pictures again. `large`: the
        larger copy (PICTURE_LARGE), for the few cards seen large, so not kept here. `last`: a video's last picture."""
        path = self.input_file(relative)
        kind = INPUT_KINDS.get(relative.rsplit('.', 1)[-1].lower())
        if kind not in ('image', 'video'):
            raise FileNotFoundError(relative)
        make = picture_poster_bytes if kind == 'image' else last_frame_poster if last else first_frame_poster
        if large:
            return make(path, PICTURE_LARGE)
        info = path.stat()
        key = (str(self.input_root), relative, info.st_size, info.st_mtime_ns, make is last_frame_poster)
        with _posters_lock:
            data = _posters.get(key)
            if data is not None:
                _posters.move_to_end(key)
                return data
        data = make(path)
        with _posters_lock:
            _posters[key] = data
            while len(_posters) > POSTERS_KEPT:
                _posters.popitem(last=False)
        return data

    def input_sound(self, relative):
        """An input sound's length and waveform for its card, dict(seconds, peaks); FileNotFoundError for anything
        else. Kept in memory as input_poster's pictures are."""
        path = self.input_file(relative)
        if INPUT_KINDS.get(relative.rsplit('.', 1)[-1].lower()) != 'audio':
            raise FileNotFoundError(relative)
        info = path.stat()
        key = (str(self.input_root), relative, info.st_size, info.st_mtime_ns)
        with _posters_lock:
            value = _sounds.get(key)
            if value is not None:
                _sounds.move_to_end(key)
                return value
        from .comfy_editor import file_peaks, probe
        peaks, seconds = file_peaks(path, SOUND_POINTS, probe(path))
        value = dict(seconds=round(float(seconds), 3), peaks=[round(float(x), 3) for x in peaks])
        with _posters_lock:
            _sounds[key] = value
            while len(_sounds) > POSTERS_KEPT:
                _sounds.popitem(last=False)
        return value

    def cast(self, identity):
        if self.jobs is None:
            return missing('cast')
        from .agent import cast as cast_cards
        # One in Recently deleted is shown as it was and said to be there; nothing is made with it, and restored it is here again.
        removed = self.jobs.cast.deleted_card(identity) if hasattr(self.jobs.cast, 'deleted_card') else None
        card = removed or self.jobs.cast.get(identity)
        # The poster is the full-length picture and the close-up goes as face: the page crops
        # the poster from the top where a card has no close-up, and each version shows its own. The same two pictures as
        # the cast shelf's (cast.full_view, cast.face_view), so a card shows alike on the shelf and on the canvas.
        picture, face = cast_cards.full_view(card), cast_cards.face_view(card)
        value = dict(kind='cast', cast_kind=card['kind'], state='done', title=title_of(card.get('name'), 'Character'),
                     voice=card.get('voice') is not None, pictures=len(cast_media(card, voice=False)),
                     created_at=card.get('created_at'), **({'also': list(card['also'])} if card.get('also') else {}),
                     **(dict(removed=True) if removed else {}))
        size = canvas_cast.frame(picture, self.input_root) if card['kind'] != 'character' else None
        if size:
            value['frame'] = dict(width=size[0], height=size[1])
        if picture and isinstance(picture.get('url'), str):
            value['poster'] = self.picture_poster(picture.get('file'), picture['url'])
        if face and isinstance(face.get('url'), str):
            value['face'] = self.picture_poster(face.get('file'), face['url'])
        return value


def failure(error, *, node=False):
    """The failure fields of a view: a stable code, the engine's own sentence in English and Chinese (the page looks
    the pair up in its catalogue), the report and whether it can resume. `node`: a plugin node's, which also says which
    input it was and how many or how much there is room for (error_at); the page has its own words for its codes."""
    if node:
        from .agent import plugin_jobs
        code = 'missing_upstream' if error.get('code') == 'dependency_failed' else error.get('code') or 'plugin_failed'
        at = failed_at(error)
        return dict(error_code=code, error=plugin_jobs.MESSAGES.get(code) or error.get('message') or code, **(dict(error_at=at) if at else {}),
                    **(dict(report_id=error['report_id']) if isinstance(error.get('report_id'), str) else {}))
    value = dict(error_code=error.get('code') or 'failed')
    try:
        from .agent import errors
        pair = errors.reasons(error)
    except Exception:
        pair = {}
    value['error'] = pair.get('error_en') or error.get('reason') or error.get('message') or value['error_code']
    if pair.get('error_zh'):
        value['error_zh'] = pair['error_zh']
    said = program_said(error)
    if said:
        value['detail'] = said
    if isinstance(error.get('report_id'), str):
        value['report_id'] = error['report_id']
    if isinstance(error.get('resumable'), bool):
        value['resumable'] = error['resumable']
    # Stopped as its memory no longer fitted: where, and how many steps are kept (agent/jobs.py memory_stop).
    if isinstance(error.get('memory_stop'), dict):
        value['memory_stop'] = error['memory_stop']
    # Refused for want of memory: the sizes the planner admitted on this computer just now (numbers only).
    fits = fits_now(error.get('details'))
    if fits:
        value['fits'] = fits
        # The sizes come from the graphics memory's budget, unless the details say it was the system memory alone.
        for key, short in (('system_memory', 'ram'), ('paging_stop', 'paging')):
            if any(isinstance(detail, dict) and detail.get(key) is True for detail in error['details']):
                value['fits_short'] = short
    # Or, when nothing smaller fits either, the graphics memory it needs free and what is free (GiB, numbers only).
    vram = free_vram(error.get('details'))
    if vram:
        value['vram'] = vram
    # Or the Reserved VRAM someone set, which alone keeps it out (GiB).
    reserve = next((detail['vram_reserve'] for detail in (error.get('details') if isinstance(error.get('details'), list) else [])
                    if isinstance(detail, dict) and type(detail.get('vram_reserve')) in (int, float) and 0 < detail['vram_reserve'] < 1e4), None)
    if reserve:
        value['reserve'] = reserve
    # A sampling table that did not download: its numbers (the size, the levels that can be used now), never text.
    try:
        from .failure_details import sampling_table_details
        table = sampling_table_details(error.get('message') or '')
    except Exception:
        table = None
    if table:
        value['table'] = table
    return value


def free_vram(details):
    for detail in details if isinstance(details, list) else []:
        found = detail.get('free_vram') if isinstance(detail, dict) else None
        if isinstance(found, dict):
            numbers = {key: found.get(key) for key in ('needed', 'free', 'total')}
            if all(type(n) in (int, float) and 0 <= n < 1e6 for n in numbers.values()):
                return numbers
    return None


def unexplained(value):
    """Whether a failure's view (failure) has only the general sentence for its reason."""
    from .agent.errors import FAILURE_REASONS_EN
    return value['error_code'] in ('generation_failed', 'internal_error') \
        and value['error'] == FAILURE_REASONS_EN[value['error_code']]


def program_said(error):
    """What the program said when a job failed whose code names no cause (Jobs.program_text took out paths, prompts
    and names; a job kept by an earlier version has its files' names, which go here), for the page to find a cause it knows. Never shown as it is. '' when it said nothing."""
    from .agent.errors import ERRORS, without_file_names
    code, message = error.get('code'), error.get('message')
    if code not in ('generation_failed', 'internal_error', 'storage_unavailable') or not isinstance(message, str) \
            or message == ERRORS[code][2]:
        return ''
    return without_file_names(message)


def failed_at(error):
    """Where a plugin's node was stopped and the numbers its words name, each of the kind it must be and nothing else: the
    input, which of several (from 0), the limit passed, the room needed and left, the sizes of a mask and its picture;
    and what the node itself says is wrong and what to do about it (plugin_refuse)."""
    from .plugin_refuse import CAUSE, NEXT, shown
    at = {}
    if isinstance(error.get('port'), str) and 0 < len(error['port']) <= 64:
        at['port'] = error['port']
    for key in ('index', 'limit', 'needed', 'free'):
        if type(error.get(key)) in (int, float) and 0 <= error[key] < 1e18:
            at[key] = error[key]
    for key in ('mask', 'image'):
        size = error.get(key)
        if isinstance(size, (list, tuple)) and len(size) == 2 and all(type(n) is int and 0 < n <= 65536 for n in size):
            at[key] = list(size)
    from .plugin_finds import boxes
    places = boxes(error.get('boxes'))
    if places and type(error.get('at')) in (int, float) and 0 <= error['at'] < 1e9:       # several things the words may mean
        at.update(at=error['at'], boxes=places)
    for key, most in (('said', CAUSE), ('said_next', NEXT)):
        words = shown(error.get(key), most)
        if words:
            at[key] = words
    if 'said' in at and isinstance(error.get('by'), str):
        at['by'] = error['by'][:200]
    for key, most in (('agent', 80), ('agent_said', 300)):      # what the person's own agent is called, and why it could not do it: plain words
        if isinstance(error.get(key), str) and error[key].strip():
            at[key] = ' '.join(error[key].split())[:most]
    return at


def fits_now(details):
    """The smaller requests a refusal's details name (the planner's alternatives), at most four, as width, height,
    seconds and whether the length is the longest that fits ('up to') rather than the request's own."""
    rows = [row for detail in (details if isinstance(details, list) else []) if isinstance(detail, dict)
            for row in (detail.get('alternatives') if isinstance(detail.get('alternatives'), list) else [])]
    fits = []
    for row in rows:
        if (isinstance(row, dict) and all(type(row.get(key)) is int and 0 < row[key] <= 16384 for key in ('width', 'height'))
                and type(row.get('seconds')) in (int, float) and 0 < row['seconds'] <= 3600):
            fits.append(dict(width=row['width'], height=row['height'], seconds=float(row['seconds']),
                             longest=row.get('kind') == 'shorter'))
    return fits[:4]


def production_shot(card, canvas=None):
    """Whether a card is a production's own shot: on the production's canvas (`canvas`, when known), with an id
    canvas_bridge gives those (s1, s2, …). A copy made before copies left the production behind still names it, and is a
    card of its own all the same."""
    from .canvas_bridge import drama_canvas_id
    mark = (card.get('settings') or {}).get('drama')
    return (bool(mark) and re.fullmatch(r's\d+', str(card.get('id') or '')) is not None
            and (canvas is None or canvas == drama_canvas_id(str(mark.get('production')))))


def refs_of(document):
    """Every object reference a canvas document names (card refs and version refs), in order."""
    refs = []
    for card in card_table(document).values():
        if isinstance(card.get('ref'), str):
            refs.append(card['ref'])
        for version in card.get('versions', []) or []:
            if isinstance(version, dict) and isinstance(version.get('ref'), str):
                refs.append(version['ref'])
    return list(dict.fromkeys(refs))




# Running cards ------------------------------------------------------------------------------------------------
# A run turns the chosen cards into one batch for Jobs. A card's request is its settings (the draft the panel edits)
# plus what its incoming links fill: frames, references, sound, the video it continues or refines, the prompt. A
# source card in the same run is named by its batch name (@c<n>), so Jobs starts it first; any other source gives its
# current version. The store keeps the cards; Jobs keeps the jobs; nothing here is stored.
RUNNABLE = ('shot', 'image')
SAID = '~said.'     # the id of a card there for one run alone (said_instead)
TEXT_CARDS = ('text', 'enhance')  # the cards whose words a prompt link carries
FOLLOWS = ('first', 'last', 'middle', 'reference', 'sound', 'continue', 'refine', 'prompt', 'shared', 'lora')
UPSCALES = {'2': 2, '1.5': 1.5, '1.2': 1.2}    # generation.UPSCALE_OPTIONS, as the request has them
PASSES = {'off': dict(two_pass=False), 'on': dict(two_pass=True), 'preview': dict(two_pass=True)}
FAST = 'fast'     # agent/schema.FAST: the level that has one pass of its own steps
# Card settings (app/API.md, Cards) and where each goes in the request; seed_after is the page's, never sent.
TOP_SETTINGS = ('video_model', 'fps', 'quality', 'level', 'seconds', 'aspect', 'seed', 'width', 'height', 'megapixels', 'loras', 'first_frame_reference',
                'force_regenerate', 'single', 'block_seconds')
SAMPLING_SETTINGS = {'base_steps': 'base_steps', 'refine_steps': 'refine_steps', 'step_cache': 'step_cache',
                     'upscale_factor': 'upscale_factor'}
# What a card that refines a video (a refine link) sends besides refine_from: the size of a larger copy. Each is sent
# when the card has the key at all, since '' (the detailed 1.5x step) is a size too.
REFINE_SETTINGS = ('upscale_to',)
DEFAULT_SECONDS = 10  # a request that names no length (agent/schema.py generate)
# The fields of a request that say how long this machine generates at once (one_generation).
LENGTH_SETTINGS = ('video_model', 'quality', 'level', 'sampling', 'seconds', 'aspect', 'megapixels', 'width', 'height', 'loras', 'preview')
SETTING_FIELDS = set(TOP_SETTINGS) | set(SAMPLING_SETTINGS) | set(REFINE_SETTINGS)
_ACCEPTED = []


def accepted_settings():
    """What this engine's generate request takes (agent/schema.py), read once: top-level fields, sampling fields and the
    allowed values of enumerated fields. A card setting outside it is reported, never sent, never dropped silently."""
    if not _ACCEPTED:
        from .agent import schema
        properties = schema.generate(local=True, page=True).get('properties') or {}
        inner = (properties.get('sampling') or {}).get('properties') or {}
        enumerated = lambda fields: {k: set(v['enum']) for k, v in fields.items() if isinstance(v, dict) and 'enum' in v}
        _ACCEPTED.append(dict(top=set(properties), sampling=set(inner), enums=enumerated(properties),
                              sampling_enums=enumerated(inner)))
    return _ACCEPTED[0]


def enum_takes(value, allowed):
    """Whether an enumerated field takes this value: equal to one of its values and of the same kind (True is not 1);
    a list or an object never is (compared, not hashed, so it cannot raise)."""
    return any(value == choice and isinstance(value, bool) == isinstance(choice, bool) for choice in allowed)


VIDEO_KINDS = ('shot', 'media')


class RunError(ValueError):
    """A run that cannot start: code is stable for the page (stale_revision, nothing_to_run, not_ready)."""

    def __init__(self, code, message, **fields):
        super().__init__(message)
        self.code, self.fields = code, fields


def in_list(found):
    """A canvas read from the store, or not_found for one in Recently deleted: nothing is made for a canvas put away."""
    if found.get('deleted_at') is not None:
        raise CanvasError('not_found', 'The canvas does not exist.')
    return found


def card_table(document):
    cards = document.get('cards', {})
    return dict(cards) if isinstance(cards, dict) else {card['id']: card for card in cards}


def link_list(document):
    links = document.get('links', {})
    return list(links.values()) if isinstance(links, dict) else list(links)


def link_order(link):
    return (FOLLOWS.index(link['use']) if link['use'] in FOLLOWS else 99, link.get('order', 0))


def incoming_index(document):
    """{card: its incoming links in use order}, built once for a document (a canvas may hold very many links)."""
    into = {}
    for link in link_list(document):
        into.setdefault(link['to']['card'], []).append(link)
    for links in into.values():
        links.sort(key=link_order)
    return into


def incoming(document, identity):
    return incoming_index(document).get(identity, [])


def follows(link):
    return link['use'] in FOLLOWS and link.get('enabled') is not False


def made_by(document):
    """{card: the plugin node's card whose last run it came down from} (canvas_store.results)."""
    return {made: identity for identity, card in card_table(document).items()
            for row in results(card).get('made', {}).values() for made in row}


def order_pairs(document, made=None):
    """(source, target) of each link a run follows; and, for a card a plugin's node made, (that node, target) too: what
    comes after it waits for the node when both run, and takes what the node makes this time."""
    made, table = made_by(document) if made is None else made, card_table(document)
    pairs = []
    for link in link_list(document):
        if follows(link):
            source, target = link['from']['card'], link['to']['card']
            pairs.append((source, target))
            if made.get(source, target) != target and not (table.get(source) or {}).get('locked'):      # locked: it stays as it is
                pairs.append((made[source], target))
    return pairs


def expand(document, cards, scope):
    """The cards a run takes, upstream first. `segment` takes segment ids; `downstream` follows links from the start
    cards (the start included). A card a plugin's node made is that node's to renew: with the node in the run it is not
    generated by itself, unless it was named (`card`)."""
    table = card_table(document)
    made = made_by(document)
    pairs = order_pairs(document, made)
    if scope == 'segment':
        segments = {segment['id']: segment for segment in document.get('segments', [])}
        chosen = [card for identity in cards for card in segments.get(identity, {}).get('cards', [])]
    elif scope == 'downstream':
        out = {}
        for source, target in pairs:
            out.setdefault(source, []).append(target)
        chosen, seen, frontier = list(cards), set(cards), list(cards)
        while frontier:
            source = frontier.pop()
            for target in out.get(source, ()):
                if target not in seen:
                    seen.add(target)
                    chosen.append(target)
                    frontier.append(target)
    elif scope == 'card':
        chosen = list(cards)
    else:
        raise RunError('invalid_scope', 'scope is card, segment or downstream')
    chosen = [card for card in dict.fromkeys(chosen) if card in table]
    if scope != 'card':
        taken = set(chosen)
        chosen = [card for card in chosen if made.get(card) not in taken]
    # Upstream first: a card waits for the chosen cards it takes something from. A stable topological order (Kahn's,
    # always taking the earliest ready card as named), linear in cards and links.
    import heapq
    rank = {identity: position for position, identity in enumerate(chosen)}
    waits, frees = {identity: 0 for identity in chosen}, {}
    for source, target in pairs:
        if source in rank and target in rank and source != target:
            waits[target] += 1
            frees.setdefault(source, []).append(target)
    ready = [rank[identity] for identity in chosen if not waits[identity]]
    heapq.heapify(ready)
    order = []
    while ready:
        identity = chosen[heapq.heappop(ready)]
        order.append(identity)
        for target in frees.get(identity, ()):
            waits[target] -= 1
            if not waits[target]:
                heapq.heappush(ready, rank[target])
    if len(order) < len(chosen):  # a cycle (the store refuses them; kept safe anyway): the rest in the order named
        placed = set(order)
        order.extend(identity for identity in chosen if identity not in placed)
    return order


def text_mark(text):
    """FNV-1a (32 bits) of a text's UTF-8 as 8 hex digits; app/src/runs/inputs.ts makes the same mark."""
    value = 0x811c9dc5
    for byte in text.encode('utf-8'):
        value = ((value ^ byte) * 0x01000193) & 0xffffffff
    return '%08x' % value


def input_mark(card):
    """What a card gives the cards after it, as a mark that changes when that does (canvas_inputs): its current
    version, else the object it shows, else its text, else (a plugin node whose result no version can hold) the run that made what it
    gives, else its first one, under way; None when it gives nothing."""
    if card.get('type') == 'lora':  # a LoRA card gives its file, strength and whether it is on: what it sends
        row = lora_row(card)
        return 'l:' + (json.dumps(row, sort_keys=True) if row else 'none')
    current = card.get('current')
    if current and any(isinstance(v, dict) and v.get('id') == current for v in card.get('versions') or ()):
        return 'v:' + current
    if card.get('type') == 'skill':     # its words: the card may be named again without a change to them
        return 't:' + text_mark(card['text']) if isinstance(card.get('text'), str) and card['text'] else None
    if isinstance(card.get('ref'), str) and card['ref']:
        return 'r:' + card['ref']
    if isinstance(card.get('text'), str) and card['text']:
        return 't:' + text_mark(card['text'])
    job = results(card).get('ran', {}).get('job') or next(iter(running_jobs(card)[-1:]), None)
    return 'n:' + job if job else None


# The mark of an enhance card whose words the same run writes first: this and the rewrite's job, until they are there
# (canvas_inputs.settle).
AWAITED = 'e:'


def shared_cards(identity, into, table):
    """The shared text cards whose words end up after a card's own, in order and each once (app/src/links/shared.ts,
    tests/data/canvas_shared_cases.json): those of the cards its prompt comes from, past a prompt enhance card too, then its own,
    each followed by what is shared into it. What is the prompt itself, or on the way to it, is not said again."""
    def linked(card, use):
        return sorted((link for link in into.get(card, ()) if link['use'] == use and link.get('enabled') is not False),
                      key=lambda link: link.get('order', 0))

    seen, way = {identity}, [identity]
    for at in way:
        for link in linked(at, 'prompt'):
            if link['from']['card'] not in seen:
                seen.add(link['from']['card'])
                way.append(link['from']['card'])
    found = []
    for start in reversed(way):
        waiting = [link['from']['card'] for link in reversed(linked(start, 'shared'))]
        while waiting:
            card = table.get(waiting.pop())
            if card is None or card['type'] != 'text' or card['id'] in seen:
                continue
            seen.add(card['id'])
            found.append(card)
            waiting += [link['from']['card'] for link in reversed(linked(card['id'], 'shared'))]
    return found


# The key of a version's mark of the shared words after its prompt, all of them together: the version is out of date when that
# differs, and then the cards to name are found by a mark of each (SHARED.<card>). A card that adds no words has none, and a version
# without any keeps none (app/src/runs/inputs.ts).
SHARED = '~shared'


def shared_marks(identity, into, table):
    texts = {card['id']: card['text'] for card in shared_cards(identity, into, table) if (card.get('text') or '').strip()}
    if not texts:
        return {}
    return {SHARED: 't:' + text_mark('\n'.join(texts.values())), **{SHARED + '.' + card: 't:' + text_mark(text) for card, text in texts.items()}}


def inputs_of(document, identity, made=None, into=None):
    """{source card: mark} of the cards a card takes something from (links of a FOLLOWS use that are on). `made`:
    {card: version} of the cards given a new version by the same run, whose mark is that version."""
    table = card_table(document)
    into = into if into is not None else incoming_index(document)
    marks = shared_marks(identity, into, table)
    for link in into.get(identity, []):
        source = link['from']['card']
        if not follows(link) or link['use'] == 'shared' or source == identity:
            continue
        if made and source in made:
            marks[source] = 'v:' + made[source]
        elif source in table:
            marks[source] = input_mark(table[source])
    return marks


def current_ref(card):
    versions = {version['id']: version.get('ref') for version in card.get('versions') or []}
    if card.get('current') in versions:
        return versions[card['current']]
    return card.get('ref')


def source_media(ref, *, frame=None, batch=None):
    """A media item for the request from a source: a card run in this batch (@name), or a reference."""
    if batch is not None:
        item = dict(from_job='@' + batch)
    else:
        kind, identity = parse(ref)
        if kind == 'job':
            item = dict(from_job=identity)
        elif kind == 'work':
            item = dict(library=identity)
        elif kind == 'image':
            return dict(file=IMAGE_FOLDER + '/' + identity)
        elif kind == 'input':
            from .comfy_assets import EXTENSIONS
            item = dict(file=identity)
            if not identity.lower().endswith(tuple(EXTENSIONS['video'])):
                return item     # a picture is its own frame
        else:
            raise ObjectError('Not a media source: %r' % ref)
    if frame is not None:
        item['frame'] = frame
    return item


# Prompt enhance cards (C21): the words of the text cards linked into one (in link order, a blank line between) and the
# pictures linked as references (at most ENHANCE_PICTURES) are written as a prompt by the same engine as the creation
# panel's enhance (an `enhance` job); a shot linked out of it takes those words. The card keeps them as its text and
# what they were written from as settings.enhance.sig, with edited (the person wrote them: never replaced but by the
# card's own re-enhance), job (the job writing them now), failed, and before: the words a rewrite took the place of, with
# their own edited, marks and sig, which the card changes places with at a press. Written again before a run only when
# what they are written from changed.
ENHANCE_PICTURES = 8
ENHANCE_ENDED = ('succeeded', 'failed', 'cancelled', 'interrupted')


def enhance_state(card):
    state = (card.get('settings') or {}).get('enhance')
    return state if isinstance(state, dict) else {}


def by_hand(card):
    """Whether the person's own words stand in an enhance card: emptied again, it is written from its sources."""
    return bool(enhance_state(card).get('edited')) and bool((card.get('text') or '').strip())


def words_kept(card, words):
    """settings.enhance.before of an enhance card once `words` take the place of what it has: what it has now. Words the
    person wrote are not let go for words an engine wrote (Enhance again pressed twice); None when there is nothing to keep."""
    state, text = enhance_state(card), card.get('text') or ''
    kept = state.get('before') if isinstance(state.get('before'), dict) else None
    if not text.strip() or text.strip() == words or (kept and kept.get('edited') and not by_hand(card)):
        return kept
    return dict(text=text, **{name: state[name] for name in ('edited', 'marks', 'sig', 'skills') if state.get(name)})


def skills_read(cards, told):
    """[{card, name, read, why?}] of a rewrite's result: the writing styles asked for by their cards, each with whether it was read
    'all', in 'part' or not at all ('none') and why (prompt_vlm.skills.told)."""
    found = []
    for row in told if isinstance(told, list) else ():
        at = row.get('at') if isinstance(row, dict) else None
        if type(at) is int and 0 <= at < len(cards or ()) and row.get('read') in ('all', 'part', 'none'):
            found.append(dict(card=cards[at], name=str(row.get('name') or ''), read=row['read'], **({'why': row['why']} if isinstance(row.get('why'), str) else {})))
    return found


def enhance_target(document, identity):
    """'video' when a shot takes this card's words, else 'image': one text, written for the shots first."""
    table = card_table(document)
    for link in link_list(document):
        if link['from']['card'] == identity and link['use'] == 'prompt' and link.get('enabled') is not False \
                and table.get(link['to']['card'], {}).get('type') == 'shot':
            return 'video'
    return 'image'


def enhance_video(document, identity):
    """{video_model, width, height} when a shot that takes this card's words is made with a video model that has its own
    way with words (one such shot decides: its words must not be written H3's way), else None."""
    from . import video_models
    table = card_table(document)
    for link in link_list(document):
        target = table.get(link['to']['card'])
        if link['from']['card'] != identity or link['use'] != 'prompt' or link.get('enabled') is False \
                or target is None or target['type'] != 'shot':
            continue
        settings = target.get('settings') or {}
        name = video_request.named(settings)
        model = video_models.find(name) if name else None
        if model is None or model['words'] in (None, 'h3'):
            continue
        width, height, aspect = settings.get('width'), settings.get('height'), settings.get('aspect')
        if not (type(width) is int and type(height) is int) and isinstance(aspect, str) and re.fullmatch(r'\d+:\d+', aspect):
            width, height = map(int, aspect.split(':'))
        sized = type(width) is int and type(height) is int and width > 0 and height > 0
        return dict(video_model=name, **(dict(width=width, height=height) if sized else {}))
    return None


def enhance_source(document, card, into, table):
    """(words, pictures, marks): what an enhance card is written from. pictures are refs of the linked picture cards'
    current pictures (a card that has none yet is left out); marks is {source card: input_mark} of every card that
    gave words or a picture, which the page compares with the cards now to say the words were written from others."""
    texts, marks = [], {}
    pictures = enhance_pictures(card, into, table)
    for link in into.get(card['id'], []):
        source = table.get(link['from']['card'])
        if link.get('enabled') is False or source is None:
            continue
        if link['use'] == 'prompt' and source['type'] in TEXT_CARDS:
            words = (source.get('text') or '').strip()
            if not words and source['type'] == 'enhance':    # not written yet: what it would be written from
                words = enhance_source(document, source, into, table)[0]
            if words:
                texts.append(words)
                marks[source['id']] = input_mark(source)
    marks.update({identity: input_mark(table[identity]) for identity, _ in pictures})
    return '\n\n'.join(texts), [ref for _, ref in pictures], marks


def enhance_skills(card, into, table):
    """The writing style cards an enhance card is written by, in order: those with something in them, as many as are read."""
    from .prompt_vlm.skills import MOST
    found = []
    for link in into.get(card['id'], []):
        source = table.get(link['from']['card'])
        if link['use'] == 'skill' and link.get('enabled') is not False and source is not None and source['type'] == 'skill' \
                and (source.get('text') or '').strip() and source not in found:
            found.append(source)
    return found[:MOST]


def with_skills(document, listed=None):
    """The canvas with every writing style card as the user's list has that style now: a style is one everywhere it is chosen.
    One that is not in the list (deleted, or made on another computer) stays as the card has it. `listed()`: the list."""
    table = card_table(document)
    chosen = {identity: (card.get('settings') or {}).get('skill') for identity, card in table.items() if card.get('type') == 'skill'}
    if not any(chosen.values()):
        return document
    if listed is None:
        from .skill_store import listing as listed
    try:
        now = {row['id']: row for row in listed()}
    except Exception:  # noqa: BLE001 - the list cannot be read now: the cards have the words
        logging.getLogger(__name__).warning('[FreeVideo] The writing styles could not be read; those kept on the canvas are used')
        return document
    for identity, style in chosen.items():
        row = now.get(style) if isinstance(style, str) else None
        if row is not None:
            table[identity] = dict(table[identity], text=row['text'], title=row['name'])
    return dict(document, cards=table)


def enhance_pictures(card, into, table):
    """[(picture card, its current picture)] an enhance card reads, in the order it numbers them (<Picture 1> first)."""
    found = []
    for link in into.get(card['id'], []):
        source = table.get(link['from']['card'])
        if link.get('enabled') is not False and source is not None and link['use'] == 'reference' \
                and source_kind(source) == 'image' and current_ref(source):
            found.append((source['id'], current_ref(source)))
    return found[:ENHANCE_PICTURES]


def enhance_reads(card, into, table, cast_card):
    """enhance_pictures with those of the characters, scenes and props after them, as enhance_labels takes both."""
    own, read = enhance_pictures(card, into, table), canvas_rewrite.cast_read(card, into, table, cast_card)
    return own + [(key, key) for key in map(canvas_rewrite.picture_key, read['items'] if read else ())]


def enhance_labels(pictures, places):
    """{an enhance card's <Picture N>: the same picture's label in the card that takes its words, '' for one it does not
    have}. `places` is [(picture card, its picture, label)] of what that card sends."""
    by_card, by_ref = {}, {}
    for identity, ref, label in places:
        by_card.setdefault(identity, label)
        by_ref.setdefault(ref, label)
    return {'<Picture %d>' % number: by_card.get(identity) or by_ref.get(ref) or ''
            for number, (identity, ref) in enumerate(pictures, 1)}


def enhance_sig(words, pictures, target, skills=()):
    """The mark of what a card's words were written from. Without writing styles it is the one it was before there were any."""
    return text_mark('\n'.join([target, words, *pictures, *(json.dumps([skill.get('text') for skill in skills], ensure_ascii=False),) * bool(skills)]))


def enhance_need(document, card, into, table, *, force=False, cast_card=None):
    """What to write for an enhance card before the cards after it run, or None when its words stand: written by the
    person, nothing to write from, or written from the same (unless forced: the card's own re-enhance)."""
    state = enhance_state(card)
    words, pictures, marks = enhance_source(document, card, into, table)
    if force and not words:     # no text linked: the words written in the card itself
        words = (card.get('text') or '').strip()
    if not words or (by_hand(card) and not force):
        return None
    target, skills = enhance_target(document, card['id']), enhance_skills(card, into, table)
    video = enhance_video(document, card['id']) if target == 'video' else None
    # Words written for one video model are not another's: a change of the shot's model writes them again.
    read = canvas_rewrite.cast_read(card, into, table, cast_card)
    brief = canvas_rewrite.card_brief(words, len(pictures), read, target) if read else None
    # Another description, name or picture of somebody in them is something else to write from too.
    told = [brief['text'], *map(canvas_rewrite.picture_key, brief['media'])] if brief else []
    sig = enhance_sig(words, [*pictures, *told], 'video:' + video['video_model'] if video else target, skills)
    marks.update({link['from']['card']: input_mark(table[link['from']['card']]) for link in into.get(card['id'], ()) if link['use'] == 'reference'
                  and link.get('enabled') is not False and (table.get(link['from']['card']) or {}).get('type') == 'cast'})
    marks = {**marks, **{skill['id']: input_mark(skill) for skill in skills}}
    if not force and state.get('sig') == sig and (card.get('text') or '').strip() and not state.get('failed'):
        return None
    again = force and state.get('sig') == sig and bool((card.get('text') or '').strip()) and not state.get('failed')
    return dict(card=card['id'], words=words, pictures=pictures, target=target, sig=sig, marks=marks, seconds=None, force=force, again=again,
                **(dict(video=video) if video else {}), **(dict(brief=brief) if brief else {}),
                **(dict(skills=[dict(card=skill['id'], name=skill_name(skill), text=skill_text(skill)) for skill in skills]) if skills else {}))


def skill_text(card):
    """The words of a writing style card as a rewrite can take them. Far more than is read of it comes in short, so that the result
    says it was read in part; refused, it would be left out, and all the others with it (prompt_vlm.skills.usable)."""
    from .prompt_vlm.skills import BYTES
    return card['text'].encode('utf-8', 'replace')[:BYTES].decode('utf-8', 'ignore')


def skill_name(card):
    """What a writing style card is called, as short as the enhancement takes a name; its first words when nobody named it."""
    from .prompt_vlm.skills import NAME
    name = ' '.join((card.get('title') or '').split()) or ' '.join(card['text'][:NAME * 4].split()).lstrip('#- ') or 'Skill'
    return name.encode('utf-8', 'replace').decode('utf-8').replace('\0', '')[:NAME].strip() or 'Skill'


def enhance_request(info, canvas, ref, pictures_of):
    """The enhance job for an enhance_need. pictures_of(ref) is the media item of a picture ref, or None. Words that go
    to pictures only are written as the picture page writes them (metadata.canvas_enhance.picture, Jobs.start_vlm)."""
    origin = dict(canvas=canvas, card=info['card'], sig=info['sig'], marks=info.get('marks') or {}, force=bool(info.get('force')),
                  **(dict(again=True) if info.get('again') else {}),      # the same words once more: worded differently (Jobs.start_vlm)
                  **(dict(turn=TURN.get()) if TURN.get() else {}),
                  **(dict(skills=[skill['card'] for skill in info['skills']]) if info.get('skills') else {}),
                  **(dict(device=True) if info.get('device') else {}))    # written from another device's words (canvas_origin)
    if info['target'] == 'image':
        origin['picture'] = info.get('picture') or {}
    if info.get('video'):
        origin['video'] = info['video']
    request = dict(kind='enhance', text=info['words'], ref=ref, label='Prompt enhance',
                   seconds=info['seconds'] or DEFAULT_SECONDS, metadata=dict(canvas_enhance=origin))
    from .prompt_vlm.skills import usable
    skills = usable([dict(name=skill['name'], text=skill['text']) for skill in info.get('skills') or ()])
    if skills:
        request['skills'] = skills
    own = [(number, item) for number, item in enumerate(map(pictures_of, info['pictures']), 1) if item]
    items, brief = [item for _, item in own], info.get('brief')
    if brief:       # the characters, scenes and props it is written from, after its own pictures (canvas_rewrite.card_brief)
        items += brief['media']
        request['text'] = brief['text']
        if brief['media']:
            numbers = [number for number, _ in own] + list(range(len(info['pictures']) + 1, len(info['pictures']) + len(brief['media']) + 1))
            request['metadata'][canvas_rewrite.NOTE] = dict(brief['note'], numbers=numbers)
    if items:
        request['media'] = dict(references=items)
    return request


def compile_cards(document, order, *, canvas=None, explicit=(), cast_card=None, shot_prompt=None, versions=None,
                  mac=False, keep_problems=False, accepts=None, pictures=None, one_run=None, nodes=None, here=True, asked=None, starts=None, without_words=(),
                  many_to_h3=None, picture_room=None, lost=(), unmade=(), made_for=None, size_of=None):
    """(requests, rows, skipped). requests is the batch for Jobs; rows says which card and new version each request
    is (with the link problems found); skipped lists cards left out with a stable reason. `explicit` are the cards
    the person named. A locked card never runs, named or not (canvas item 23): it is skipped as locked. A card whose links ask what a request cannot take
    is skipped as invalid_links, unless `keep_problems` (plan shows them on the card's row instead). `cast_card(id)` reads a cast card; `shot_prompt(document, card, cast)` builds a
    script shot's prompt. `one_run(request)` says whether a request is made in one generation (one_generation).
    `nodes`: the plugin nodes there are, by card type (canvas_nodes); None where none can run.
    `here`: whether the run was asked for on this computer; a plugin runs for no other device (as its own queue has it),
    so its cards are then skipped, what they made before still given on. `asked`: an assistant's run (canvas_nodes.Asked), or
    one from another device (canvas_nodes.Away), which says of each plugin card whether it may run.
    `many_to_h3()` says whether more pictures than Qwen-Image takes go to H3 Image here (most_pictures).
    `picture_room(request)` says how many of a picture request's pictures this computer can use, None when all or unknown;
    `made_for(name)` the picture model a LoRA file was made for (picture_lora_models); `size_of(file)` an input picture's
    (width, height) or None, for one to be expanded.
    `without_words` are the shots the person agreed to make with an empty prompt, for this run alone. `lost` are the cards whose own file is
    not there any more (lost_files): what takes one waits for it to be chosen again (missing_file, with its `source`). `unmade` are the versions
    known to have no result (Runner.unmade)."""
    table = card_table(document)
    into = incoming_index(document)
    from .prompt_gaps import names_removed
    requests, rows, skipped, names = [], [], [], {}
    bring = Bring(document, names, pictures or {}, nodes)
    dropped = set()
    enhancing = {}  # {enhance card: its enhance_need or None}: one rewrite for all the shots that take its words
    for identity in order:
        card = table[identity]
        reason = None
        node = canvas_nodes.declared(card, nodes)
        if node is None and card['type'] not in RUNNABLE:
            reason = 'plugin_missing' if nodes is not None and is_node(card) else 'not_runnable'
        elif production_shot(card, canvas):
            reason = 'production'  # a shot of a production: retaken through its production, never as a new request
        elif card.get('locked'):
            reason = 'locked'
        elif node is not None and not here:
            reason = 'plugin_here_only'
        elif node is not None and asked is not None:
            reason = asked.refuses(node)
        links = into.get(identity, [])
        if reason is None and any(follows(link) and link['from']['card'] in dropped for link in links):
            reason = 'missing_upstream'
        # One made again in this same run gives its new version, not the file that is gone.
        gone = next((link['from']['card'] for link in links if link['from']['card'] in lost and link['from']['card'] not in names
                     and follows(link)), None)
        if gone is not None and reason in (None, 'missing_upstream'):
            reason = 'missing_file'
        picture = card['type'] == 'image'
        if node is not None and reason is None:
            request, problems = canvas_nodes.request_of(dict(cards=table), card, links, node, bring)
        else:
            problems = ((image_link_problems(document, card, links, bring, many_to_h3=many_to_h3, made_for=made_for) if picture else
                         link_problems(document, card, links, mac=mac, bring=bring)) if reason is None else [])
        if problems and not keep_problems:
            reason = 'invalid_links'
        wanted = wanted_media(card, links, table, unmade, bring) if reason is None else None
        if wanted:
            reason = 'wanted_media'
        after = shared_cards(identity, into, table) if reason is None else []
        shared = [card.get('text') or '' for card in after]
        cast_revisions, left_out, written_first = {}, [], []
        if reason is None and node is None:
            unsupported, refused, later = [], [], []
            prompts = {}
            # The one card whose words go into the request: a shot takes its last prompt link's, a picture its first's.
            worded = [table[l['from']['card']] for l in links if l['use'] == 'prompt' and l.get('enabled') is not False
                      and (table.get(l['from']['card']) or {}).get('type') in TEXT_CARDS]
            for source in worded if picture else worded[-1:]:
                if source['type'] == 'enhance':
                    if source['id'] not in enhancing:
                        # Asked for by name together with this card: written again, and this card waits for it.
                        enhancing[source['id']] = enhance_need(document, source, into, table, force=source['id'] in explicit, cast_card=cast_card)
                    if enhancing[source['id']] is not None:
                        # Should the rewrite fail, one that has words keeps them, and they are what is sent.
                        kept = (source.get('text') or '').strip() if enhancing[source['id']]['force'] else ''
                        prompts[source['id']] = kept or enhancing[source['id']]['words']
                        written_first.append(enhancing[source['id']])
                if picture and (written_first or source.get('text')):
                    break
            # Agreed to with an empty text card linked in: the box shows that card's words, none, so words still kept on the
            # shot itself are not sent either.
            from_card = card
            if identity in without_words and worded and not written_first and not (worded[-1].get('text') or '').strip():
                from_card = dict(card, settings=dict(card.get('settings') or {}, prompt=''))
            try:
                if picture:
                    request, cast_revisions = image_request(document, card, links, names, pictures or {}, prompts, shared, bring, size_of=size_of, cast_card=cast_card), {}
                else:
                    request, cast_revisions = card_request(document, from_card, links, names, cast_card=cast_card,
                                                           shot_prompt=shot_prompt, accepts=accepts, unsupported=unsupported,
                                                           pictures=pictures, left_out=left_out, refused=refused,
                                                           starts=starts, one_run=one_run, prompts=prompts, shared=shared,
                                                           agreed=identity in without_words, bring=bring, later=later)
                if later:
                    request.pop('freevideo_enhance', None)
                    request['prompt'] = later[-1]
            except ObjectError:
                request, reason = None, 'missing_upstream'
            # A cast card is several references (its pictures and its voice), so the engine's number is counted on
            # what is sent, not on the links.
            if request is not None and len((request.get('media') or {}).get('references') or ()) > reference_limit():
                over = dict(code='too_many_references', **({'kind': 'character'} if cast_revisions else {}))
                problems = [row for row in problems if row.get('code') != 'too_many_references'] + [over]
                if not keep_problems:
                    reason = 'invalid_links'
            fit = picture_room(request) if picture and picture_room is not None and request and request.get('images') and not problems else None
            if fit is not None:
                problems = [room_problem(fit)]
                if not keep_problems:
                    reason = 'invalid_links'
            if refused:
                problems = problems + refused
                if not keep_problems:
                    reason = 'invalid_links'
            if unsupported:
                problems = problems + [dict(code='unsupported_setting', field=field) for field in dict.fromkeys(unsupported)]
                if not keep_problems:
                    reason = 'unsupported_setting'
            if request is not None and not request.get('refine_from') and not request.get('prompt') and not request.get('expand'):
                if reason is None and identity in without_words and not picture and not written_first:
                    request.update(prompt='', allow_empty_prompt=True)
                else:
                    reason = 'empty_prompt'
            # The words it is made from name media that was removed: said, not generated without it. Those words only: the
            # one linked card's that is sent (a picture's first with any, a shot's last), else its own; none for a larger
            # copy, which sends no words, nor for a script's shot with no card linked in for them: they are the script's.
            own_words = from_card.get('settings') or {}
            own = None
            wordless = (request or {}).get('refine_from') or (not picture and own_words.get('shot') and shot_prompt is not None
                                                              and not any((source.get('text') or '').strip() for source in worded[-1:]))
            if reason in (None, 'empty_prompt') and not wordless:
                linked = [words for words in (prompts.get(source['id']) or source.get('text') for source in worded) if (words or '').strip()]
                own = linked[0 if picture else -1] if linked else own_words.get('prompt')
                if names_removed(own):
                    reason = 'removed_media'
            said_by = None      # the shared text card whose words it is, when they are not the card's own
            if reason is None and not (request or {}).get('refine_from'):
                said_by = next((card['id'] for card in after if names_removed(card.get('text'))), None)
                if said_by is not None:
                    reason = 'removed_media'
            # Words that point at a third picture where two are sent (written by hand, or copied from another card). Not the
            # words an enhance card is still to write from: those number that card's pictures.
            # Shared words number the card's own media whatever is before them.
            words = canvas_words.with_shared('', shared) if written_first or wordless or isinstance((request or {}).get('prompt'), dict) else (request or {}).get('prompt')
            mark = mark_without_media(dict(request, prompt=words)) if reason is None and node is None and not request.get('refine_from') else None
            if mark:
                reason = 'missing_media'
                said_by = next((card['id'] for card in after if mark in (card.get('text') or '')), None) if mark not in (own or '') else None
        if reason is None and asked is not None:
            reason = asked.takes('c%d' % len(requests), identity, request, node)
        if reason is not None:
            skipped.append(dict(card=identity, reason=reason, **({'problems': problems} if problems else {}),
                                **({'mark': mark} if reason == 'missing_media' else {}),
                                **({'said_by': said_by} if reason in ('removed_media', 'missing_media') and said_by else {}),
                                **({'source': gone} if reason == 'missing_file' else {}),
                                **({'wanted': wanted} if wanted else {}),
                                **(dict(download_bytes=canvas_nodes.would_fetch(node['models'])) if reason == 'plugin_model_missing' else {})))
            # A card left out still gives what it has to the cards after it (a locked shot its current version, a
            # text card its text); only one with nothing to give takes its followers out too.
            if (reason in ('empty_prompt', 'removed_media', 'missing_media', 'missing_file', 'wanted_media', 'invalid_links', 'missing_upstream') or reason.startswith('plugin_')) and not current_ref(card) and not results(card).get('outputs'):
                dropped.add(identity)
            continue
        name = 'c%d' % len(requests)
        names[identity] = name
        # A node whose result is words, or several, has no versions: what it made is on its card (canvas_store.results).
        version = None if node is not None and not canvas_nodes.own_version(node) else next_version(card) if versions is None else versions(card)
        request['ref'] = name
        words, then = request.pop('words', None), request.pop('then', None)
        request['metadata'] = dict(request.get('metadata') or {}, canvas=dict(canvas=canvas, card=identity, **({} if version is None else dict(version=version)),
                                                                              **(dict(words=words) if words else {})))
        if cast_revisions:
            request['metadata']['cast_revisions'] = cast_revisions
        by = plugin_wrote(card, table, links, node, bring)
        if by:
            request['metadata'][plugin_words.WROTE] = by
        requests.append(request)
        dropped_loras = lora_left_out(document, links, 'image' if picture else 'video') if node is None else []
        rows.append(dict(card=identity, version=version, problems=problems,
                         **(dict(voice_left_out=left_out) if left_out else {}),
                         **(dict(loras_left_out=dropped_loras) if dropped_loras else {}),
                         **(dict(enhance=written_first) if written_first else {}), **(dict(then=then) if then else {})))
        for info in written_first:  # the longest of the videos written for sets how long the rewrite is
            if picture:
                info['picture'] = info.get('picture') or picture_made(dict(lora_maker(document, links, card.get('settings') or {}, made_for), **request),
                                                                      len(request.get('images') or ()), bool(request.get('mask')), bool(request.get('loras')))
            else:
                info['seconds'] = max(info['seconds'] or 0, request.get('seconds') or DEFAULT_SECONDS)
    return requests, rows, skipped


def picture_made(settings, count, masked, loras):
    """What the words of a picture card are written for (Jobs.picture_rewrite): its shape, and what decides its model."""
    return dict({k: settings[k] for k in ('model', 'aspect', 'width', 'height') if settings.get(k) is not None},
                **(dict(images=count) if count else {}), **(dict(mask=True, model=MASK_MODEL) if masked else {}), **(dict(loras=True) if loras else {}))


def plugin_wrote(card, table, links, node, bring):
    """What plugins wrote of what this card's job is given, kept with it (agent/canvas_words.WROTE), or None. A shot of a
    script is made from the script's own words; a card with a title is listed by that."""
    settings, title = card.get('settings') or {}, plugin_words.whose(card, card.get('title'))
    by = plugin_words.taken(table, links, bring, first=card['type'] == 'image', own=plugin_words.whose(card, settings.get('prompt')))
    if by and (node is not None or settings.get('shot')):
        by.pop('prompt', None)
    if by and by.get('prompt') and not card.get('title'):
        by['title'] = by['prompt']
    if title:
        by = dict(by or dict(texts={}), title=title)
    return by if by and (by['texts'] or by.get('prompt') or by.get('title')) else None


def next_version(card, taken=None):
    taken = {version['id'] for version in card.get('versions') or []} if taken is None else taken
    number = len(taken) + 1
    while 'v%d' % number in taken:
        number += 1
    return 'v%d' % number


# Running a card N times (app/API.md, plan and run: repeat): N jobs in one batch, a seed for each by the card's
# seed_after, a new version for each.
REPEAT_MAX = 8
SEED_AFTER = ('randomize', 'fixed', 'increment', 'decrement')


def repeat_count(value):
    """The number of runs asked for: 1 when absent; an integer 1 to REPEAT_MAX, else invalid_repeat."""
    if value is None:
        return 1
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= REPEAT_MAX:
        raise RunError('invalid_repeat', 'repeat is a whole number from 1 to %d.' % REPEAT_MAX, path='/repeat')
    return value


def key_draws(*parts):
    """randbelow(bound) for a run's random seeds, drawn from what names the run (canvas, key, card) instead of chance:
    every run has a key of its own, so its seeds are new, and a retry of the same key, also after a restart, asks
    Jobs for the very same batch. Each call takes the next draw, so a seed already taken moves on to the next."""
    import hashlib
    import json
    drawn = [0]

    def randbelow(bound):
        text = json.dumps([*parts, drawn[0]], separators=(',', ':'))
        drawn[0] += 1
        return int.from_bytes(hashlib.sha256(text.encode('utf-8')).digest(), 'big') % bound
    return randbelow


def repeat_seeds(settings, count, *, randbelow=None):
    """The seed of each of `count` runs of a card, by its seed_after: the card's seed first (a random one when it has
    none), then a new random seed each (randomize, the default), or one up or one down each (increment, decrement;
    round within the seeds Jobs takes). fixed runs as increment, since one seed N times makes the same video N
    times."""
    from .agent.spec import MAX_SEED
    import secrets
    randbelow = randbelow or secrets.randbelow
    settings = settings or {}
    seed = settings.get('seed')
    base = seed if type(seed) is int and 0 <= seed <= MAX_SEED else randbelow(MAX_SEED + 1)
    rule = settings.get('seed_after') if settings.get('seed_after') in SEED_AFTER else 'randomize'
    if rule == 'randomize':
        seeds = [base]
        while len(seeds) < count:
            seed = randbelow(MAX_SEED + 1)
            if seed not in seeds:
                seeds.append(seed)
    else:
        step = -1 if rule == 'decrement' else 1
        seeds = [(base + step * index) % (MAX_SEED + 1) for index in range(count)]
    return seeds


def repeat_check(document, requests, rows, count):
    """Whether these cards can run `count` times each; invalid_repeat names the cards when not: one that follows
    another card of the same run (it would take one of its N results), one that refines a video, or more runs than
    one batch of Jobs takes."""
    if count == 1:
        return
    from .agent.schema import MAX_BATCH
    in_run = {row['card'] for row in rows}
    nodes = [row['card'] for request, row in zip(requests, rows) if request.get('kind') == 'plugin_node']
    if nodes:   # it has no seed: N runs would make the same thing N times
        raise RunError('invalid_repeat', 'A plugin card runs once at a time.', path='/repeat', nodes=nodes)
    into = incoming_index(document)
    following = [dict(card=row['card'], follows=link['from']['card']) for row in rows for link in into.get(row['card'], [])
                 if follows(link) and link['from']['card'] in in_run]
    if following:
        raise RunError('invalid_repeat', 'A card that follows another card of the same run runs once at a time.',
                       path='/repeat', following=following)
    # A refined video takes no seed of its own: N refinements of one video would be the same video N times.
    refining = [row['card'] for request, row in zip(requests, rows) if request.get('refine_from')]
    if refining:
        raise RunError('invalid_repeat', 'A card that refines a video runs once at a time.', path='/repeat',
                       refining=refining)
    if len(requests) * count > MAX_BATCH:
        raise RunError('invalid_repeat', 'At most %d runs at once.' % MAX_BATCH, path='/repeat', runs=len(requests) * count)


def named_jobs(value):
    """The requests of the same batch that a request takes something from ("@c0": a video it goes on from, a frame of
    one, what it waits for)."""
    if isinstance(value, dict):
        value = [item for key, item in value.items() if key not in ('metadata', 'prompt', 'text')] + (
            [value['prompt']] if isinstance(value.get('prompt'), dict) else [])
    elif isinstance(value, str):
        return {value[1:]} if value.startswith('@') else set()
    return set().union(*map(named_jobs, value)) if isinstance(value, list) else set()


def without_refused(requests, rows, refused):
    """(requests, rows, skipped) of a batch without the cards that cannot be made. `refused`: {card: its problems}. A card
    is left out with all its runs, and so is every card made from one left out (as `missing_upstream`): no part of it can
    be made as the canvas says."""
    left, gone = {}, set()
    for request, row in zip(requests, rows):    # in run order: what a card is made from comes before it
        if row['card'] not in left:
            if named_jobs(request) & gone:      # refused too, but only for what is missing
                left[row['card']] = dict(card=row['card'], reason='missing_upstream')
            elif row['card'] in refused:
                left[row['card']] = dict(card=row['card'], reason='invalid_request', problems=refused[row['card']])
        if row['card'] in left:
            gone.add(request['ref'])
    kept = [(request, row) for request, row in zip(requests, rows) if row['card'] not in left]
    return [request for request, _ in kept], [row for _, row in kept], list(left.values())


def refused_cards(problems, rows, places, first=0):
    """{card: its problems} from what Jobs says of a batch ("/jobs/3/seconds"): `places` is where each row's request is in
    it, right after the rewrite of its own words when it has one (with_rewrites). Empty when a problem is of no row (the
    batch itself): then nothing can be left out for it."""
    at, found, before = {}, {}, first
    for place, row in zip(places, rows):
        at.update((index, row['card']) for index in range(before, place + 1))
        before = place + 1
    for problem in problems:
        parts = str(problem.get('path') or '').split('/')
        card = at.get(int(parts[2])) if len(parts) > 2 and parts[1] == 'jobs' and parts[2].isdigit() else None
        if card is None:
            return {}
        told = request_problem(dict(problem, path='/' + '/'.join(parts[3:])))
        if told not in found.setdefault(card, []):
            found[card].append(told)
    return found


def still_written(infos, enhances, rows, forced):
    """The rewrites that a card still in the batch takes, or that were asked for by name."""
    wanted = {info['card'] for row in rows for info in row.get('enhance', ())} | {info['card'] for info in forced}
    kept = [(card, job) for card, job in zip(infos, enhances) if card in wanted]
    return {card: infos[card] for card, _ in kept}, [job for _, job in kept]


def with_rewrites(requests):
    """(the batch to submit, where each request of `requests` is in it). A video whose card has prompt enhance on
    (settings.freevideo_enhance, written as the run starts) goes after a prompt-rewrite job of its own and takes that
    job's text as its prompt; when the rewrite does not come through (no prompt model, a failure) it is made from the
    words as written and its result says so (Jobs.ready, prompt_fallback). Shared words are not rewritten: they go after either
    (`then`, card_request). The same job an enhance card runs, the same
    one the prompt panel's Enhance starts: no path of the canvas's own."""
    from .prompt_vlm.skills import usable
    batch, places = [], []
    for request in requests:
        enhance = request.get('freevideo_enhance') if request.get('kind', 'generate') == 'generate' else None
        body = enhance.get('body') if isinstance(enhance, dict) else None
        words = request.get('prompt')
        if not isinstance(body, dict) or not isinstance(words, str) or not words.strip():
            places.append(len(batch))
            # Words an enhance card writes first are not written a second time by the shot's own switch.
            batch.append({k: v for k, v in request.items() if k != 'freevideo_enhance'} if isinstance(words, dict) else request)
            continue
        ref = 'w%d' % len(batch)
        by = (request.get('metadata') or {}).get(plugin_words.WROTE)
        read = enhance.get('read') or {}        # who is in it and the pictures that show them (canvas_rewrite.shot_brief)
        note = {**({plugin_words.WROTE: by} if by else {}), **({canvas_rewrite.NOTE: read['note']} if read.get('note') else {})}
        batch.append(dict(kind='enhance', ref=ref, text=body.get('text') if isinstance(body.get('text'), str) else words,
                          seconds=body.get('seconds') or request.get('seconds') or 10,
                          **({'skills': styles} if (styles := usable(body.get('skills'))) else {}),
                          **(dict(media=read['media']) if read.get('media') else {}), **(dict(metadata=note) if note else {})))
        places.append(len(batch))
        batch.append({**{k: v for k, v in request.items() if k != 'freevideo_enhance'},
                      'prompt': dict(from_job='@' + ref, fallback=words, **(dict(then=enhance['then']) if enhance.get('then') else {}))})
    return batch, places


def repeat_batch(document, requests, rows, count, *, canvas=None, key=None, randbelow=None):
    """The batch and rows for `count` runs of each card (see repeat_check): (requests, rows), each row with its seed
    and repeat={index, count, versions}; the same lists for one run. Random seeds come from key_draws(canvas, key,
    card) unless `randbelow` is given."""
    if count == 1:
        return requests, rows
    from copy import deepcopy
    repeat_check(document, requests, rows, count)
    table = card_table(document)
    batch, expanded = [], []
    for request, row in zip(requests, rows):
        card = table[row['card']]
        seeds = repeat_seeds(card.get('settings'), count,
                             randbelow=randbelow or key_draws(canvas, key, row['card']))
        taken = {version['id'] for version in card.get('versions') or []}
        versions = [row['version']]
        taken.add(row['version'])
        while len(versions) < count:
            versions.append(next_version(card, taken))
            taken.add(versions[-1])
        for index, (seed, version) in enumerate(zip(seeds, versions)):
            copy = deepcopy(request)
            copy['ref'] = 'c%d' % len(batch)
            copy['seed'] = seed
            repeat = dict(index=index + 1, count=count, versions=list(versions))
            copy['metadata']['canvas'] = dict(copy['metadata']['canvas'], version=version, repeat=repeat)
            batch.append(copy)
            expanded.append(dict(row, version=version, seed=seed, repeat=repeat))
    return batch, expanded


def reference_limit():
    """The references one request takes, the number the Agent's planner fills up to (agent/drama.py)."""
    from .agent import drama
    return drama.MAX_REFERENCES


# What each use takes: continue and refine a video; frames a picture or a video's frame; the prompt a text card.
USE_TAKES = dict(shared=('text',), continue_=('video',), refine=('video',), first=('video', 'image'), last=('video', 'image'),
                 middle=('video', 'image'), prompt=('text',), reference=('video', 'image', 'audio', 'cast'),
                 sound=('video', 'audio', 'cast'), clip=('video', 'image', 'audio'), lora=('lora',))

# What a shot takes a picture card's picture for: one that is still to be made is waited for.
PICTURE_USES = ('first', 'last', 'middle', 'reference')


def source_kind(card):
    if card['type'] in ('shot',):
        return 'video'
    if card['type'] == 'enhance':  # the words it wrote, as a text card's
        return 'text'
    if card['type'] in ('image', 'text', 'cast', 'lora', 'skill', 'agent'):
        return card['type']
    return ref_kind(current_ref(card) or '')


def ref_kind(ref):
    if ref.startswith(('input:', 'import:')):
        extension = ref.rsplit('.', 1)[-1].lower() if '.' in ref else ''
        return INPUT_KINDS.get(extension, 'video' if ref.startswith('import:') else 'image')
    return 'image' if ref.startswith('image:') else 'video'


# What a shot made from a picture cannot run without (settings.wants): the picture's own use there and the wanted item's.
# app/src/links/wants.ts WANTS has the same, and the sound such a shot can do without.
WANTED = dict(last=('first', 'last'), motion=('reference', 'reference'))


def upscales(card):
    """Whether a shot card makes a larger copy of the video linked into it, also before one is linked: its settings say how
    (upscale_to) and that it waits for a video (wants). In canvases of earlier versions ordinary shots have the first too: made
    after an upscaled video they took over its settings, or they were cut loose from theirs and written in since.
    app/src/links/uses.ts upscales has the same."""
    settings = card.get('settings') or {}
    return card.get('type') == 'shot' and settings.get('wants') == 'video' and isinstance(settings.get('upscale_to'), str) \
        and not str(settings.get('prompt') or '').strip()


def wanted_media(card, links, table, unmade=(), bring=None):
    """What the shot was made for and still lacks, or None: nothing once it has a video (`unmade`: the versions without a
    result), or the picture it was made from is gone. An item that is turned off is there. `bring`: a plugin node's video counts too. An upscale card lacks its video
    whenever it uses none, made or not."""
    if upscales(card):
        return None if any(link['use'] == 'refine' and link.get('enabled') is not False for link in links) else 'video'
    settings = card.get('settings') or {}
    wants = settings.get('wants')
    if card['type'] != 'shot' or not isinstance(wants, str) or wants not in WANTED \
            or any(version.get('ref') not in unmade for version in card.get('versions') or []):
        return None
    base, use = WANTED[wants]
    # A picture and the video to follow are references both: the picture is known by its card, the video by its kind.
    has = any(link['use'] == base and (wants != 'motion' or link['from']['card'] == settings.get('wants_from')) for link in links)
    kind = bring.kind if bring is not None else lambda link, source: source_kind(source)
    there = any(link['use'] == use and (wants != 'motion' or link['from']['card'] in table and kind(link, table[link['from']['card']]) == 'video')
                for link in links)
    return wants if has and not there else None


def speaks_line(card, links):
    """Whether the words of the shot are what its person is to say: made to speak (settings.wants), its picture in use, and
    no recording played instead. A later version is told the same as the first. The page decides alike
    (app/src/links/spokenLine.ts; both are tested on tests/fixtures/spoken_line.json)."""
    used = [link for link in links if link.get('enabled') is not False]
    return card['type'] == 'shot' and (card.get('settings') or {}).get('wants') == 'sound' and any(link['use'] == 'first' for link in used) \
        and not any(link['use'] == 'sound' and link.get('mode') == 'original' for link in used)


# Words that say themselves who speaks, name a person or a file with @, or are written for the model already: sent as they are.
NOT_A_LINE = re.compile(r'“[^”]*”|"[^"]*"|「[^」]*」|『[^』]*』|(?:[说說]道?|喊|唱)\s*[:：]|\bsays\s*[:："]|<d>|\[Shot|integrated_multimodal_description'
                        r'|(?:^|[^A-Za-z0-9._-])@\S|<(?:Picture|Video|Audio) ?\d', re.I)


def line_language(words):
    """The language tag of a line to be said, or None: not a bare line, or in a script the model is given no tag for."""
    if NOT_A_LINE.search(words):
        return None
    for letters, name in (('[\u3040-\u30ff]', 'Japanese'), ('[\uac00-\ud7a3]', 'Korean'), ('[\u3400-\u4dbf\u4e00-\u9fff]', 'Chinese')):
        if re.search(letters, words):
            return name
    # Latin letters, and those alone: Greek or Cyrillic with a Latin name in it is not English.
    letters = [letter for letter in words if letter.isalpha()]
    return 'English' if letters and all(letter < '\u0250' or '\u1e00' <= letter <= '\u1eff' for letter in letters) else None


def spoken_line(words, references=()):
    """The prompt that has the person of the first frame say `words`, to the letter; None where they are sent as written.
    `references`: the media sent beside the first frame. With any, that frame is no numbered picture for the model (it is
    placed in the video, media_request.keyframes_as_guides) and is named in words."""
    language = line_language(words)
    if language is None:
        return None
    from .agent import cast_mention
    who = 'The person in the first frame' if references else 'The person shown in <Picture 1>'
    # The first sound is the voice: numbered <Audio 1> as the model hears them.
    voice = any(item.get('voice_only') or cast_mention.AUDIO.search(reference_file(item)) for item in references)
    says = 'says in the voice of <Audio 1>' if voice else 'says in a clear, natural voice'
    return '\n\n'.join([
        *([] if references else ['For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.']),
        'integrated_multimodal_description: [Shot 1] %s keeps their appearance, clothing and place in the frame. The camera holds '
        'a static shot. %s (S1) looks toward the camera, with natural small head movements, and %s: <d>[%s] %s</d> After the line '
        'they close their mouth and give a slight smile.%s' % (who, who, says, language, words,
                                                              ' <Audio 1> is the voice-timbre reference for this person (S1).' if voice else ''),
        'overall_soundscape: The voice, close and clear, with faint ambience that fits the scene in the picture.',
        'non_diegetic_music: N/A'])


class Bring:
    """What a link brings to the card it ends at: (kind, items), items references, {'text'} or a card of this same run
    ({'from_job'}); none when the source has nothing yet. `node(link)` is the same for what plugin nodes make, None for
    any other source."""

    def __init__(self, document, names, pictures, nodes):
        self.table, self.names, self.pictures, self.nodes = card_table(document), names, pictures, nodes
        self.places = canvas_nodes.made_places(document)

    def node(self, link):
        return canvas_nodes.brought(link, self.table, self.nodes, self.names, self.places, current_ref, ref_kind)

    def kind(self, link, source):
        found = self.node(link)
        return found[0] if found is not None else source_kind(source)

    def many(self, link):
        return canvas_nodes.is_many(link, self.table, self.nodes)

    def __call__(self, link):
        found = self.node(link)
        if found is not None:
            return found
        source = self.table.get(link['from']['card'])
        if source is None:
            return None, []
        kind = source_kind(source)
        if source['id'] in self.names:
            return kind, [dict(from_job='@' + self.names[source['id']])]
        if kind == 'text':
            return kind, [dict(text=source['text'])] if source.get('text') else []
        ref = current_ref(source) or ''
        if ref in self.pictures:   # a picture made on this canvas: its file
            folder, _, name = self.pictures[ref].rpartition('/')
            return kind, ['image:' + name if folder == IMAGE_FOLDER else 'input:' + self.pictures[ref]]
        if ref.startswith('job:'):
            return kind, [dict(from_job=ref[4:])]
        return kind, [ref] if is_result_ref(ref) else []


def takes_kind(use, kind):
    return kind in USE_TAKES.get('continue_' if use == 'continue' else use, ())


def takes(use, source):
    if use == 'shared':     # words as they stand: a prompt enhance card gives a prompt alone
        return source['type'] == 'text'
    return takes_kind(use, source_kind(source))


# Cards that send nothing down a link: a join card's result is a card of its own (app/src/join), not the join card.
NO_OUTPUT = ('segment', 'script', 'join')


def lora_row(card):
    """The LoRA a LoRA card sends, {name, strength}; None when it sends nothing: switched off, at strength 0, or no
    file chosen yet (lora_not_chosen names the last on the link)."""
    settings = card.get('settings') or {}
    name = settings.get('name')
    strength = settings.get('strength', 1.)
    if lora_unused(settings) or not isinstance(name, str) or not name.strip():
        return None
    return dict(name=name, strength=strength)


def lora_unused(row):
    """A LoRA row (a card's own, or a LoRA card's settings) that does nothing: switched off, or at strength 0. One rule
    for the rows of a picture card (loras_on) and for the LoRA cards linked in (lora_row)."""
    return isinstance(row, dict) and (row.get('enabled') is False or row.get('strength', 1.) == 0)


LORA_FITS = ('video', 'image')  # what a LoRA card says its file is for; 'both', nothing, or any other word says nothing


def lora_misfit(card, kind):
    """True when the LoRA card says its file is for the other kind of card than `kind` ('video' for a shot, 'image' for
    a picture card). Only a clear 'video' or 'image' that differs counts; anything else is sent as before, for the
    request's own checks to name."""
    fits = (card.get('settings') or {}).get('fits')
    return fits in LORA_FITS and kind in LORA_FITS and fits != kind


def lora_cards(document, links, kind=None):
    """(link, row) of each LoRA card linked into a card that sends a LoRA, in link order; `row` is None for one left out
    because its file is for the other kind of card (`kind`)."""
    table = card_table(document)
    for link in links:
        if link['use'] != 'lora' or link.get('enabled') is False:
            continue
        source = table.get(link['from']['card'])
        row = lora_row(source) if source is not None and source['type'] == 'lora' else None
        if row is not None:
            yield link, (None if kind and lora_misfit(source, kind) else row)


def linked_loras(document, links, kind=None):
    """The LoRAs of the LoRA cards linked into a card, in link order. The same file linked twice is one row at the first
    place and the later strength. A LoRA that says it is for the other kind of card is left out (lora_left_out names
    it)."""
    rows = {}
    for _, row in lora_cards(document, links, kind):
        if row is not None:
            rows[row['name']] = row
    return list(rows.values())


LORA_MODELS = ('qwen-image-2.1-turbo', 'moss-image-sft')  # the picture models that take LoRAs


def picture_lora_models(document, links, settings, made_for=None):
    """The picture models the LoRAs on a picture card were made for, in order: what the file says (`made_for(name)`), else
    Qwen-Image for the rows a card keeps itself, and for a linked LoRA card what it kept when its file was chosen
    (`image_model`; a card made before that was kept says nothing). None for one nobody can tell, which the picture
    service names when it reads the file."""
    told = lambda name: made_for(name) if made_for is not None else None
    own = loras_on(settings) or []      # malformed rows stay as they are, for the request's checks to name
    table, found = card_table(document), [isinstance(row, dict) and isinstance(row.get('name'), str) and told(row['name']) or MASK_MODEL
                                          for row in (own if isinstance(own, list) else [own])]
    for link, row in lora_cards(document, links, 'image'):
        if row is not None:
            said = told(row['name']) or (table[link['from']['card']].get('settings') or {}).get('image_model')
            found.append(said if said in LORA_MODELS else None)
    return list(dict.fromkeys(found))


def lora_maker(document, links, settings, made_for=None):
    """{model} of the picture model a card's LoRAs were made for, which makes its picture when the card names none."""
    known = [maker for maker in picture_lora_models(document, links, settings, made_for) if maker]
    return dict(model=known[0]) if known else {}


def lora_left_out(document, links, kind):
    """The linked LoRAs not sent because their file is for the other kind of card: [{link, name}]."""
    return [dict(link=link['id'], name=lora_row(card_table(document)[link['from']['card']])['name'])
            for link, row in lora_cards(document, links, kind) if row is None]


def merged_loras(own, linked):
    """The LoRAs a card's own settings name (a 0.6 card's), then those of the LoRA cards linked in. A malformed list of
    its own stays as it is, for the request's checks to name."""
    if not linked:
        return own
    if own is None:
        return linked
    if not isinstance(own, list):
        return own
    rows = {}
    for row in [*own, *linked]:
        name = row.get('name') if isinstance(row, dict) else row
        rows[name if isinstance(name, str) else id(row)] = row
    return list(rows.values())


def lora_problems(document, links):
    """A LoRA card linked in that is on but has no file chosen: the link is named."""
    table = card_table(document)
    rows = []
    for link in links:
        source = table.get(link['from']['card'])
        if link['use'] != 'lora' or link.get('enabled') is False or source is None or source['type'] != 'lora':
            continue
        settings = source.get('settings') or {}
        if settings.get('enabled') is not False and not (isinstance(settings.get('name'), str) and settings['name'].strip()):
            rows.append(dict(code='lora_not_chosen', link=link['id'], use='lora'))
    return rows


def link_problems(document, card, links, *, mac=False, bring=None):
    """What the incoming links ask that the request cannot take, in the codes the page shares (app/src/links)."""
    table = card_table(document)
    problems = []
    counted = {}
    for link in links:
        source = table.get(link['from']['card'])
        if link.get('enabled') is False:
            continue  # kept on the card, not used, counted in no limit
        counted[link['use']] = counted.get(link['use'], 0) + 1
        if source is not None and source['type'] in NO_OUTPUT:
            problems.append(dict(code='no_output', link=link['id'], use=link['use']))
        elif source is not None and bring is not None and (made := bring.node(link)) is not None:
            kind = bring.kind(link, source)
            if link['use'] in ('continue', 'refine') and not str(next(iter(made[1]), '')).startswith('work:'):   # those take a video of the library, not one still to be made
                problems.append(dict(code='wrong_use', link=link['id'], use=link['use']))
            elif kind is not None and not takes_kind(link['use'], kind):
                problems.append(dict(code='wrong_kind', link=link['id'], use=link['use'], kind=kind))
        elif source is not None and not takes(link['use'], source):
            problems.append(dict(code='wrong_kind', link=link['id'], use=link['use'], kind=source_kind(source)))
    if counted.get('reference', 0) + counted.get('sound', 0) > reference_limit():
        problems.append(dict(code='too_many_references'))
    # A shot that extends a video takes a last and middle frames in their place, but on a Mac; its first is the video's last.
    placed = counted.get('continue') and not mac
    if counted.get('middle') and mac and not (counted.get('first') and counted.get('last')):
        problems.append(dict(code='middle_needs_first_last'))
    if sum(1 for link in links if link['use'] == 'sound' and link.get('mode') == 'original') > 1:
        problems.append(dict(code='original_sound_taken'))
    if counted.get('continue'):
        for link in links:
            if link['use'] in (('first',) if placed else ('first', 'last', 'middle')):
                problems.append(dict(code='continued_no_first' if placed else 'continued_only_references', link=link['id'], use=link['use']))
    if counted.get('refine') and card.get('type') == 'shot':
        # A shot that refines a video is that video made again: it takes nothing else.
        for link in links:
            if link['use'] != 'refine' and link.get('enabled') is not False:
                problems.append(dict(code='refine_only', link=link['id'], use=link['use']))
    if mac and (counted.get('reference') or counted.get('sound')) and any(counted.get(use) for use in ('first', 'last', 'middle')):
        problems.append(dict(code='mac_mixed_layout'))
    for link in links:  # an area to draw again is a picture card's; a shot would drop it without a word
        if link.get('enabled') is not False and link.get('mask'):
            problems.append(dict(code='mask_on_picture_only', link=link['id'], use=link['use']))
    return problems + lora_problems(document, links)


# Picture cards: an image request (agent schema.image) from the card's prompt and the pictures linked into it, the
# picture to change (refine) first, then the references, as many as the model takes (most_pictures); a refine link's
# mask (a picture of the area to draw again, white where it changes) makes it an edit of that area, which only
# Qwen-Image does.
IMAGE_USES = ('refine', 'reference', 'prompt', 'shared')
IMAGE_SETTINGS = ('width', 'height', 'aspect', 'model', 'tier', 'seed', 'loras')
MASK_MODEL = 'qwen-image-2.1-turbo'
WORDS_ONLY_MODEL = 'moss-image-sft'  # reads no pictures


def loras_on(settings):
    """The LoRA rows of a picture card that are used: those switched off or at strength 0 do nothing
    (image_gen/loras.validate_selection); anything malformed stays, for the request's checks to name."""
    rows = settings.get('loras')
    if not isinstance(rows, list):
        return rows
    return [row for row in rows if not lora_unused(row)]


def expanding(card, links):
    """The card's settings.expand (whole pixels to paint at each side, and the source's size when the frame was set) when
    it applies, else None: without a picture to change, or with an area to change, the card is an ordinary one again."""
    asked = (card.get('settings') or {}).get('expand')
    sides = ('left', 'top', 'right', 'bottom')
    if not isinstance(asked, dict) or any(type(asked.get(key)) is not int for key in (*sides, 'width', 'height')):
        return None
    if min(asked[side] for side in sides) < 0 or not any(asked[side] for side in sides) or min(asked['width'], asked['height']) <= 0:
        return None
    refines = [link for link in links if link.get('enabled') is not False and link['use'] == 'refine']
    return asked if refines and not any(link.get('mask') for link in refines) else None


def expand_sides(asked, size):
    """The sides for a source that is now `size`: a picture made again larger or smaller keeps the frame's proportions."""
    sides = {side: asked[side] for side in ('left', 'top', 'right', 'bottom')}
    if size is None or tuple(size) == (asked['width'], asked['height']):
        return sides
    scaled = {side: round(value * (size[0] / asked['width'] if side in ('left', 'right') else size[1] / asked['height']))
              for side, value in sides.items()}
    if not any(scaled.values()):    # something is still asked for: never a frame with nothing to paint
        scaled[max(sides, key=sides.get)] = 1
    return scaled


def most_pictures(model, masked, loras, count=0, many_to_h3=None):
    """How many pictures a picture card's request takes, by the model that will make it (`model`: the one the card
    names, or the one its LoRAs were made for). An area to change is Qwen-Image's, and so are LoRAs that do not say; a
    card that names no model goes to H3 Image when it has more pictures than Qwen-Image takes (agent jobs
    made_with), where that can be (`many_to_h3()`, asked only when `count` needs it). MOSS-Image reads none, which
    image_link_problems names on its own."""
    from .image_gen.service import H3_MAX_IMAGES, MAX_IMAGES
    if masked or model == MASK_MODEL or not model and loras:
        return MAX_IMAGES
    if not model and count > MAX_IMAGES and many_to_h3 is not None and not many_to_h3():
        return MAX_IMAGES
    return H3_MAX_IMAGES


def room_problem(most):
    """This computer's own number, below the model's: `here` tells the two apart, and the assistant says `message`."""
    return dict(code='too_many_references', most=most, here=True, message='This computer can use 1 reference image at a time.'
                if most == 1 else 'This computer can use up to %d reference images at a time.' % most)


def image_link_problems(document, card, links, bring=None, *, many_to_h3=None, made_for=None):
    """What the links into a picture card ask that an image request cannot take (codes as link_problems)."""
    table = card_table(document)
    problems, pictures, refines = [], 0, 0
    for link in links:
        if link.get('enabled') is False:
            continue
        source, use = table.get(link['from']['card']), link['use']
        if use == 'lora':
            if source is not None and source['type'] != 'lora':
                problems.append(dict(code='wrong_kind', link=link['id'], use=use, kind=source_kind(source)))
            continue
        if use not in IMAGE_USES:
            problems.append(dict(code='wrong_use', link=link['id'], use=use))
            continue
        if source is not None and source['type'] in NO_OUTPUT:
            problems.append(dict(code='no_output', link=link['id'], use=use))
            continue
        kind = None if source is None else bring.kind(link, source) if bring is not None else source_kind(source)
        if kind != ('text' if use in ('prompt', 'shared') else 'image') or use == 'shared' and not takes(use, source):
            problems.append(dict(code='wrong_kind', link=link['id'], use=use, kind=kind))
            continue
        if use not in ('prompt', 'shared'):
            pictures += 1
            refines += use == 'refine'
        if link.get('mask') and use != 'refine':
            problems.append(dict(code='mask_on_refine_only', link=link['id'], use=use))
    settings = card.get('settings') or {}
    # An area to change goes to Qwen-Image whatever the card names (image_request).
    masked = any(link.get('mask') and link['use'] == 'refine' and link.get('enabled') is not False for link in links)
    # A LoRA works with the model it was made for: that one makes the picture, or the model that will is named.
    makers = picture_lora_models(document, links, settings, made_for)
    known = [maker for maker in makers if maker]
    expand = expanding(card, links) is not None     # Qwen-Image's too, and of one picture
    masked = masked or expand
    model = MASK_MODEL if masked else settings.get('model') or (known[0] if known else MASK_MODEL if makers else None)
    # One made for the model that reads words alone cannot go with a picture, whichever model is chosen.
    if pictures and known == [WORDS_ONLY_MODEL]:
        problems.append(dict(code='lora_words_only'))
    else:
        if pictures and model == WORDS_ONLY_MODEL:
            problems.append(dict(code='model_takes_no_pictures'))
        if len(known) > 1:
            problems.append(dict(code='mixed_lora_models'))
        elif known and known[0] != model or makers and model not in LORA_MODELS:
            problems.append(dict(code='model_takes_no_loras', model=(known or [MASK_MODEL])[0]))
    most = 1 if expand else most_pictures(model, masked, makers, pictures, many_to_h3)
    if pictures > most:
        problems.append(dict(code='too_many_references', most=most))
    if refines > 1:
        problems.append(dict(code='one_refine'))
    # Made to change a part of its picture, and nobody has marked which yet: the whole picture is not made again instead.
    if refines and settings.get('part') is True and not any(link.get('mask') for link in links if link['use'] == 'refine' and link.get('enabled') is not False):
        problems.append(dict(code='area_missing'))
    return problems + lora_problems(document, links)


def picture_file(ref, pictures):
    """The input file a picture source gives (a picture of the history, an input picture, a finished picture job)."""
    try:
        kind, identity = parse(ref)
    except ObjectError:
        return None
    if kind == 'image':
        return IMAGE_FOLDER + '/' + identity
    if kind == 'input':
        return identity
    return pictures.get(ref) if kind == 'job' else None


def image_request(document, card, links, names, pictures, prompts=None, shared=(), bring=None, *, size_of=None, cast_card=None):
    """A picture card's request. ObjectError when a source has no picture yet, or makes its picture in this same run
    (the request takes files, not a job of the batch). `shared`: the words put after its prompt (shared_cards)."""
    table = card_table(document)
    settings = dict(card.get('settings') or {})
    request, images, mask, places = dict(kind='image'), [], None, []
    used = [link for link in links if link.get('enabled') is not False and link['use'] in ('refine', 'reference')]
    for link in sorted(used, key=lambda link: (link['use'] != 'refine', link.get('order', 0))):
        source = table.get(link['from']['card'])
        if source is None:
            raise ObjectError('The link starts at a card that is gone')
        made = bring.node(link) if bring is not None else None
        if (made[0] if made is not None else source_kind(source)) != 'image':
            continue  # named on the card's row (image_link_problems), never sent
        if made is not None:
            images.append(node_media(made[1], bring.many(link), pictures))
            if link['use'] == 'refine' and isinstance(link.get('mask'), str) and link['mask']:
                mask = link['mask']
            continue
        if link['from']['card'] in names:
            raise ObjectError('The source card makes its picture in this same run')
        file = picture_file(current_ref(source), pictures)
        if file is None:
            raise ObjectError('The source card has no picture yet')
        images.append(file)
        places.append((source['id'], current_ref(source), '<Picture %d>' % len(images)))
        if link['use'] == 'refine' and isinstance(link.get('mask'), str) and link['mask']:
            mask = link['mask']
    prompts, prompt = prompts or {}, None
    for link in links:
        source = table.get(link['from']['card']) if link.get('enabled') is not False and link['use'] == 'prompt' else None
        if source is None or source['type'] not in TEXT_CARDS:
            continue
        labels, reads = {}, []
        if source['type'] == 'enhance':
            into = incoming_index(document)
            labels, reads = enhance_labels(enhance_reads(source, into, table, cast_card), places), canvas_rewrite.read_before(source, into, table, cast_card)
        people = canvas_rewrite.nobody(reads) if reads else None        # a picture card has none: its words have their plain names
        if source['id'] in prompts:  # an enhance card to be written first: what it is written from is the fallback
            prompt = prompts[source['id']]
            if prompt == (source.get('text') or '').strip():    # its own words, which number its own pictures
                prompt = canvas_words.placed(prompt, labels)
            request['words'] = canvas_words.frame(labels, people)
        elif source.get('text'):
            prompt = canvas_words.placed(source['text'], labels)
        if prompt:
            if people and isinstance(prompt, str):
                prompt = canvas_words.named(prompt, people['names'], people['instead'], people.get('also'))
            break
    if bring is not None:
        prompt = next((words for words in (node_words(bring, link) for link in links if link.get('enabled') is not False and link['use'] == 'prompt') if words), prompt)
    if prompt is None and isinstance(settings.get('prompt'), str):
        prompt = settings['prompt'].strip()
    then = canvas_words.with_shared('', shared).rstrip()     # the end of the prompt, to the letter (canvas_words.shared_with)
    if then and any(source in prompts for source in (link['from']['card'] for link in links)):
        request['words'] = canvas_words.frame((request.get('words') or {}).get('labels'), (request.get('words') or {}).get('people'), shared=len(then))
    if isinstance(prompt, dict):        # a plugin's node writes it in this same run: they go after that (plugin_jobs.fill)
        prompt = dict(prompt, then=then) if then else prompt
    else:
        prompt = '\n'.join(text for text in (prompt or '', then) if text.strip())     # always at its very end
    if prompt:
        request['prompt'] = prompt
    if images:
        request['images'] = images
    for key in IMAGE_SETTINGS:
        if settings.get(key) is not None:
            request[key] = settings[key]
    loras = merged_loras(loras_on(settings) if request.get('loras') is not None else None, linked_loras(document, links, 'image'))
    if loras:
        request['loras'] = loras
    else:
        request.pop('loras', None)
    if mask:
        request.update(mask=mask, model=MASK_MODEL)
        request.pop('tier', None)
    asked = expanding(card, links)
    if asked is not None and images:
        request.update(images=images[:1], model=MASK_MODEL, expand=expand_sides(asked, size_of(images[0]) if size_of else None))
        # The finished size follows from the picture and its sides.
        for key in ('width', 'height', 'aspect', 'tier'):
            request.pop(key, None)
        return request
    # A size or a shape, never both (as a shot card's request).
    if 'width' in request and 'height' in request:
        request.pop('aspect', None)
    else:
        request.pop('width', None)
        request.pop('height', None)
        # Until a frame is chosen the card is drawn in this one and its Frame key says it: so it is what is asked for.
        request.setdefault('aspect', DEFAULT_FRAME['image'])
    return request


EDIT_LEAST = 256            # the smallest side a picture is made in
EDIT_MOST = 2048            # the longer side of a new card made from a photo, as its settings show it
EDIT_STEP = 32              # a picture is made in multiples of this; any other side is rounded down by itself
EDIT_ROOM = .9              # how far a side may be from the one asked so that the picture keeps its shape


def edited_size(size, most=None):
    """{width, height} to change a picture of `size` in: its own shape, no smaller than a picture is made and, for a
    card that keeps it as a setting, no larger than `most` along its longer side. {} for a picture that cannot be read.
    The sides are ones a picture can be made in: of those near it the pair nearest to its shape, then to its size, so
    that the new picture lies edge to edge with the old one (1600x1067 is made in 1632x1088, not in 1600x1056)."""
    if not size:
        return {}
    grow = max(1., EDIT_LEAST / min(size))
    if most is not None:
        grow = min(grow, max(most / max(size), EDIT_LEAST / min(size)))
    asked = [round(side * grow) for side in size]

    def near(side):
        down = side // EDIT_STEP
        # A large one is never made larger still.
        up = min(EDIT_MOST // EDIT_STEP, max(down + 1, int(side / EDIT_ROOM) // EDIT_STEP)) if side < EDIT_MOST else down
        least = min(down, math.ceil(max(EDIT_LEAST, side * EDIT_ROOM) / EDIT_STEP))
        return [step * EDIT_STEP for step in range(least, up + 1)]

    def off(pair):
        shape = abs(pair[0] * size[1] / (pair[1] * size[0]) - 1)
        return max(.001, shape), abs(pair[0] * pair[1] - asked[0] * asked[1])
    width, height = min(((w, h) for w in near(asked[0]) for h in near(asked[1])), key=off)
    return dict(width=width, height=height)


def edited_in_place(document, sources, words, size_of):
    """The canvas as it is compiled when finished pictures are changed as `words` say, instead of made anew: each card
    of `sources` ({card: the picture it is made from}) reads that picture and those words, nothing else, and keeps its
    shape. size_of(ref): the (width, height) of a picture, or None. The canvas itself is not touched: only the new
    versions are written."""
    table, links = card_table(document), [link for link in link_list(document) if link['to']['card'] not in sources]
    for identity, ref in sources.items():
        card = table[identity]
        now, settings = '~now.' + identity, dict(prompt=words, **edited_size(size_of(ref)))
        model = (card.get('settings') or {}).get('model')
        if model not in (None, WORDS_ONLY_MODEL):
            settings['model'] = model
        table[now] = dict(id=now, type='image', ref=ref)
        table[identity] = dict(card, settings=settings)
        links.append({'id': now, 'from': dict(card=now), 'to': dict(card=identity), 'use': 'refine', 'order': 1})
    return dict(document, cards=table, links={link['id']: link for link in links})


def line_said(said):
    """Whether this is a line with the length written at its end: {text, seconds}."""
    return (isinstance(said, dict) and set(said) == {'text', 'seconds'} and isinstance(said['text'], str)
            and type(said['seconds']) in (int, float) and math.isfinite(said['seconds']) and said['seconds'] > 0)


LEVELS = ('light', 'medium', 'high', 'max')
OURS = ':ours'      # after one of the five: as we made it, whatever the person changed
ONCE_LEVELS = (*LEVELS, *(level + OURS for level in (*LEVELS, 'fast')))


def at_levels(document, levels):
    """The canvas as it is compiled when the shots of `levels` ({card: one of ONCE_LEVELS}) are made with those this once, because files of
    their own are not here or cannot be used. The canvas itself is not touched."""
    if not levels:
        return document
    ways = {'level', 'level_values', 'sampling', *SAMPLING_SETTINGS}

    def at(card):
        settings = {key: value for key, value in (card.get('settings') or {}).items() if key not in ways and (key != 'pass' or value == 'preview')}
        level, ours, _ = levels[card['id']].partition(OURS)
        return dict(card, settings=dict(settings, quality=level, **({'as_made': True} if ours else {})))
    cards = document['cards']
    if isinstance(cards, dict):
        return dict(document, cards={key: at(card) if key in levels else card for key, card in cards.items()})
    return dict(document, cards=[at(card) if card.get('id') in levels else card for card in cards])


def with_seeds(document, seeds):
    """The canvas as it is compiled when the cards of `seeds` ({card: seed}) are made with those this once. The canvas itself is not touched."""
    if not seeds:
        return document

    def at(card):
        return dict(card, settings=dict(card.get('settings') or {}, seed=seeds[card['id']]))
    cards = document['cards']
    if isinstance(cards, dict):
        return dict(document, cards={key: at(card) if key in seeds else card for key, card in cards.items()})
    return dict(document, cards=[at(card) if card.get('id') in seeds else card for card in cards])


def said_instead(document, words):
    """The canvas as it is compiled when the cards of `words` ({card: text, or {text, seconds} for a line with a length of its own})
    are made with those words, one line of a prompt that is run line by line, instead of their own and of the text linked into them, a plugin's too. A line of an enhance card numbers that
    card's pictures: it stays an enhance card's, so that its numbers become the card's own. The words shared with those cards
    stay after every line. One the person wrote there is
    said as it is; one of the words that card is written from is written first, by itself (enhance_need), as they would be.
    The canvas itself is not touched."""
    if not words:
        return document
    lengths = {card: said['seconds'] for card, said in words.items() if isinstance(said, dict)}
    words = {card: said['text'] if isinstance(said, dict) else said for card, said in words.items()}
    table = card_table(document)
    gives = {card['id'] for card in table.values() if card['type'] in TEXT_CARDS or is_node(card)}
    told = [link for link in link_list(document) if link['use'] == 'prompt' and link['to']['card'] in words and link['from']['card'] in gives]
    left = {link['id'] for link in told}
    into = incoming_index(document)
    # What is shared through the text cards that give way is linked into the card itself, in the same order.
    after = {identity: shared_cards(identity, into, table) for identity in words}
    links = [link for link in link_list(document) if link['id'] not in left and not (link['use'] == 'shared' and link['to']['card'] in after)]
    links += [dict(id='~shared.%s.%s' % (identity, card['id']), **{'from': dict(card=card['id'], port='out')}, to=dict(card=identity, port='shared'),
                   use='shared', order=place) for identity, cards in after.items() for place, card in enumerate(cards)]
    for link in told:
        identity, source = link['to']['card'], table[link['from']['card']]
        now = SAID + identity
        if source['type'] != 'enhance' or link.get('enabled') is False or now in table or not words[identity].strip():
            continue
        settings = source.get('settings') or {}
        if by_hand(source) or not enhance_source(document, source, into, table)[0]:
            table[now] = dict(source, id=now, text=words[identity], settings=dict(settings, enhance=dict(edited=True)))
        else:
            line = '~line.' + identity
            table[now] = dict(source, id=now, text='', settings=dict(settings, enhance={}))
            table[line] = dict(source, id=line, type='text', text=words[identity], settings={})
            links.append(dict(link, id=line, **{'from': dict(link['from'], card=line), 'to': dict(link['to'], card=now)}))
        links += [dict(one, id='%s.%s' % (now, one['id']), to=dict(one['to'], card=now)) for one in into.get(source['id'], ()) if one['use'] in ('reference', 'skill')]
        links.append(dict(link, **{'from': dict(link['from'], card=now)}))
    for identity in words.keys() & table.keys():
        own = dict(seconds=lengths[identity]) if identity in lengths else {}
        table[identity] = dict(table[identity], settings=dict(table[identity].get('settings') or {}, prompt=words[identity], **own))
    return dict(document, cards=table, links={link['id']: link for link in links})


def with_level(settings, continued=False):
    """A card's settings as a request takes them where they name one of the person's own quality levels (`level`: its id, with
    `level_values`: what its request said when it was chosen). By the level as it is now; one this computer does not have (deleted, or
    the canvas is from another computer) by what the card keeps. A video that goes on from another keeps that one's way of
    sampling."""
    if 'level' not in settings and 'level_values' not in settings:
        return settings
    from . import comfy_bridge, levels
    identity, said = settings.get('level'), settings.get('level_values')
    rest = {key: value for key, value in settings.items() if key not in ('level', 'level_values')}
    if continued or not isinstance(identity, str) or identity in levels.BUILT_IN:
        return rest
    now, other = None, video_request.named(settings)
    try:
        now = None if identity.startswith(levels.ONCE) else levels.numbers(comfy_bridge.installation_root, identity, family=other or video_request.OWN)
        gone = now is None
    except levels.LevelError as error:
        gone = error.code == 'absent'       # any other is the service's to say when it is asked for
    except (OSError, ValueError):
        gone = isinstance(said, dict)
    steps = (*SAMPLING_SETTINGS, 'sampling')
    if other:           # a level of another video model has steps and nothing else
        rest = {key: value for key, value in rest.items() if key not in steps}
        return dict(rest, level=identity) if not gone else dict(rest, base_steps=said['base_steps']) if isinstance(said, dict) and said.get('base_steps') else rest
    if gone and isinstance(said, dict):
        from . import accel_again
        # The level is gone or never was one (a card made from a saved video): one that makes exactly this, or this for the one video.
        found = accel_again.for_card(comfy_bridge.installation_root(), said)
        if found:
            rest = {key: value for key, value in rest.items() if key not in (*steps, 'quality')}
            if not said['two_pass'] and rest.get('pass') == 'preview':
                rest['pass'] = 'off'
            return dict(rest, level=found)
    if not gone:
        rest = {key: value for key, value in rest.items() if key not in (*steps, 'quality')}
        if now and not now['request']['two_pass'] and rest.get('pass') == 'preview':
            rest['pass'] = 'off'        # changed to one pass since: it has no preview
        return dict(rest, level=identity)
    if not isinstance(said, dict):
        return rest
    rest = {key: value for key, value in rest.items() if key not in steps}
    if said.get('model'):
        return rest     # another maker's: its few steps are nothing without its files, so as a card that names no level
    if said.get('fast_mode') not in (None, 'none'):
        return dict(rest, quality=FAST, **{'pass': 'off'})
    two = bool(said.get('two_pass'))
    preview = two and rest.get('pass') == 'preview'
    kept = ('base_steps', 'step_cache', *(('refine_steps', 'upscale_factor') if two else ()))
    return dict(rest, **{'pass': 'preview' if preview else 'on' if two else 'off'}, **{key: said[key] for key in kept if said.get(key) is not None})


def as_the_level_says(request, passes):
    """Whether a card that names one of the five, with its usual passes and no steps of its own, leaves the rest to that level because
    the person changed it: nothing is said beside its name then, which would be steps of the card's own."""
    from . import comfy_bridge, levels
    from .agent import schema
    quality = request.get('quality') or schema.generate.shared()['properties']['quality']['default']
    return PASSES[passes]['two_pass'] == schema.QUALITY.get(quality, (None,))[0] and quality in levels.changed(comfy_bridge.installation_root, family=video_request.OWN)


def node_media(items, many, pictures):
    """The one file a shot or a picture card takes of what a plugin's node made: an input file for a picture or a sound, a
    saved video, or the job of this same run that will make it. ObjectError when there is nothing yet."""
    if not items:
        raise ObjectError('The plugin card has made nothing yet')
    item = canvas_nodes.one(items, many)
    if isinstance(item, dict):
        return dict(item)
    file = picture_file(item, pictures)
    return item if file is None else file


def node_words(bring, link):
    """The prompt a link from what a plugin's node made brings: its words, or the job of this same run that writes them
    ({'from_job', 'port'}); None for any other source. Words of an earlier run never stand in for those."""
    found = bring.node(link)
    if found is None or found[0] != 'text' or not found[1]:
        return None
    item = canvas_nodes.one(found[1], bring.many(link))
    return item if 'from_job' in item else item.get('text')


def card_request(document, card, links, names, *, cast_card=None, shot_prompt=None, accepts=None, unsupported=None,
                 pictures=None, left_out=None, refused=None, one_run=None, prompts=None, starts=None, shared=(), agreed=False,
                 bring=None, later=None):
    """One card's request and the cast cards' revisions it used. ObjectError when a source has nothing to give. Settings
    the engine does not take (`accepts`, from accepted_settings) are left out and named in `unsupported`. A picture card
    gives its file (`pictures` names a finished picture job's): Jobs reads a job as a video, and a picture job has none.
    `left_out` receives the cast cards whose voice does not go with their pictures, `refused` the problems only the cast
    library can tell (a card linked for a voice it does not have, more voices linked alone than the model takes).
    The card's own prompt, or its text card's, is sent as the creation panel sends one: without the placeholders of
    media that is gone, time lines of one run as the timed prompt, and "@name" of a linked character, scene or prop
    written out (mention_people). A card nobody has chosen a quality on has the settings `starts` (the launcher's set in
    use, accel_use.card_start), as its page shows it; one that has made a video, or goes on from one, does not.
    `shared` are the words put after its prompt (shared_cards): with this request's media numbers, never rewritten."""
    table = card_table(document)
    settings = dict(card.get('settings') or {})
    if starts and not video_request.named(settings) and not card.get('versions') and not any(settings.get(key) is not None for key in ('quality', 'level', 'pass', 'sampling', *SAMPLING_SETTINGS)) \
            and not any(link['use'] in ('continue', 'refine') and link.get('enabled') is not False for link in links):
        settings.update(starts)
    request = dict(kind='generate')
    media, cast_revisions, cast_views = dict(references=[]), {}, []
    worded, waits, labels = None, False, {}  # the card its words come from, whether they are written first, its labels here
    said = None  # the prompt that has them said, of a shot made to speak
    written = None  # the prompt as typed, when this card's own prompt is what is sent
    numbered = None  # the same with this request's media numbers, before its time lines and people
    shown = {}  # id() of a reference item that is a library card's: the card, as the mentions read it
    sent = {}  # link: the reference item that is the media the link brings
    then = ''  # the shared words, as they go after the prompt
    besides = None  # what the script's table has of the shot, for words that are still to be written
    after = ''  # the same as words, where that is too much to keep
    rows = None  # the reference rows of a script's shot whose people are said in front
    voiced = {}  # id of a voice that goes alone -> whose it is
    rewrites = False  # whether a script shot's own prompt enhance writes them

    def marked(item, cast):
        """The item with whose it is, as the panel's rows carry it (a part that continues keeps pictures by this)."""
        kind = cast.get('kind') if cast.get('kind') in ('setting', 'prop') else None
        item['cast'] = dict(id=cast['id'], **({kind: True} if kind else {}))
        shown[id(item)] = dict(item['cast'], name=cast.get('name') or '', description=cast.get('description') or '',
                               **({'also': cast['also']} if cast.get('also') else {}))
        return item

    def take(link, frame=None):
        source = table.get(link['from']['card'])
        if source is None:
            raise ObjectError('The link starts at a card that is gone')
        made = bring.node(link) if bring is not None else None
        if made is not None:
            item = node_media(made[1], bring.many(link), pictures or {})
            return source, item if isinstance(item, dict) or item.startswith('work:') else dict(file=item)
        if source['type'] == 'image':
            if link['from']['card'] in names:
                # Made first in this same run: the shot waits for it and takes its picture (Jobs.take_pictures).
                if link['use'] not in PICTURE_USES:
                    raise ObjectError('The source card makes its picture in this same run')
                return source, source_media(None, frame='first', batch=names[link['from']['card']])
            shown = current_ref(source) or ''
            file = picture_file(shown, pictures or {})
            if file is None and shown in (pictures or {}) and link['use'] in PICTURE_USES:
                return source, source_media(shown, frame='first')     # being made now: waited for the same way
            if file is None:
                raise ObjectError('The source card has no picture yet')
            return source, dict(file=file)
        if link['from']['card'] in names:
            return source, source_media(None, frame=frame, batch=names[link['from']['card']])
        ref = current_ref(source)
        if not ref:
            raise ObjectError('The source card has no version yet')
        return source, ref

    def kind_of(link, source):
        return bring.kind(link, source) if bring is not None else source_kind(source)

    # The cast cards linked as references and for their voice alone, read first: the voices said alone count before
    # those that come with pictures.
    used = [link for link in links if link.get('enabled') is not False]
    continued = any(link['use'] == 'continue' for link in used)
    cast_links, alone_links = {}, {}
    for link in used:
        source = table.get(link['from']['card'])
        if source is None or source['type'] != 'cast':
            continue
        if link['use'] == 'reference':
            cast_links[link['id']] = cast_lookup(cast_card, source)
        elif link['use'] == 'sound':
            alone_links[link['id']] = cast_lookup(cast_card, source)
    # A character linked for its voice alone is one of the model's reference voices before any that comes with
    # pictures, and a card linked both ways sends its voice once. Played as it is, it is the sound track instead.
    spoken = {link['from']['card'] for link in used
              if alone_links.get(link['id']) and link.get('mode') != 'original' and cast_voice(alone_links[link['id']])}
    voices = len(spoken)
    if spoken:
        from .agent import drama
        if voices > drama.MAX_VOICES and refused is not None:
            refused.append(dict(code='too_many_voices'))

    for link in links:
        use = link['use']
        if link.get('enabled') is False:
            continue
        if use == 'refine':
            source, value = take(link)
            item = value if isinstance(value, dict) else source_media(value)
            refined = dict(kind='generate', refine_from=item.get('from_job') or item.get('library') or dict(file=item.get('file')))
            taken = accepts or dict(top=set(REFINE_SETTINGS), enums={})
            for key in REFINE_SETTINGS:
                if key not in settings:
                    continue
                allowed = taken['enums'].get(key)
                if key not in taken['top'] or (allowed is not None and not enum_takes(settings[key], allowed)):
                    if unsupported is not None:
                        unsupported.append(key)
                else:
                    refined[key] = settings[key]
            return refined, cast_revisions
        if use == 'continue':
            source, value = take(link)
            item = value if isinstance(value, dict) else source_media(value)
            request['continue_from'] = {k: v for k, v in item.items() if k in ('from_job', 'library')}
        elif use in ('first', 'last', 'middle'):
            source, value = take(link)
            # A video source gives the frame that meets this shot: its last frame starts it, its first frame ends it.
            frame = ('last' if use in ('first', 'middle') else 'first') if (kind_of(link, source) == 'video' if is_node(source) else source['type'] in VIDEO_KINDS) else None
            item = dict(value, frame=frame) if isinstance(value, dict) and frame else (
                value if isinstance(value, dict) else source_media(value, frame=frame))
            if use == 'middle':
                media.setdefault('middle', []).append(dict(item, at=link.get('at', 1)))
            else:
                media[use] = item
        elif use == 'reference':
            source = table.get(link['from']['card'])
            if source is not None and source['type'] == 'cast':
                cast = cast_links.get(link['id'])
                if cast is None and cast_card is not None and current_ref(source):
                    raise ObjectError('The library card is gone')     # never a video quietly made without them
                if cast is not None:
                    cast_revisions[cast['id']] = cast.get('revision', 0)
                    view = dict(name=cast.get('name'), description=cast.get('description'), kind=cast.get('kind') or 'character',
                                **({'also': cast['also']} if cast.get('also') else {}))
                    cast_views.append(view)
                    # A shot that extends a video takes one voice at most (below); else the model's number of them, in link order.
                    from .agent import drama
                    own = source['id'] in spoken
                    heard = not own and not continued and voices < drama.MAX_VOICES
                    carried = cast_media(cast, voice=heard)
                    media['references'].extend(marked(item, cast) for item in carried)
                    view.update(heard=bool(heard and cast_voice(cast)), shown=len(carried) > bool(heard and cast_voice(cast)))
                    if cast_voice(cast) and not own:
                        if heard:
                            voices += 1
                        elif left_out is not None:
                            left_out.append(source['id'])
                continue
            source, value = take(link)
            item = value if isinstance(value, dict) else source_media(value)
            # A reference video's switches; a card whose file became a picture or a sound keeps them on its link.
            if kind_of(link, source) == 'video':
                item.update({key: True for key in ('depth', 'lines') if link.get(key)})
                # Depth only and lines only have their own number of steps.
                if link.get('early_steps') and not (link.get('depth') or link.get('lines')):
                    item['early_steps'] = link['early_steps']
                if type(link.get('sound')) is bool:
                    item['sound'] = link['sound']
            # Where the used part of a longer video or sound begins; a picture has no seconds.
            if link.get('start') and kind_of(link, source) in ('video', 'audio'):
                item['start'] = link['start']
            media['references'].append(item)
            sent[link['id']] = item
        elif use == 'sound':
            if link['id'] in alone_links:
                cast = alone_links[link['id']]
                if cast is None:
                    raise ObjectError('The library card is gone')
                clip = cast_voice(cast)
                if not clip:
                    if refused is not None:
                        refused.append(dict(code='no_voice', link=link['id'], use=use))
                    continue
                cast_revisions[cast['id']] = cast.get('revision', 0)
                item = dict(file=clip)
                voiced[id(item)] = {key: cast[key] for key in ('id', 'name', 'also') if cast.get(key)}
                # The voice of a character that is here with its pictures too is that character's.
                if link.get('mode') != 'original' and any(other and other['id'] == cast['id'] for other in cast_links.values()):
                    marked(item, cast)
            else:
                source, value = take(link)
                item = value if isinstance(value, dict) else source_media(value)
                sent[link['id']] = item
            if link.get('mode') == 'original':
                item['use'] = 'original'
                if 'range' in link:
                    item['range'] = dict(link['range'])
            elif link.get('start') and kind_of(link, source) in ('video', 'audio'):
                item['start'] = link['start']
            if link.get('voice_only'):
                item['voice_only'] = True
            media['references'].append(item)
        elif use == 'prompt':
            source = table.get(link['from']['card'])
            words = node_words(bring, link) if bring is not None else None
            if isinstance(words, dict):   # written in this same run: sent as that job, there being nothing to read yet
                worded = None
                later.append(words)
            elif words:
                worded = None
                request['prompt'] = words
            elif source is not None and source['type'] in TEXT_CARDS:
                worded = source
                if prompts and source['id'] in prompts:  # an enhance card to be written first: what it is written from is the fallback
                    request['prompt'] = prompts[source['id']]
                elif source.get('text'):
                    request['prompt'] = source['text']
    from .prompt_gaps import without_gaps

    def in_english(text):
        """The words as the video model reads them: their English where it is known, but never one that lost a person or a
        picture, which would be another one in the video."""
        from .agent import cast_mention
        from .prompt_english import sent as known
        english = known(text)
        if english == text:
            return text
        sounds = [item for item in sent.values() if cast_mention.AUDIO.search(reference_file(item))]
        sounds = [number for number, item in enumerate(sounds, 1) if item.get('use') != 'original']     # that one is heard as it is, nobody's voice
        return english if same_marks(text, english, strip_names(table, links, cast_card), sounds, strip_others(table, links, cast_card)) else text

    def wrote():
        """Who is in the words of the enhance card linked in (canvas_rewrite.read_before)."""
        return canvas_rewrite.read_before(worded, incoming_index(document), table, cast_card) if worded and worded['type'] == 'enhance' else []

    def called():
        """The names these words have people by: this card's, and those of the enhance card that wrote them."""
        return [*strip_names(table, links, cast_card).values(), *(name for read in wrote() for name in read['names'].values())]

    def others():
        """The other names of the same: {another name: the one in called}."""
        return {**{said: name for read in reversed(wrote()) for said, name in read['others'].items()}, **strip_others(table, links, cast_card)}

    def people():
        """Who the @names of the prompt are here, whichever card they were written on."""
        return canvas_rewrite.with_names(mention_people(strip_names(table, links, cast_card), linked, media['references'], shown, continued=continued), wrote())

    if (card.get('settings') or {}).get('shot') and shot_prompt is not None:
        from .prompt_english import noted
        given = without_gaps(request.pop('prompt', None) or '').strip()     # of the text or enhance card linked in: the box shows those
        if given:
            waits = worded['id'] in (prompts or {})
            read = enhance_reads(worded, incoming_index(document), table, cast_card) if worded['type'] == 'enhance' else []
            labels = enhance_labels(read, picture_places(table, links, sent, media)) if read else {}
            own = not waits or prompts[worded['id']] == (worded.get('text') or '').strip()
            given = canvas_words.placed(given, labels) if labels and own else relabelled(given, links, sent, media['references'])
            # The script names its people without "@", and so are they found below.
            from .agent.cast_mention import unmarked
            given = unmarked(given, called(), others())
        with noted() as as_written:
            # '': agreed to be made without words, with some still on the card that its box does not show.
            unsaid = not settings.get('prompt') and ((table.get(card['id']) or {}).get('settings') or {}).get('prompt')
            request['prompt'] = shot_prompt(document, card['id'], cast_views, **(dict(words=given) if given or unsaid else {}))
            if request['prompt'] == '' and (agreed or any(shared or ())):
                # Without a description, as agreed to or with words shared with it: what the table has is still sent.
                from .canvas_script import shot_undescribed
                request['prompt'] = shot_undescribed(document, card['id'], cast_views)
        if as_written:
            # Parts of the prompt went in the script's language (their English failed, came too late or was never
            # asked): kept with the request, so the diagnostic report shows it.
            request['metadata'] = dict(request.get('metadata') or {}, prompt_as_written=as_written)
        if not continued and isinstance(request['prompt'], str) and request['prompt']:
            # The script names its people and the pictures go with no word of whose they are.
            rows = [dict(file=reference_file(item), use=item.get('use'), voice_only=item.get('voice_only'),
                         cast={**item['cast'], **{key: shown[id(item)][key] for key in ('name', 'also') if key in shown[id(item)]}} if item.get('cast') else voiced.get(id(item)))
                    for item in media['references']]
        rewrites = not waits and isinstance(settings.get('freevideo_enhance'), dict) and bool(given or (settings.get('prompt') or '').strip())
        if waits or rewrites:
            # Its description only is written, by an enhance card or its own switch: the table's lines, camera and people are put to it after.
            from .canvas_script import shot_frame
            besides = shot_frame(document, card['id'], cast_views, rows, [*called(), *others()])
            if waits and not besides:       # too long a table to keep: its words go after the written ones as they are
                from .canvas_script import shot_besides
                after = shot_besides(document, card['id'], cast_views)
    else:
        if 'prompt' not in request and isinstance(settings.get('prompt'), str):
            request['prompt'] = settings['prompt'].strip()
        typed = written = without_gaps(request.get('prompt') or '').strip()
        # The line of a shot made to speak is wrapped as it was typed: nothing below this translates, numbers or rewrites it.
        # Words an enhance card is still to write take the place of these, and are a prompt already.
        if typed and speaks_line(card, links) and not (worded and worded['id'] in (prompts or {})):
            said = spoken_line(typed, media['references'])
        if said:
            request['prompt'] = said
        elif 'prompt' in request:
            written = in_english(typed)
            read = enhance_reads(worded, incoming_index(document), table, cast_card) if worded and worded['type'] == 'enhance' else []
            labels = enhance_labels(read, picture_places(table, links, sent, media)) if read else {}
            # What a card to be written first is written from numbers this shot's pictures; words of its own number its own.
            waits = bool(worded) and worded['id'] in (prompts or {})
            own = not waits or prompts[worded['id']] == (worded.get('text') or '').strip()
            request['prompt'] = (canvas_words.placed(written, labels) if labels and own else
                                 relabelled(written, links, sent, media['references']))
            numbered = request['prompt']
    shared = [text for text in map(without_gaps, shared) if text.strip()]
    if shared:
        shared = canvas_words.with_shared('', shared), canvas_words.with_shared('', [in_english(text) for text in shared])   # as written, in English
        then = relabelled(shared[1], links, sent, media['references']).rstrip()
        if (card.get('settings') or {}).get('shot') and shot_prompt is not None:
            from .agent.cast_mention import unmarked
            then = unmarked(then, strip_names(table, links, cast_card).values(), strip_others(table, links, cast_card))       # as the script names them
    accepts = accepts or dict(top=set(TOP_SETTINGS) | {'sampling'}, sampling=set(SAMPLING_SETTINGS) | {'two_pass'}, enums={})
    unsupported = unsupported if unsupported is not None else []
    settings = with_level(settings, continued)
    for key in TOP_SETTINGS:
        if settings.get(key) is None:
            continue
        allowed = accepts['enums'].get(key)
        if key not in accepts['top'] or (allowed is not None and not enum_takes(settings[key], allowed)):
            unsupported.append(key)
        else:
            request[key] = settings[key]
    # A prompt-rewrite request the page wrote is passed on unchanged (queued_rewrite.ENHANCE_KEY); only with a prompt.
    enhance = settings.get('freevideo_enhance')
    if isinstance(enhance, dict) and isinstance(enhance.get('body'), dict) and (request.get('prompt') or '').strip() and not said:
        request['freevideo_enhance'] = enhance
    if rewrites and not besides:
        request.pop('freevideo_enhance', None)      # too long a table to keep: filmed as written, with all its lines
    loras = merged_loras(request.get('loras'), linked_loras(document, links, 'video'))
    if loras:
        request['loras'] = loras
    # The request takes a size (width and height) or a shape (aspect, megapixels), never both. A card can hold both: one
    # made from a saved work or an imported workflow keeps the size it was made at beside the panel's shape. A whole
    # size is the card's own and wins; half of one gives way to the shape.
    shape = [key for key in ('aspect', 'megapixels') if key in request]
    if shape and 'width' in request and 'height' in request:
        for key in shape:
            del request[key]
    elif shape:
        request.pop('width', None)
        request.pop('height', None)
    passes = settings.get('pass')
    if passes in PASSES:
        # The fastest level is one pass and is refused with any sampling beside it, its own `off` too, which its cards carry.
        own = any(settings.get(key) is not None for key in (*SAMPLING_SETTINGS, 'sampling'))
        if request.get('quality') != FAST and 'level' not in request and (own or not as_the_level_says(request, passes)):
            request['sampling'] = dict(PASSES[passes])
        request['preview'] = passes == 'preview'
    # The card keeps the panel's flat names; the request keeps steps and their companions under sampling.
    sampling = {SAMPLING_SETTINGS[key]: settings[key] for key in SAMPLING_SETTINGS if settings.get(key) is not None}
    if isinstance(settings.get('sampling'), dict):  # an imported card's own sampling block wins
        sampling.update(settings['sampling'])
    allowed = accepts.get('sampling_enums') or {}
    if isinstance(sampling.get('upscale_factor'), str):     # the page and the launcher's set keep it as the node's widget shows it
        sampling['upscale_factor'] = UPSCALES.get(sampling['upscale_factor'], sampling['upscale_factor'])
    for key in [key for key in sampling
                if key not in accepts['sampling'] or (key in allowed and not enum_takes(sampling[key], allowed[key]))]:
        unsupported.append(key)  # a field the request does not take, or a value it does not take
        sampling.pop(key)
    if sampling:
        request['sampling'] = dict(request.get('sampling') or {}, **sampling)
    elif settings.get('as_made'):   # at_levels: an empty one asks for the level without what the person changed (agent/spec.own_level)
        request.setdefault('sampling', {})
    # In the panel's order, after the settings that say how long the video is: the time lines, then the names (a time
    # line takes a speaker's name without its "@").
    linked = {link['from']['card']: cast_links.get(link['id']) or alone_links.get(link['id']) for link in used}
    if besides and (waits or 'freevideo_enhance' in request):
        request['words'] = canvas_words.frame(labels if waits else {}, table=besides)
        if rewrites and given:
            request['freevideo_enhance'] = dict(enhance, body=dict(enhance['body'], text=given))
    elif waits:
        request['words'] = canvas_words.frame(labels, people())
    elif 'freevideo_enhance' in request and numbered:
        # The card's own prompt enhance writes from these words, which number this request's media already; the people in what
        # it writes are put in as it arrives (with_rewrites). Who they are and the pictures go along, as from the creation page.
        who = people()
        brief = canvas_rewrite.shot_brief(numbered, who, media)
        request['freevideo_enhance'] = dict(enhance, body=dict(enhance['body'], text=brief.pop('text')), **(dict(read=brief) if any(brief.values()) else {}))
        request['words'] = canvas_words.frame({}, who)
    if then and later:      # a plugin's node writes the prompt in this same run: they go after that (plugin_jobs.fill)
        later[-1] = dict(later[-1], then=then)
    elif then:
        if worded and worded['id'] in (prompts or {}):
            request['then'] = then
        if 'freevideo_enhance' in request:
            request['freevideo_enhance'] = dict(request['freevideo_enhance'], then=then)
        request['prompt'] = canvas_words.with_shared(request.get('prompt') or '', [then])
        # From here on they are one prompt with the card's own words: the same as typed at their end. A line to be said stays the
        # only one spoken.
        if written is not None and not said:
            typed, written = (canvas_words.with_shared(own, [more]) for own, more in zip((typed, written), shared))
    if after:
        request['then'] = canvas_words.with_shared('', [after, then])
    if rows and request.get('prompt'):      # with the shared words in it, which name the same people
        from .agent.cast_mention import script_cast
        request['prompt'] = script_cast(request['prompt'], rows)
    if written and not said:
        if not continued:
            request['prompt'] = timed_prompt_of(dict(request, media=media), one_run or one_generation)
        if '@' in written:
            request['prompt'] = canvas_words.said(request['prompt'], **people())
    if continued and not any(item.get('use') == 'original' for item in media['references']):
        # The recording of the one character who speaks in it; each run judges its final words again (ComfyHost.continued).
        from .agent import drama
        from .continuation import references_supported
        from .continued_voice import all_sounds, one_voice
        clips = {cast['id']: marked(dict(file=cast_voice(cast)), cast) for cast in cast_links.values() if cast and cast_voice(cast)}
        rows = [dict(item, file=reference_file(item)) for item in media['references']]
        given = one_voice(request.get('prompt') or '', rows + list(clips.values()))[1]
        if waits and len(clips) == 1:
            given = next(iter(clips.values()))  # its words are written first: who speaks is not known yet
        sent = [given]
        if given is None and references_supported():
            # Several of them speak: all their recordings, as in a new shot.
            sent = all_sounds(request.get('prompt') or '', rows + list(clips.values())[:max(0, drama.MAX_VOICES - voices)], foreign=True)[1]
        sent = [row for row in sent if any(row is clip for clip in clips.values())]
        if sent and len(rows) + len(sent) <= reference_limit():
            media['references'].extend(sent)
            if left_out is not None:
                heard = {row['cast']['id'] for row in sent}
                left_out[:] = [name for name in left_out if (cast_lookup(cast_card, table[name]) or {}).get('id') not in heard]
    if card.get('title'):
        request['label'] = card['title'][:120]
    elif written is not None and request.get('prompt', '') != typed:
        # Listed by what was typed, not by the definitions put in front of it.
        request['label'] = title_of(typed, 'Video')
    if written and ('@' in written or said) and request.get('prompt', '') != written and len(written) <= TYPED_KEPT:
        # Kept with the video, which is named by these words and not by the text sent (comfy_library.typed_prompt).
        # Longer words are not kept in part: the names are put back into the whole prompt instead.
        request['metadata'] = dict(prompt_text=written)
    if written is not None and typed != written and len(typed) <= TYPED_KEPT:
        request['metadata'] = dict(request.get('metadata') or {}, prompt_text=typed)     # named by the person's words
    if any(media.get(key) for key in ('first', 'last', 'middle', 'references')):
        request['media'] = {key: value for key, value in media.items() if value}
    if video_request.named(request):
        request = video_request.only_its_own(request)
    else:
        request.pop('fps', None)        # a card that went back to H3 asks as it always did
    return request, cast_revisions


def timed_prompt_of(request, one_run):
    """The request's prompt with its time lines as the model's timed prompt, when it has any and is one run."""
    from . import timed_prompt
    prompt = request['prompt']
    try:
        seconds = float(request.get('seconds', DEFAULT_SECONDS))
    except (TypeError, ValueError):  # not a length: the request is refused for it when it is submitted
        return prompt
    if not timed_prompt.convert(prompt, seconds)['timed']:  # no time lines, whatever the words for a new shot
        return prompt
    converted = timed_prompt.timed_text(prompt, seconds, cut_words())
    return converted if one_run(request) else prompt


@lru_cache(maxsize=1)
def cut_words():
    """Every language's words for a new shot (the server does not know the page's language); read once."""
    from . import i18n
    return tuple(i18n.all_keywords('cut'))


def one_generation(request, port=None):
    """Whether the job store makes the request in one generation (agent/spec.py saved_length): the creation panel turns
    time lines into the timed prompt only then."""
    found = parts_plan(request, port)
    return found is not None and found['single']


def part_frames(request, port=None):
    """The length of each part the job store makes the request in; None when it cannot be told."""
    if video_request.named(request):       # one run, its frames counted that model's way (video_request.numbers)
        return None
    found = parts_plan(request, port, **(dict(continued=True) if request.get('continue_from') else {}))
    return None if found is None else [block['frames'] for block in found['blocks']]


def parts_plan(request, port=None, **how):
    """How the job store divides the request (chain_plan.plan), or None. `port` tells how long this machine generates at once
    at the request's size, level and kind of media; unknown keeps the planner's own limit."""
    from . import chain_plan
    from .agent import spec as specs
    from .agent.length import single_frame_limit
    if video_request.named(request):
        return dict(single=True, blocks=[{}])
    limit = None
    if port is not None:
        try:
            probe = specs.normalize(dict({key: request[key] for key in LENGTH_SETTINGS if key in request}, prompt='x'))
            media, continued = request.get('media') or {}, bool(request.get('continue_from'))
            # What the submit counts too.
            probe.update({key: request[key] for key in ('continue_from', 'single', 'block_seconds') if request.get(key)},
                         media=media, task=specs.task(media, continued))
            limit = single_frame_limit(probe, port=port)
        except Exception:  # settings that do not normalize are refused when the request is submitted
            limit = None
    try:
        return chain_plan.plan(request.get('seconds', DEFAULT_SECONDS), max_frames=limit, **how, **specs.plan_options(request))
    except (chain_plan.PlanError, TypeError):
        return None


def reference_file(item):
    """A reference item's file name, for its kind: a source without one is a saved or a just made video; with a frame,
    that picture of it."""
    return item.get('file') or ('saved.png' if 'frame' in item else 'saved.mp4')


def relabelled(prompt, links, sent, references):
    """The prompt's <Picture N>, <Video N> and <Audio N> as the model numbers them. The page counts the media linked as
    reference or sound in strip order, by what each source is, without the characters, scenes and props
    (app/src/links/refs.ts refItems). The model counts everything sent: a video taken for its voice only is a sound.
    Each label is moved to the number its own media has there."""
    from .agent import cast_mention

    def source(item):
        name = reference_file(item)
        return 'Picture' if cast_mention.IMAGE.search(name) else 'Audio' if cast_mention.AUDIO.search(name) else 'Video'

    heard, counted = {}, collections.Counter()  # id(item): its label as the model reads it
    for item in references:
        label = 'Audio' if source(item) == 'Video' and item.get('voice_only') else source(item)
        if label != 'Picture':
            counted[label] += 1
            heard[id(item)] = '<%s %d>' % (label, counted[label])
    rows = [dict(file=reference_file(item), cast=item.get('cast')) for item in references]
    for index, number in cast_mention.picture_numbers(rows).items():
        heard[id(references[index])] = '<Picture %d>' % number

    moved, shown = {}, collections.Counter()
    for link in sorted(links, key=lambda link: (link.get('order', 0), link['id'])):
        item = sent.get(link['id'])
        if item is None:
            continue
        label = source(item)
        shown[label] += 1
        if id(item) in heard:
            moved['<%s %d>' % (label, shown[label])] = heard[id(item)]
    return re.sub(r'<(?:Picture|Video|Audio) \d+>', lambda found: moved.get(found[0], found[0]), prompt)


def mark_without_media(request):
    """The first <Picture N>, <Video N> or <Audio N> of a finished request's prompt that nothing it sends can answer to, or
    None. Everything sent is counted (a character's pictures, the frames, a video's sound too): a mark is only refused when
    no way of counting gives it a file."""
    from .agent import cast_mention
    sent = collections.Counter(Picture=len(request.get('images') or ()), Video=int(bool(request.get('continue_from'))))
    for value in (request.get('media') or {}).values():
        for item in value if isinstance(value, list) else [value]:
            name = item if isinstance(item, str) else item.get('file') if isinstance(item, dict) else ''
            picture, sound = (bool(name and kind.search(name)) for kind in (cast_mention.IMAGE, cast_mention.AUDIO))
            # What another card or a saved work gives has no file name yet: it may be either.
            sent['Picture'] += picture or not name
            sent['Audio'] += not picture
            sent['Video'] += not picture and not sound
    return next((found[0] for found in re.finditer(r'<(Picture|Video|Audio) (\d+)>', request.get('prompt') or '')
                 if not 0 < int(found[2]) <= sent[found[1]]), None)


def picture_places(table, links, sent, media):
    """[(picture card, its picture, its <Picture N>)] of what a shot sends: its references as the model numbers them,
    or without any its frames in order."""
    from .agent import cast_mention
    numbers = cast_mention.picture_numbers([dict(file=reference_file(item)) for item in media['references']])
    by_item = {id(media['references'][index]): number for index, number in numbers.items()}
    frames = [use for use in ('first', 'last') if use in media] if not media['references'] and not media.get('middle') else []
    places = [(key, key, '<Picture %d>' % number) for index, number in numbers.items() if media['references'][index].get('cast')
              for key in [canvas_rewrite.picture_key(media['references'][index])]]
    for link in links:
        source = table.get(link['from']['card'])
        if source is None or link.get('enabled') is False:
            continue
        number = by_item.get(id(sent.get(link['id']))) if link['id'] in sent else \
            frames.index(link['use']) + 1 if link['use'] in frames and source_kind(source) == 'image' else None
        if number:
            places.append((source['id'], current_ref(source), '<Picture %d>' % number))
    return places


def strip_names(table, links, cast_card):
    """{card: the name its strip and its prompt use} of the characters, scenes and props linked into a card, as the page
    names them (app/src/links/refs.ts refItems): the card's title, else the library name; "#N" in strip order when two
    read the same."""
    names = {}
    for link in sorted(links, key=lambda link: (link.get('order', 0), link['id'])):
        source = table.get(link['from']['card'])
        if link['use'] in ('prompt', 'clip') or source is None or source['type'] != 'cast' or source['id'] in names:
            continue
        cast = cast_lookup(cast_card, source) or {}
        name = source.get('title') or title_of(cast.get('name'), 'Character')
        names[source['id']] = re.sub(r'[\[\]\r\n]', '', name).strip()
    counts, seen = collections.Counter(names.values()), collections.Counter()
    for card, name in names.items():
        if name and counts[name] > 1:
            seen[name] += 1
            names[card] = '%s #%d' % (name, seen[name])
    return names


def strip_others(table, links, cast_card):
    """{another name: the name in strip_names} of the same, by which a prompt may call them too (cast_mention.other_handles)."""
    from .agent.cast_mention import other_handles
    people = {}
    for card, name in strip_names(table, links, cast_card).items():
        cast = cast_lookup(cast_card, table[card]) or {}
        if name:        # one library card on two cards of the canvas is one
            people.setdefault(cast.get('id') or card, dict(handle=name, also=cast.get('also')))
    return other_handles(list(people.values()))


def same_marks(one, other, names, sounds=(), also=None):
    """Whether `other`, the English of a prompt, names the same people ("@name") and media (<Picture 1>) as `one`. It may
    name one of the `sounds` linked besides, by its number: whose voice it is ("<Audio 1> is her voice") is said to the video model
    alone, the user's own words carry no mark for it."""
    from .agent import cast_mention
    names = [name for name in (names.values() if isinstance(names, dict) else names) if name]
    marks = [{name for _, _, name in cast_mention.mention_ranges(text, names, also)} | set(re.findall(r'<(?:Picture|Video|Audio) \d+>', text))
             for text in (one, other)]
    return marks[0] <= marks[1] and marks[1] - marks[0] <= {'<Audio %d>' % number for number in sounds}


def mention_people(names, linked, references, shown, *, continued):
    """Who the @names of a card's prompt are, as canvas_words.said takes it. `names` is strip_names, `linked` {card:
    library card} of the links in use, `references` the items in the order sent, `shown` the library card behind
    id(item)."""
    from .agent import cast_mention
    handles = {card: names[card] for card, cast in linked.items() if cast and names.get(card)}
    rows = [dict(file=reference_file(item), voice_only=item.get('voice_only'), cast=shown.get(id(item)))
            for item in references]
    first = {}
    for card, handle in handles.items():
        identity = linked[card]['id']
        for row in rows:
            if row['cast'] and row['cast']['id'] == identity and cast_mention.IMAGE.search(row['file']):
                first.setdefault(identity, handle)
                row['cast'].setdefault('handle', first[identity])
    # One library card on two cards of the canvas is one subject; a card with no picture here is called by its name.
    instead = {}
    for card, handle in handles.items():
        cast = linked[card]
        if cast['id'] not in first:
            instead[handle] = cast.get('name') or handle
        elif first[cast['id']] != handle:
            instead[handle] = '@' + first[cast['id']]
    others = cast_mention.other_handles(list({linked[card]['id']: dict(handle=handle, also=linked[card].get('also'))
                                              for card, handle in reversed(handles.items())}.values()))
    return dict(names=list(handles.values()), instead=instead, rows=rows, continued=continued, **({'also': others} if others else {}))


def cast_lookup(cast_card, source):
    if cast_card is None or not isinstance(source.get('ref'), str):
        return None
    try:
        kind, identity = parse(source['ref'])
    except ObjectError:
        return None
    if kind != 'cast':
        return None
    from .agent.jobs import JobError
    try:
        return cast_card(identity)
    except (KeyError, LookupError, ValueError, JobError):  # JobError: deleted from the library
        return None


def cast_voice(cast):
    """The voice clip a character's card gives (the kept stretch of its recording), or None. A scene or an object has
    no voice."""
    if cast.get('kind') in ('setting', 'prop'):
        return None
    voice = cast.get('voice') or {}
    return (voice.get('clip') or voice.get('media') or {}).get('file')


def cast_media(cast, *, voice=True):
    """A cast card as references, as the studio and the Agent carry it (drama.person_pictures: the sheet of its views,
    then the face; one picture for a scene or an object; a shot that extends a video takes the same ones), then its
    voice clip when `voice` says there is room for it."""
    from .agent import drama
    images = [dict(row, label=row.get('label', '')) for row in cast.get('images') or [] if row.get('media')]
    pictures = drama.person_pictures(dict(cast, images=images, _sheet=cast.get('sheet')))
    if cast.get('kind') in ('setting', 'prop'):
        pictures = pictures[:1]
    items = []
    for media in pictures:
        if 'library' in media:
            items.append(dict(library=media['library'], frame=media.get('frame', 'first')))
        elif 'file' in media:
            items.append(dict(file=media['file']))
    clip = cast_voice(cast) if voice else None
    if clip:
        items.append(dict(file=clip))
    return items


# Plan, run and progress -----------------------------------------------------------------------------------------
WARNING_CODES = {'Longer than 15 s is experimental': 'long_experimental',
                 'Reference generation is experimental': 'reference_experimental',
                 'Above 2 MP takes much longer and needs more memory': 'large_size',
                 'Only the first part follows the reference video': 'reference_first_part'}
WATCH_DAYS = 1
ANSWERS_KEPT = 2000
SWAP_TRIES = 10


# What a refused request is told apart by (agent/jobs.py, agent/spec.py): the page has words of its own for each (app/src/generate/words.ts reasonWords).
# A level of one pass and a preview never get this far: in_two_passes.
REFUSED = {'parts_most', 'parts_frames', 'continued_first', 'continued_frames', 'continued_references', 'middle_outside', 'middle_same', 'cut_late', 'part_short', 'block_too_long', 'block_too_short', 'audio_use_invalid',
    *('audio_original_' + why for why in ('format', 'range', 'short', 'long', 'limit', 'lead'))}


def request_problem(problem):
    """A refusal from the request checks as the page reads it (settings the engine does not take never get this far:
    the compile names them as unsupported_setting)."""
    found = dict(code='invalid_request', path=problem.get('path'), message=problem.get('message'))
    found.update((key, problem[key]) for key in ('most', 'no_length', 'one_run', 'least', 'most_parts') if key in problem)  # lengths that are made
    if problem.get('reason') in REFUSED:
        found['reason'] = problem['reason']
    if problem.get('reason') in ('fast_parts', 'fast_continue'):  # the fastest level makes no video in parts, and extends none
        found[problem['reason']] = True
    if 'reason' not in problem and re.fullmatch(r'(/jobs/\d+)?/media/middle/\d+/at', str(problem.get('path'))):
        found['reason'] = 'middle_outside'      # 0 s, or past any length: refused before the video's own is known
    return found


PLANNED_JOB = 'j' + '0' * 12    # a job's id in the right form, for one that has none yet


def plannable(request):
    """The request without the names of other cards in the same batch, which plan cannot resolve yet. A refined video keeps
    an id in the place of the name: refine_from is what makes it one, and plan reads nothing of the video itself."""
    def named(item):
        return isinstance(item, dict) and str(item.get('from_job', '')).startswith('@')
    value = {k: v for k, v in request.items() if k not in ('ref', 'metadata')}
    if named(value.get('continue_from')):
        value.pop('continue_from')
    if str(value.get('refine_from') or '').startswith('@'):
        value['refine_from'] = PLANNED_JOB
    if isinstance(value.get('prompt'), dict):
        value['prompt'] = '...'   # words still to be written
    if isinstance(value.get('images'), list):
        value['images'] = [item for item in value['images'] if not named(item)] or None
    media = value.get('media')
    if isinstance(media, dict):
        media = {key: ([item for item in items if not named(item)] if isinstance(items, list) else (None if named(items) else items))
                 for key, items in media.items()}
        media = {key: items for key, items in media.items() if items}
        from .continuation import references_supported
        from .media_request import lone_middle
        # Without the end another card makes, the middle frames would be planned as ones that have none.
        if lone_middle(media) and not request.get('continue_from') and not (references_supported() and lone_middle(value['media'])):
            media.pop('middle')
        value['media'] = media or None
    return value


def once_made(request, spec, input_root):
    """What Jobs will refuse of a planned request for what plannable left out of it: a video it goes on from, or takes as a
    reference or for its first or last frame, that another card of the same run makes first."""
    from .agent.jobs import continuation_problems, middle_problems, original_audio_problems
    if not named_jobs(request) or spec.get('kind') != 'generate' or 'two_pass' not in spec:     # a second pass has no steps to choose
        return []
    whole = dict(spec, media=request.get('media') or {}, **({'continue_from': request['continue_from']} if request.get('continue_from') else {}))
    return [request_problem(problem) for problem in continuation_problems(whole) + middle_problems(whole) + original_audio_problems(whole, input_root)]


def set_aside(document, levels):
    """{card: the level that `levels` (at_levels) leaves out for it this once}: one of the five as we made it ('light:ours'), or a level of
    the person's own that another one stands in for."""
    from .levels import ONCE
    table, found = card_table(document), {}
    for card, level in (levels or {}).items():
        own = ((table.get(card) or {}).get('settings') or {}).get('level')
        if level.endswith(':ours'):
            found[card] = level[:-len(':ours')]
        elif isinstance(own, str) and own and not own.startswith(ONCE):
            found[card] = own
    return found


def chosen_here(request, aside, must):
    """What a person at the canvas said of a video's level: `aside` is the one not used for it this once (at_levels), and with `must` a changed or saved one is refused where it cannot be used now (agent/spec.without_level)."""
    if request.get('kind') != 'generate' or request.get('refine_from') or video_request.named(request):
        return
    if aside:
        request['level_set_aside'] = dict(level=aside)
    elif must:
        request['level_must'] = True


def in_two_passes(request, port=None, input_root=''):
    """Makes a video request what the engine makes of it where it extends a video or is made in parts: two passes of a level
    that has them, without a preview first (comfy_continuation.part_steps; the creation panel does the same). The job store
    refuses it otherwise, so its own checks say when. What changed: `level`, `preview` and `extends`, or None."""
    from .agent import spec as specs
    from .agent.jobs import continuation_problems, original_audio_problems, single_block
    if request.get('kind') != 'generate' or request.get('refine_from') or video_request.named(request):
        return None
    from . import comfy_bridge, levels
    plain = request.get('quality') in (None, 'light', 'medium') and not request.get('sampling') and not request.get('preview')
    if plain and not request.get('level') and (request.get('quality') or 'light') not in levels.changed(comfy_bridge.installation_root, family=video_request.OWN):
        return None
    probe = plannable(request)
    if request.get('continue_from') and 'continue_from' not in probe:
        probe['continue_from'] = dict(from_job='j' + '0' * 12)    # a video of the same batch: which one does not matter here
    try:
        spec = specs.normalize(probe, port=port)
        original_audio_problems(spec, input_root)     # a sound used as it is says how long the video is
        if spec.get('any_first') and not spec['preview'] and (spec.get('continue_from') or not single_block(spec)):
            # A level's own two passes: only the steps of the parts are others.
            return dict(extends=bool(request.get('continue_from')), level='medium' if spec.get('upscale_factor') == 1.5 else 'light')
        if plain:
            return None
        found = {problem.get('path') for problem in continuation_problems(spec)} & {'/quality', '/preview'}
    except specs.SpecError as error:
        if plain:
            return None
        found = {'/quality'} if any(problem.get('reason') in ('fast_parts', 'fast_continue') for problem in error.errors) else set()
    if not found:
        return None
    changed = dict(extends=bool(request.get('continue_from')))
    if '/quality' in found:
        own = request.get('sampling') or {}
        changed['level'] = request['quality'] = 'medium' if str(own.get('upscale_factor')) == '1.5' else 'light'
        request['sampling'] = dict(two_pass=True)
    if request.get('preview'):
        changed['preview'] = True
        request['preview'] = False
    return changed


def warning_codes(warnings, chain):
    codes = [dict(code=WARNING_CODES.get(text, 'note'), message=text) for text in warnings if isinstance(text, str)]
    blocks = (chain or {}).get('blocks') or []
    if len(blocks) > 1:
        codes.append(dict(code='chain_split', parts=len(blocks)))
    return codes


class Runner:
    """Plan and run cards of a canvas, and keep their versions' views current. One per server, at
    server._freevideo_canvas.runner, for the page's routes and the Agent's canvas tools alike.

    `store` is the canvas store (get, apply); `objects` gives views and reaches Jobs; `publish(canvas, message)` sends a
    WebSocket message to the canvas's pages; `stale(revision)` builds the store's stale_revision error."""

    def __init__(self, store, objects, *, publish=None, committed=None, stale=None, shot_prompt=None, clock=None):
        import threading
        import time
        # committed(canvas, result, kind, operations) tells the open pages and waiting Agents about a change the server
        # made (wp2's Canvases.committed); without it they would see a run's new versions only on the next reload.
        self.store, self.objects, self.publish, self.committed = store, objects, publish, committed
        self.stale = stale or (lambda revision: RunError('stale_revision', 'The canvas changed since it was planned.',
                                                         revision=revision))
        self.shot_prompt = shot_prompt
        self.skills = None      # what lists the user's writing styles; None for the list itself (with_skills)
        self.clock = clock or time.time
        self.lock = threading.Lock()
        self.watched, self.shown = {}, {}
        self.failing = {}    # what a look could not read or send, and for how many looks (tick)
        self.enhancing = {}  # {enhance job: {canvas, card, sig, force}}: rewrites whose words go to their enhance card
        # One run at a time per canvas, so two runs never take the same version id; answers by key, so a retry of a
        # run that went through gets that run back instead of a stale_revision.
        self.canvas_locks, self.answers = {}, {}
        # One assistant's run with plugin cards at a time, on whichever canvas: each counts what the others ran (canvas_nodes.Asked).
        self.asked_lock = threading.Lock()
        # record_cast(canvas, card, version, {cast_id: revision}) keeps which cast cards each new version used, beyond
        # the job (canvas-agent's table sets it), so "the character changed" still shows once the version is a work.
        self.record_cast = None
        # record_inputs(canvas, card, version, {source card: mark}, (settings, names)) keeps what each new version is made from
        # (canvas_inputs), for the page's "Upstream changed".
        self.record_inputs = None
        self.carry_inputs = None
        # part_words(canvas): the parts' words changed by hand, by card (canvas_sent).
        self.part_words = getattr(store, 'part_words', lambda canvas: {})
        self.settle_inputs = None    # settle_inputs(canvas, mark of a rewrite to come, the mark of what it gave)
        # nodes() gives the plugin nodes there are now, {card type: node} (canvas_nodes); None where plugins cannot run.
        self.nodes = None

    @property
    def jobs(self):
        return self.objects.jobs

    def cast_card(self, identity):
        return self.jobs.cast.get(identity) if self.jobs is not None else None

    def on_mac(self):
        try:
            from .tiers import on_mac
            return bool(on_mac())
        except Exception:
            return False

    def node_table(self):
        """The plugin nodes there are now, or None where plugins cannot run."""
        try:
            return self.nodes() if self.nodes is not None else None
        except Exception as error:   # read while they are being loaded
            raise RunError('not_ready', 'The plugins are still loading. Try again in a moment.') from error

    def person_ran(self, canvas, runs):
        """The person ran these cards on the page: their plugins count as used (plugin_host.person_used)."""
        from . import plugin_host
        try:
            nodes = self.node_table()
            cards = card_table(self.store.get(canvas)['document']) if runs and nodes else {}
        except (CanvasError, RunError):
            return
        found = [canvas_nodes.declared(cards[run['card']], nodes) for run in runs if run.get('card') in cards]
        for plugin in {node['plugin'] for node in found if node is not None}:
            plugin_host.person_used(plugin)

    def compiled(self, canvas, cards, scope, document, *, keep_problems=False, here=False, sentence=None, away=False, without_words=None, words=None, arriving=None, levels=None, seeds=None, must=False):
        from .agent.spec import MAX_SEED
        if not isinstance(cards, list) or not cards or not all(isinstance(card, str) for card in cards):
            raise RunError('invalid_cards', 'cards is a list of card or segment ids')
        if without_words is not None and not (isinstance(without_words, list) and all(isinstance(card, str) for card in without_words)):
            raise RunError('invalid_cards', 'without_words is a list of card ids', path='/without_words')
        if words is not None and not (isinstance(words, dict) and all(isinstance(said, str) or line_said(said) for said in words.values())):
            raise RunError('invalid_cards', 'words is {card id: text, or {text, seconds}}', path='/words')
        if levels is not None and not (isinstance(levels, dict) and all(level in ONCE_LEVELS for level in levels.values())):
            raise RunError('invalid_cards', 'levels is {card id: %s}' % ' | '.join(ONCE_LEVELS), path='/levels')
        if seeds is not None and not (isinstance(seeds, dict) and all(type(seed) is int and 0 <= seed <= MAX_SEED for seed in seeds.values())):
            raise RunError('invalid_cards', 'seeds is {card id: 0 to %d}' % MAX_SEED, path='/seeds')
        if arriving is not None and not (isinstance(arriving, list) and all(isinstance(card, str) for card in arriving)):
            raise RunError('invalid_cards', 'arriving is a list of card ids', path='/arriving')
        aside = set_aside(document, levels)
        document = said_instead(with_seeds(at_levels(document, levels), seeds), words)
        from . import accel_use, video_models
        from .audio_use_request import inside
        from .comfy_bridge import installation_root
        document = video_request.cards_for(document, video_models.chosen(installation_root()))
        order = expand(document, cards, scope)
        asked = canvas_nodes.Asked(sentence, canvas, self.jobs) if sentence is not None and canvas_nodes.ASSISTANT_RUNS_PLUGINS \
            else canvas_nodes.Here() if here else canvas_nodes.Away(self.jobs) if away else None
        compiled = compile_cards(document, order, canvas=canvas, explicit=cards if scope == 'card' else (),
                             cast_card=self.cast_card, shot_prompt=self.shot_prompt, mac=self.on_mac(),
                             keep_problems=keep_problems, accepts=accepted_settings(), pictures=self.pictures(document), starts=accel_use.card_start(installation_root),
                             one_run=lambda request: one_generation(request, getattr(self.jobs, 'port', None)),
                             nodes=self.node_table(), here=here or asked is not None, asked=asked,
                             without_words=frozenset(without_words or ()), many_to_h3=self.many_to_h3(),
                             picture_room=self.picture_room, size_of=self.file_size,
                             lost=self.lost_files(document, order, arriving), unmade=self.unmade(document, order), made_for=self.made_for())
        for request, row in zip(*compiled[:2]):
            inside(request.get('media'), self.objects.input_root)
            chosen_here(request, aside.get(row.get('card')), must is True)
            eased = in_two_passes(request, getattr(self.jobs, 'port', None), self.objects.input_root)
            if eased:
                row['eased'] = eased
        return compiled

    def made_for(self):
        """For one reading of the cards: the picture model a LoRA file was made for, by its name; None when it cannot be told."""
        ask = getattr(getattr(self.jobs, 'port', None), 'image_lora_model', None)
        return functools.cache(ask) if ask is not None else None

    def many_to_h3(self):
        """For one reading of the cards: whether many pictures go to H3 Image here, asked once and only when a card has them."""
        ask = getattr(getattr(self.jobs, 'port', None), 'image_many_to_h3', None)
        return functools.cache(ask) if ask is not None else None

    def picture_room(self, request):
        """How many of the request's pictures this computer can use, when that is fewer than it has; else None, also when
        it cannot be read (the run then finds out) or not even one fits (the run's own words say what is missing)."""
        from .image_gen.image_model import H3
        ask, names = getattr(getattr(self.jobs, 'port', None), 'image_reference_room', None), request['images']
        if ask is None:
            return None
        try:
            if self.jobs.made_with(request, len(names)) != H3:
                return None
        except Exception:  # noqa: BLE001 - a model to install is said by the run
            return None
        sizes = [self.file_size(name) for name in names]
        if None in sizes:
            return None
        # A picture without a size of its own is made at 2048 x 2048 or in another shape of that area.
        most = ask(sizes, request.get('width') or 2048, request.get('height') or 2048)
        return most if most and most < len(names) else None

    def unmade(self, document, order):
        """The versions of the shots in `order` that still wait for something (settings.wants) and are known to have no result:
        not made yet, failed or stopped."""
        table = card_table(document)
        refs = sorted({version['ref'] for card in map(table.get, order) if (card.get('settings') or {}).get('wants')
                       for version in card.get('versions') or [] if isinstance(version.get('ref'), str)})
        views = self.objects.views(refs) if refs else {}
        return {ref for ref, view in views.items() if view.get('state') in ('waiting', 'queued', 'running', 'failed', 'cancelled')}

    def lost_files(self, document, order, arriving=None):
        """The cards these take something from whose file, brought in by the person, is not there any more (deleted, or on a
        disk that is not connected). `arriving`: the cards whose file the page is still sending, which are not among them."""
        table, wanted, coming = card_table(document), set(order), set(arriving or ())
        refs = {source: current_ref(table[source]) for source in {link['from']['card'] for link in link_list(document)
                if link['to']['card'] in wanted and link['from']['card'] in table and link['from']['card'] not in coming}}
        refs = {source: ref for source, ref in refs.items() if (ref or '').startswith(('input:', 'import:'))}
        views = self.objects.views(sorted(set(refs.values()))) if refs else {}
        return frozenset(source for source, ref in refs.items() if views[ref].get('state') == 'missing' or views[ref].get('arriving'))

    def pictures(self, document):
        """{job ref: input file} of the finished picture jobs the picture cards' sources show (their files are what
        a picture card after them sends); None as the file of one that is being made."""
        refs = sorted({current_ref(card) for card in card_table(document).values() if card.get('type') == 'image'
                       and (current_ref(card) or '').startswith('job:')})  # for picture cards and shot cards alike
        if not refs:
            return {}
        views = self.objects.views(refs)
        return {ref: view['file'] if view['state'] == 'done' else None for ref, view in views.items()
                if view.get('state') in ACTIVE or view.get('state') == 'done' and isinstance(view.get('file'), str)}

    def shown_pictures(self, document, cards):
        """{card: (version, ref)} of the finished picture each of `cards` shows: its current version or, when that one
        failed or was stopped, the newest before it that was made. ref None: the current one is still being made."""
        table, found = card_table(document), {}
        for identity in cards:
            card = table.get(identity)
            if card is None or card['type'] != 'image':
                raise RunError('not_a_picture', 'Only picture cards can be changed as told.')
            versions = [version for version in card.get('versions') or [] if version.get('ref')]
            at = next((index for index, version in enumerate(versions) if version['id'] == card.get('current')), None)
            rows = [(None, card['ref'])] if at is None and card.get('ref') else [(v['id'], v['ref']) for v in reversed(versions[:at + 1])] if at is not None else []
            views = self.objects.views([ref for _, ref in rows]) if rows else {}
            for version, ref in rows:
                state = views[ref].get('state')
                if state not in ('failed', 'cancelled', 'missing'):
                    found[identity] = (version, ref if state == 'done' else None)
                    break
            else:
                raise RunError('not_a_picture', 'This card shows no finished picture.')
        return found

    def photo_size(self, card):
        """{width, height} of the new picture made from a photo the user brought, in its shape."""
        return edited_size(self.picture_size({}, current_ref(card)), EDIT_MOST)

    def picture_size(self, pictures, ref):
        """The width and height of a picture as it is shown, or None when it cannot be read."""
        return self.file_size(picture_file(ref, pictures))

    def file_size(self, file):
        """The same of an input file by its name."""
        from PIL import Image
        root = self.objects.input_root.resolve()
        try:
            path = (root / file).resolve()
            path.relative_to(root)
            return shown_size(path)
        except (OSError, ValueError, TypeError, Image.DecompressionBombError):
            return None

    def untimed(self):
        """Whether the chosen acceleration has a piece nobody measured: the expected times say nothing about its videos."""
        from . import accel_use
        from .comfy_bridge import installation_root
        return (accel_use.told(installation_root)['chosen'] or {}).get('timed') is False

    def plan(self, canvas, cards, scope, *, repeat=None, here=False, sentence=None, away=False, without_words=None, words=None, arriving=None, shown=False, levels=None, seeds=None, must=False):
        """`shown`: the times are for a person to read, so a video whose time nobody measured (untimed) has none, and nor has
        the total. Else, as for the assistant's budget, the planner's are given and the answer says `untimed`."""
        from .agent import spec as specs
        from .agent.routes import plan as plan_request
        from .agent.schema import MAX_BATCH
        count = repeat_count(repeat)
        found = in_list(self.store.get(canvas))
        found = dict(found, document=with_skills(found['document'], self.skills))
        requests, rows, skipped = self.compiled(canvas, cards, scope, found['document'], keep_problems=True, here=here, sentence=sentence, away=away, without_words=without_words, words=words, arriving=arriving, levels=levels, seeds=seeds, must=must)
        said = said_instead(found['document'], words)
        # Each card's row stays one row: its times are one run's, the totals count every run (app/API.md, plan).
        repeat_check(found['document'], requests, rows, count)
        table = card_table(found['document'])
        answer, total, low, high, ranged = [], 0, 0, 0, False
        planned = []  # this batch's videos as Jobs will have them, for one that continues another of them
        # The jobs of the batch so far, prompt rewrites among them (run_once: rewrites_first, with_rewrites).
        rewritten = {info['card'] for info in self.forced_enhance(found['document'], cards, scope)}
        jobs = len(rewritten)
        # The chosen acceleration goes with every new video; a picture has none, nor has a second pass (accel_use.stamp).
        videos = [request.get('kind') == 'generate' and not request.get('refine_from') for request in requests]
        untimed = any(videos) and self.untimed()
        unsaid = [shown and untimed and video for video in videos]
        written, extra = set(), [0, 0, 0]  # enhance cards counted once; their time (total, low, high) is not repeated
        gone = set()    # the requests Jobs would refuse: what is made from one does not run either (run leaves both out)
        for request, row, without in zip(requests, rows, unsaid):
            entry = dict(card=row['card'], estimate_s=None, frames=None, seconds=request.get('seconds'), warnings=[],
                         problems=list(row['problems']))
            for info in row.get('enhance', ()):  # a prompt written before this card: its time, on the first row that waits
                if info['card'] in written:
                    continue
                written.add(info['card'])
                seconds, span = self.enhance_estimate(canvas, said, info)
                if seconds is not None:
                    entry['enhance_s'] = entry.get('enhance_s', 0) + round(seconds)
                    extra[0] += seconds
                    extra[1] += span[0] if span else seconds
                    extra[2] += span[1] if span else seconds
                    ranged = ranged or bool(span)
            if entry['problems'] or request.get('kind') == 'plugin_node':   # a plugin's own time is not known
                pass
            elif named_jobs(request) & gone:
                gone.add(request['ref'])
                entry['problems'] = [dict(code='missing_upstream')]
            elif self.jobs is None:
                entry['problems'].append(dict(code='not_ready'))
            else:
                try:
                    first = {info['card'] for info in row.get('enhance', ())} - rewritten
                    needs = len(first) + count * (1 if row.get('enhance') else len(with_rewrites([request])[0]))
                    if jobs + needs > MAX_BATCH:
                        raise specs.SpecError([dict(path='/jobs', message='At most %d runs at once.' % MAX_BATCH)])
                    result = plan_request(self.jobs.port, plannable(request), self.jobs)
                    earlier = self.continues(request, result.get('spec'), planned)
                except specs.SpecError as error:
                    gone.add(request['ref'])
                    entry['problems'] = [request_problem(problem) for problem in error.errors]
                    refused = True
                else:
                    entry['problems'] = once_made(request, result.get('spec') or {}, self.objects.input_root)
                    refused = bool(entry['problems'])
                    if refused:
                        gone.add(request['ref'])
                if not refused:
                    jobs += needs
                    rewritten |= first
                    geometry = result.get('geometry') or {}
                    entry.update(frames=geometry.get('frames'), seconds=geometry.get('seconds', entry['seconds']),
                                 warnings=warning_codes(result.get('warnings', []), result.get('chain_plan')))
                    blocks = (result.get('chain_plan') or {}).get('blocks') or []
                    if row.get('eased'):
                        entry['warnings'].append(dict(row['eased'], code='two_passes', parts=len(blocks)))
                    keeps = self.kept_of_film(request, row, requests, rows, table)
                    if keeps:
                        entry['warnings'].append(dict(keeps, code='keeps_film'))
                    if blocks:
                        entry['chain'] = dict(parts=len(blocks), **(dict(video_parts=earlier + len(blocks)) if earlier else {}))
                    seconds, span = (None, None) if without else self.queue_estimate(result.get('spec'))
                    if not without and not isinstance(seconds, (int, float)):
                        seconds = (result.get('estimate') or {}).get('seconds')
                    if not without and not isinstance(seconds, (int, float)):
                        seconds = self.rough_estimate(plan_request, request)
                        if seconds is not None:
                            entry['warnings'].append(dict(code='estimate_approximate'))
                    if isinstance(seconds, (int, float)):
                        entry['estimate_s'] = round(seconds)
                        total += seconds
                        # The queue's likely span for a request it has not timed itself (app/API.md, plan): the total's
                        # span adds each row's ends, a row without one counting its own time at both ends.
                        if span:
                            entry['estimate_range'] = [round(span[0]), round(span[1])]
                            ranged = True
                        low += span[0] if span else seconds
                        high += span[1] if span else seconds
            if row.get('loras_left_out'):
                # Not a problem (the card still runs), but never silent: the plan names the LoRAs it leaves out.
                entry['warnings'].append(dict(code='lora_left_out', loras=row['loras_left_out']))
            if count > 1:
                entry['repeat'] = count
                if (table[row['card']].get('settings') or {}).get('seed_after') == 'fixed':
                    entry['warnings'].append(dict(code='seed_fixed_repeat'))
            answer.append(entry)
        total, low, high = total * count + extra[0], low * count + extra[1], high * count + extra[2]
        whole = not any(unsaid)
        return dict(revision=found['revision'], rows=answer, total_s=round(total) if whole else None, skipped=skipped,
                    total_range=[round(low), round(high)] if ranged and whole else None, **(dict(untimed=True) if untimed and not shown else {}), **canvas_nodes.told((), skipped))

    def kept_of_film(self, request, row, requests, rows, table):
        """What a video that goes on from another keeps of that one instead of what its card's quality level says (accel_again);
        None for any other video. One that is made first in the same run is told by its own card."""
        from . import accel_again
        from .comfy_bridge import installation_root
        if request.get('kind') != 'generate' or not request.get('continue_from') or not isinstance(request['continue_from'], dict):
            return None
        root, cards = installation_root(), {'@' + str(one.get('ref')): (one, its['card']) for one, its in zip(requests, rows)}

        def chosen(card):
            settings = (table.get(card) or {}).get('settings') or {}
            own = settings.get('quality') is None and any(settings.get(name) is not None for name in ('sampling', 'base_steps'))
            return accel_again.level_names(root, settings.get('level') or settings.get('quality') or ('' if own else 'light'),
                                           {} if own else settings.get('level_values'))

        def film():
            source, seen = request['continue_from'], set()
            while str(source.get('from_job', '')).startswith('@'):
                name = source['from_job']
                if name in seen or name not in cards:
                    return None
                seen.add(name)
                one, card = cards[name]
                if not isinstance(one.get('continue_from'), dict):
                    return chosen(card)
                source = one['continue_from']
            return accel_again.film_names(root, self.objects.output_root, self.jobs.source_video(source))
        return accel_again.kept_of_film(root, film, lambda: chosen(row['card']))

    def continues(self, request, spec, planned):
        """Whether a video can continue the one of the same batch it names, which plannable() took out: SpecError with what
        Jobs would refuse the whole batch for (its quality, the parts of the row so far). `planned` receives its spec.
        Returns how many parts the video it goes on from has, 0 for a new video or when that is not known."""
        from .agent import spec as specs
        from .agent.jobs import continuation_problems, parts_problems
        if not isinstance(spec, dict) or 'kind' not in spec:
            return 0
        source, earlier = request.get('continue_from'), 0
        if isinstance(source, dict) and str(source.get('from_job', '')).startswith('@'):
            spec = dict(spec, continue_from=source)
            earlier = self.jobs.planned_parts(spec, planned) or 0
            problems = continuation_problems(spec) + parts_problems(spec, self.jobs.chain_runner(), planned=earlier or None)
            if problems:
                raise specs.SpecError(problems)
        elif source:
            earlier = self.jobs.made_parts(spec)
        planned.append(dict(id='@' + request['ref'], status='queued', spec=spec))
        return earlier

    def second_passes(self, canvas, cards, document):
        """The second pass of the preview each of these cards shows: (requests, rows, skipped, {card: (version, ref)}). A request
        names the preview and nothing else, so it goes on with that video's own words, seed and settings, whatever the card
        was changed to since. A card that shows no preview, is locked, or is at work already is left out."""
        if not isinstance(cards, list) or not cards or not all(isinstance(card, str) for card in cards):
            raise RunError('invalid_cards', 'cards is a list of card ids')
        table, requests, rows, skipped, shown = card_table(document), [], [], [], {}
        for identity in expand(document, cards, 'card'):
            card, versions = table[identity], [version for version in table[identity].get('versions') or [] if version.get('ref')]
            ref, reason = current_ref(card), None
            views = self.objects.views([ref, *(version['ref'] for version in versions if version['ref'].startswith('job:'))]) if ref else {}
            view = views.get(ref) or {}
            if view.get('state') == 'done' and view.get('work'):   # done a moment ago: the canvas names the job until the next look
                ref = view['work']
                view = self.objects.views([ref])[ref]
            if view.get('state') in ('failed', 'cancelled') and view.get('second_pass_of'):    # asked once more after it did not finish
                ref = next((version['ref'] for version in versions if version['id'] == view['second_pass_of']), None)
                view = self.objects.views([ref])[ref] if ref else {}
            if card['type'] != 'shot':
                reason = 'not_runnable'
            elif card.get('locked'):
                reason = 'locked'
            elif any(one.get('state') in ACTIVE for one in views.values()):
                reason = 'being_made'
            elif not ref or not ref.startswith('work:') or not view.get('preview_only') or view.get('second_pass') == 'gone':
                reason = 'not_preview'
            if reason:
                skipped.append(dict(card=identity, reason=reason))
                continue
            kept = first_kept(card)
            name, version = 'c%d' % len(requests), next_version(dict(card, versions=kept))
            before = next(one['id'] for one in kept if one.get('ref') in (ref, current_ref(card)))
            requests.append(dict(kind='generate', ref=name, refine_from=ref[len('work:'):], metadata=dict(canvas=dict(
                canvas=canvas, card=identity, version=version, second_pass_of=before))))
            rows.append(dict(card=identity, version=version, problems=[]))
            shown[identity] = before, ref
        return requests, rows, skipped, shown

    def canvas_lock(self, canvas):
        import threading
        with self.lock:
            return self.canvas_locks.setdefault(canvas, threading.RLock())

    def queue_estimate(self, spec):
        """The unified queue's time for this request (this machine's measured runs, the same number the queue shows
        once it is in line) and, for a request it has not timed itself, its likely span [low, high]; (None, None) when
        the task interface is off or has no time."""
        feed = self.objects.queue
        if feed is None or not isinstance(spec, dict) or not hasattr(feed, 'estimate'):
            return None, None
        try:
            answer = feed.estimate(spec)
        except Exception:  # the queue is a view; the forecast still answers
            return None, None
        seconds = answer.get('seconds') if isinstance(answer, dict) else None
        if not (isinstance(seconds, (int, float)) and seconds > 0):
            return None, None
        span = answer.get('range')
        number = lambda value: isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
        if not (isinstance(span, (list, tuple)) and len(span) == 2 and all(map(number, span)) and span[0] <= span[1]):
            span = None
        return seconds, (tuple(span) if span else None)

    def rough_estimate(self, plan_request, request):
        """When the forecast has no time for this request (references, for one, are not in its table), the time of the
        same shot without its media: a floor the page shows as approximate rather than nothing."""
        value = plannable(request)
        if not value.get('media'):
            return None
        value = {k: v for k, v in value.items() if k != 'media'}
        try:
            seconds = (plan_request(self.jobs.port, value, self.jobs).get('estimate') or {}).get('seconds')
        except Exception:
            return None
        return seconds if isinstance(seconds, (int, float)) else None

    def run(self, canvas, cards, scope, key, *, base_revision=None, by=None, repeat=None, edit=None, beside=(), shows=None, here=False, sentence=None, away=False, without_words=None, words=None, levels=None, seeds=None, must=False,
            second_pass=False):
        """`shows`: {card: ref}, what the page shows on the cards linked into these; a run that would be made with anything
        else is refused. So is a key already used once what its run is made from has changed since (material_of).
        `here`: the person asked for it on this computer (compile_cards); anyone else's run leaves plugin nodes out, and so does
        an assistant's without a `sentence` of the person's to run them for (canvas_nodes.Asked). `away`: a person asked for it on
        another device of the network, which runs those canvas_nodes.Away lets.
        With `edit`, pictures are changed as it says: each of `cards` in place, but those in `beside` from the photo they
        are linked to, as they stand. `second_pass`: the previews these cards show are finished instead (second_passes)."""
        count = 1 if second_pass else repeat_count(repeat)
        if edit is None and not second_pass and (canvas, key) not in self.answers:
            self.set_ready(canvas, cards, scope)
        with self.canvas_lock(canvas), self.asked_lock if sentence is not None else nullcontext():
            answer, made = self.answers.get((canvas, key)) or (None, None)
            if answer is None:
                made = {}
                answer = self.run_once(canvas, cards, scope, key, base_revision=base_revision, repeat=count, edit=edit, beside=beside, by=by, shows=shows, made=made, here=here, sentence=sentence, away=away, without_words=without_words, words=words, levels=levels, seeds=seeds, must=must, second_pass=second_pass)
                self.answers[(canvas, key)] = answer, made
                while len(self.answers) > ANSWERS_KEPT:  # the oldest go first; Jobs and the store still replay them
                    self.answers.pop(next(iter(self.answers)))
            else:
                self.same_material(canvas, made)
        # Outside the canvas's lock: a finished job's swap takes it too.
        self.tick(only=canvas)
        return answer

    def set_ready(self, canvas, cards, scope):
        """A video card nobody chose a quality on is made with the chosen acceleration, as it shows it: wait until that can
        be said, before the canvas is locked. Pictures and plugins' cards have none."""
        table = card_table(self.store.get(canvas)['document'])
        if scope == 'card' and isinstance(cards, list) and all(
                isinstance(card, str) and ((table.get(card) or {}).get('type') == 'image' or is_node(table.get(card) or {})) for card in cards):
            return
        from . import accel_use
        from .comfy_bridge import installation_root
        try:
            accel_use.ready(installation_root())
        except (OSError, ValueError):
            pass                    # no installation to be read: card_start says so

    def run_once(self, canvas, cards, scope, key, *, base_revision=None, repeat=1, edit=None, beside=(), by=None, shows=None, made=None, here=False, sentence=None, away=False, without_words=None, words=None, levels=None, seeds=None, must=False,
                 second_pass=False):
        """`made`: receives, for each card run, what its run is made from (made_from)."""
        from .agent import spec as specs
        if self.jobs is None:
            raise RunError('not_ready', 'Generation is not available yet.')
        # Before the revision check: the run's own versions moved the canvas past the revision it was planned on.
        earlier = self.earlier_run(key)
        if earlier:
            told = made_from(canvas, [row.get('spec') or {} for row in earlier])
            self.same_material(canvas, told)
            if made is not None:
                made.update(told)
            return self.replay(canvas, key, earlier)
        found = in_list(self.store.get(canvas))
        if base_revision is not None and base_revision != found['revision']:
            raise self.stale(found['revision'])
        document = with_skills(found['document'], self.skills)
        table = card_table(document)
        for identity, ref in (shows or {}).items():
            now = current_ref(table[identity]) if identity in table else None
            if other_material(now, ref):
                raise self.stale(found['revision'])
        from .prompt_english import waiting
        # A shot whose texts are being put into English now waits for them (a few seconds), as its prompt is sent once.
        shown, making, asked, seen = {}, [], cards, document
        if edit is not None:
            shown = self.shown_pictures(document, [card for card in cards if card not in beside])
            making = [card for card, (_, ref) in shown.items() if ref is None]
            asked = [card for card in cards if card not in making]
            sources = {card: ref for card, (_, ref) in shown.items() if ref is not None}
            seen = edited_in_place(document, sources, edit, lambda ref: self.picture_size(self.pictures(
                dict(cards={'now': dict(id='now', type='image', ref=ref)})), ref))
        if second_pass:
            requests, rows, skipped, shown = self.second_passes(canvas, cards, document)
            asked = []
        with waiting(ENGLISH_WAIT):
            requests, rows, skipped = (requests, rows, skipped) if second_pass else self.compiled(canvas, asked, scope, seen, here=here, sentence=sentence, away=away, without_words=without_words, words=words, levels=levels, seeds=seeds, must=must) if asked else ([], [], [])
        canvas_sent.as_changed(self.part_words(canvas), requests, rows, lambda request: part_frames(request, getattr(self.jobs, 'port', None)))
        skipped = skipped + [dict(card=card, reason='being_made') for card in making]
        forced = self.forced_enhance(document, cards, scope) if edit is None and not second_pass else []
        skipped = [row for row in skipped if row['card'] not in {info['card'] for info in forced}]
        if not requests and not forced:
            return dict(revision=found['revision'], runs=[], skipped=skipped, **canvas_nodes.told((), skipped))
        requests, rows = repeat_batch(document, requests, rows, repeat, canvas=canvas, key=key)
        if edit is None and not second_pass:
            material = material_of(document, [row['card'] for row in rows])
            for request, row in zip(requests, rows):
                request['metadata']['canvas']['made_from'] = material[row['card']]
        infos, enhances = self.rewrites_first(canvas, said_instead(document, words), requests, rows, forced)
        for request in requests:    # last: nothing is added to a request's metadata after this
            canvas_words.fit(request['metadata'])
        # Only a canvas's own run may name a plugin's node (Jobs refuses it from anyone else).
        own = dict(nodes=True) if any(request.get('kind') == 'plugin_node' for request in requests) else {}
        while True:
            submitted, places = with_rewrites(requests)
            try:
                receipt, replayed = self.jobs.submit_request(dict(jobs=enhances + submitted), client='canvas', key='canvas.' + key, **own)
                break
            except specs.SpecError as error:
                # Jobs takes a batch whole or not at all. The cards it refuses are left out, as the plan says they are,
                # with what is made from them, and the others run; nothing left to run is the refusal itself. So is any
                # refusal of pictures changed as told: the cards made for them are taken away again whole (canvas_ops).
                refused = refused_cards(error.errors, rows, [len(enhances) + place for place in places], len(enhances))
                requests, rows, left = without_refused(requests, rows, refused)
                if edit is not None or not refused or not requests:
                    raise RunError('invalid_request', str(error), problems=[request_problem(problem) for problem in error.errors]) from None
                skipped = skipped + left
                infos, enhances = still_written(infos, enhances, rows, forced)
        if edit is None and not second_pass and made is not None:   # of what runs only: another card's change does not make it another run
            made.update(made_from(canvas, requests))
        # Jobs answers rows, or on a replay of the same key the rows it made the first time (or a receipt).
        everything = (list(receipt['jobs']) if isinstance(receipt, dict) else [job['id'] for job in receipt])
        # {enhance card: its rewrite's job}; a line said by itself (said_instead) has no card to show it on.
        written = {card: job for card, job in zip(infos, everything[:len(enhances)]) if card in card_table(document)}
        identities = [everything[len(enhances) + place] for place in places]
        added = {}

        def add_versions(table):
            # One update per card: all its new versions (one per run), the first of them current, as it starts first.
            changes, unversioned = {}, {}
            for index, (row, job) in enumerate(zip(rows, identities)):
                card = table.get(row['card'])
                if card is None:    # removed since the run started: its job still runs and shows in the task list
                    continue
                if row['version'] is None:      # what it makes is no version: the card keeps the run itself
                    if is_node(card):
                        unversioned.setdefault(row['card'], []).append(job)
                    continue
                change = changes.get(row['card'])
                if change is None:
                    change = changes[row['card']] = dict(versions=[dict(version) for version in
                                                                   (first_kept(card) if second_pass else card.get('versions') or [])], current=None)
                versions = change['versions']
                version = next((v['id'] for v in versions if v.get('ref') == 'job:' + job), None)
                if version is None:
                    taken = {v['id'] for v in versions}
                    version = row['version'] if row['version'] not in taken else next_version(card, taken)
                    versions.append(dict(id=version, ref='job:' + job))
                added[index] = version
                if change['current'] is None:
                    change['current'] = version
            operations = [dict(op='update', id=card, set=change) for card, change in changes.items()] + [
                dict(op='results', id=card, **dict(results(table[card]), running=dict(jobs=jobs[:RESULT_EACH]))) for card, jobs in unversioned.items()]
            for identity, job in written.items():  # the card shows its words being written until the job ends
                card = table.get(identity)
                if card is not None:
                    state = dict(enhance_state(card), job=job)
                    if state.get('failed'):     # one that did not fail stays as its own change left it, or undo would skip it
                        state.pop('failed')
                    operations.append(dict(op='update', id=identity,
                                           set=dict(settings=dict(card.get('settings') or {}, enhance=state))))
            return operations
        # The new versions are bookkeeping for the run that already started: written by the server, outside every
        # undo stack, on the revision just read so a change made meanwhile is never overwritten.
        result = self.write(canvas, 'run.' + key, add_versions, 'run', engine=any(row['version'] is None for row in rows))
        runs = [dict(card=row['card'], version=added.get(index, row['version']), ref='job:' + job)
                for index, (row, job) in enumerate(zip(rows, identities))]
        for run, row in zip(runs, rows):
            if 'repeat' in row:
                run.update(seed=row['seed'], repeat=dict(index=row['repeat']['index'], count=row['repeat']['count']))
        # The versions of one card's runs, as they were written (a version taken meanwhile moves a run to the next id).
        batches = {}
        for run, row in zip(runs, rows):
            if 'repeat' in row:
                batches.setdefault(run['card'], []).append(run['version'])
        if self.record_cast is not None:
            for index, (run, request) in enumerate(zip(runs, requests)):
                used = (request.get('metadata') or {}).get('cast_revisions')
                if used and index in added:
                    try:
                        self.record_cast(canvas, run['card'], run['version'], dict(used))
                    except Exception:  # a note for later prompts; the run itself is in place
                        pass
        if self.carry_inputs is not None:
            for index, run in enumerate(runs):
                if index in added and shown.get(run['card'], (None,))[0]:
                    try:
                        self.carry_inputs(canvas, run['card'], shown[run['card']][0], run['version'])
                    except Exception:  # a note for the page's mark; the run itself is in place
                        pass
        if self.record_inputs is not None:
            # What each new version is made from, for "Upstream changed": the canvas as it was run, a card given a new
            # version by this run marked by that version.
            made = {run['card']: run['version'] for index, run in enumerate(runs) if index in added}
            # A node whose result no version can hold is marked by its run, as its card will be (input_mark).
            unheld = {run['card']: 'n:' + run['ref'][4:] for run in runs if run['version'] is None}
            # A card such a node made beside its result is made again by the same run, and marked once it is (settle).
            jobs_of, table = {run['card']: run['ref'][4:] for run in runs}, card_table(document)
            again = {identity: AWAITED + jobs_of[node] + ':' + identity for identity, node in made_by(document).items()
                     if node in jobs_of and identity not in jobs_of and not (table.get(identity) or {}).get('locked')}
            into, recorded = incoming_index(document), set()
            for index, run in enumerate(runs):
                if index not in added or run['card'] in shown or (run['card'], run['version']) in recorded:
                    continue
                recorded.add((run['card'], run['version']))
                try:
                    marks = inputs_of(document, run['card'], made, into)
                    marks.update({source: AWAITED + written[source] for source in marks if source in written})
                    marks.update({source: known[source] for known in (unheld, again) for source in marks if source in known})
                    try:
                        table = card_table(document)
                        own = table[run['card']].get('settings'), strip_names(table, into.get(run['card'], []), self.cast_card)
                    except Exception:  # a character that cannot be read now: only the marks are kept
                        own = None
                    self.record_inputs(canvas, run['card'], run['version'], marks, own)
                except Exception:  # a note for the page's mark; the run itself is in place
                    pass
        for run in runs:
            self.watch(run['ref'][4:], canvas, run['card'], run['version'], batch=batches.get(run['card']),
                       back=shown[run['card']] if second_pass else None)
        for identity, job in written.items():
            self.watch_enhance(job, canvas, identity, infos[identity]['sig'], infos[identity].get('force'), infos[identity].get('marks'), TURN.get(), by,
                               device=infos[identity].get('device'), skills=[skill['card'] for skill in infos[identity].get('skills') or ()])
        return dict(revision=result['revision'] if result else found['revision'], runs=runs, skipped=skipped, **canvas_nodes.told(requests, skipped),
                    **(dict(enhancing=[dict(card=identity, job=job) for identity, job in written.items()]) if written else {}))

    def rewrites_first(self, canvas, document, requests, rows, forced):
        """({enhance card: its enhance_need}, their jobs): one rewrite each, first in the batch. The cards that take its
        words ask for them, with what they are written from as the fallback; a card asked for by name is written again
        whatever it was written from."""
        infos = {}
        for row in rows:
            for info in row.get('enhance', ()):
                infos.setdefault(info['card'], info)
        for info in forced:
            infos[info['card']] = dict(info, **{k: v for k, v in infos.get(info['card'], {}).items() if k in ('seconds', 'picture')})
        pictures, enhances, refs = self.pictures(document) if infos else {}, [], {}

        def file_of(ref):
            name = picture_file(ref, pictures)
            return dict(file=name) if name else None
        for identity, info in infos.items():
            refs[identity] = 'e%d' % len(enhances)
            if info['seconds'] is None:
                info['seconds'] = self.enhance_seconds(document, identity)
            if info['target'] == 'image' and not info.get('picture'):
                info['picture'] = self.enhance_picture(document, identity)
            info['device'] = self.store.from_devices(canvas_origin.feeding(document, identity))
            enhances.append(enhance_request(info, canvas, refs[identity], file_of))
        for request, row in zip(requests, rows):
            if row.get('enhance') and isinstance(request.get('prompt'), str):
                job = '@' + refs[row['enhance'][0]['card']]
                if request.get('kind', 'generate') == 'generate':
                    request['prompt'] = dict(from_job=job, fallback=request['prompt'], **(dict(then=row['then']) if row.get('then') else {}))
                else:   # a picture takes its words as it starts (Jobs.rewritten)
                    request['after'] = [*request.get('after', ()), job]
                    request['metadata']['canvas']['rewritten'] = True
        return infos, enhances

    def enhance_picture(self, document, identity):
        """What the first picture card after an enhance card is made with (picture_made)."""
        table, into = card_table(document), incoming_index(document)
        for link in link_list(document):
            target = table.get(link['to']['card'])
            if link['from']['card'] == identity and link['use'] == 'prompt' and target is not None and target['type'] == 'image':
                settings, links = target.get('settings') or {}, [row for row in into.get(target['id'], ()) if row.get('enabled') is not False]
                made = picture_made(dict(lora_maker(document, links, settings, self.made_for()), **{k: v for k, v in settings.items() if v is not None}),
                                    sum(row['use'] in ('refine', 'reference') for row in links),
                                    any(row['use'] == 'refine' and row.get('mask') for row in links),
                                    bool(loras_on(settings) or linked_loras(document, links, 'image')))
                return made if 'aspect' in made or 'width' in made and 'height' in made else dict(made, aspect=DEFAULT_FRAME['image'])
        return {}

    def enhance_estimate(self, canvas, document, info):
        """(seconds, span) of a rewrite by the queue's own forecast, (None, None) when it has none."""
        from .agent import spec as specs
        try:
            seconds = info['seconds'] or self.enhance_seconds(document, info['card'])
            spec = specs.normalize(enhance_request(dict(info, seconds=seconds, pictures=[]), canvas, 'e0', lambda ref: None),
                                   port=getattr(self.jobs, 'port', None))
        except Exception:  # an estimate is a view; the run itself is still checked on submit
            return None, None
        return self.queue_estimate(spec)

    def forced_enhance(self, document, cards, scope):
        """The enhance cards a run names itself (scope card): written again at once, as the card's own re-enhance."""
        if scope != 'card':
            return []
        table, into, found = card_table(document), incoming_index(document), []
        for identity in dict.fromkeys(cards):
            card = table.get(identity)
            if card is not None and card['type'] == 'enhance':
                need = enhance_need(document, card, into, table, force=True, cast_card=self.cast_card)
                if need is not None:
                    found.append(need)
        return found

    def enhance_seconds(self, document, identity):
        """How long the videos after an enhance card are: the longest, for the rewrite's timing."""
        table, seconds = card_table(document), 0
        for link in link_list(document):
            target = table.get(link['to']['card'])
            if link['from']['card'] == identity and link['use'] == 'prompt' and target is not None and target['type'] == 'shot':
                value = (target.get('settings') or {}).get('seconds')
                seconds = max(seconds, value if isinstance(value, (int, float)) and not isinstance(value, bool) else DEFAULT_SECONDS)
        return seconds or DEFAULT_SECONDS

    def watch_enhance(self, job, canvas, card, sig, force=False, marks=None, turn=None, by=None, device=False, skills=None):
        """by: the page that asked for this rewrite by name, whose undo takes it back (finish_enhance). device: another
        device wrote what it is made from. skills: the writing style cards it was written by, in order."""
        with self.lock:
            self.enhancing[job] = dict(canvas=canvas, card=card, sig=sig, force=bool(force), marks=marks if isinstance(marks, dict) else {},
                                       turn=turn if isinstance(turn, str) and TURN_NAME.match(turn) else None, by=by, device=bool(device),
                                       skills=[card for card in skills if isinstance(card, str)] if isinstance(skills, list) else [])

    def tick_enhance(self, only=None):
        """A finished rewrite's words become its card's text; a failed one marks the card failed."""
        with self.lock:
            pending = {job: dict(origin) for job, origin in self.enhancing.items() if only is None or origin['canvas'] == only}
        for job, origin in pending.items():
            try:
                row = self.jobs.get(job)
            except Exception:  # forgotten by Jobs: it will never answer
                row = None
            if row is not None and row.get('status') not in ENHANCE_ENDED:
                continue
            result = row.get('result') if row is not None and row.get('status') == 'succeeded' else None
            words = result.get('text') if isinstance(result, dict) else None
            if self.finish_enhance(job, origin, words.strip() if isinstance(words, str) and words.strip() else None,
                                   stopped=row is not None and row.get('status') == 'cancelled',
                                   skills=skills_read(origin.get('skills'), result.get('skills') if isinstance(result, dict) else None)):
                with self.lock:
                    self.enhancing.pop(job, None)

    def finish_enhance(self, job, origin, words, *, stopped=False, skills=()):
        """Write a rewrite's end on its card. A card written by the person since (unless this rewrite was asked for by
        name) or given another rewrite keeps what it has; the words replaced are kept beside the new ones (words_kept).
        Words a page asked for by name are its own change, which its undo takes back; words an assistant's run asked for
        belong to the sentence it ran for (TURN), so taking that back takes them too; any other rewrite is outside the
        undo stack. True when done with the job."""
        gave = 't:' + text_mark(words) if words else None

        written = False

        def build(table):
            nonlocal gave, written
            written = False
            card = table.get(origin['card'])
            if card is None:
                return []
            if not words:       # what waited for it was made from what the card has
                gave = input_mark(card)
            state = dict(enhance_state(card))
            if state.get('job') != job:
                return []
            state.pop('job', None)
            change = {}
            if words and (origin.get('force') or not by_hand(card)):
                state.update(sig=origin['sig'], marks=origin.get('marks') or {}, edited=False)
                state.pop('failed', None)
                state.pop('skills', None)
                if skills:      # which writing styles these words were written by, and how much of each was read
                    state['skills'] = list(skills)
                change['text'], written = words, True
                before = words_kept(card, words)
                if before:
                    state['before'] = before
            elif not words and not stopped:     # one the person stopped has not failed
                state['failed'] = True
            change['settings'] = dict(card.get('settings') or {}, enhance=state)
            return [dict(op='update', id=origin['card'], set=change)]
        lock = self.canvas_lock(origin['canvas'])
        if not lock.acquire(blocking=False):
            return False
        asked, wrote = TURN.set(origin.get('turn')), canvas_origin.DEVICE.set(bool(origin.get('device')))
        page = origin.get('by') if origin.get('force') and not origin.get('turn') else None
        try:
            try:
                self.write(origin['canvas'], ENHANCED_KEY + job, build, 'saved', by=lambda: page if page and written else 'server')
            except Exception as error:
                if not page or getattr(error, 'code', None) != 'not_found':
                    raise
                # A canvas deleted meanwhile takes no more changes of a page: these words were asked for before that, and
                # are on it when it is restored.
                self.write(origin['canvas'], ENHANCED_KEY + job, build, 'saved')
        except Exception as error:  # the canvas is gone or kept changing: the next tick tries again
            return getattr(error, 'code', None) == 'not_found'
        finally:
            TURN.reset(asked)
            canvas_origin.DEVICE.reset(wrote)
            lock.release()
        if self.settle_inputs is not None:
            try:
                self.settle_inputs(origin['canvas'], AWAITED + job, gave)
            except Exception:  # a note for the page's mark; the words are in place
                pass
        return True

    def same_material(self, canvas, made):
        """Refuses the answer of an earlier run once a card it made would be made from something else now. `made`: the
        run's made_from; none for a run that changed finished pictures, or of a version that did not keep it."""
        if not made:
            return
        cast = {identity: revision for row in made.values() for identity, revision in row['cast'].items()}
        now = {identity: cast_lookup(self.cast_card, dict(ref='cast:' + identity)) for identity in cast}
        if any(now[identity] is None or now[identity].get('revision', 0) != revision for identity, revision in cast.items()):
            raise RunError('idempotency_conflict', 'This key was already used for a run with a character, scene or prop as it was then.')
        document = with_skills(self.store.get(canvas)['document'], self.skills)
        now = material_of(document, [card for card in made if card in card_table(document)], made)
        if any(row['mark'] != made[card]['mark'] or row['shown'].keys() != made[card]['shown'].keys()
               or any(version != made[card]['shown'][source][0] or other_material(ref, made[card]['shown'][source][1])
                      for source, (version, ref) in row['shown'].items())
               for card, row in now.items()):
            raise RunError('idempotency_conflict', 'This key was already used for a run of other material.')

    def earlier_run(self, key):
        """The jobs a run with this key already started, in the order it gave them (Jobs' receipt for canvas.<key>),
        or None. self.answers holds a run's answer only until the engine restarts; after that, compiling the canvas
        again would meet the run's own new versions and ask Jobs for a batch other than the one it holds."""
        listing = getattr(self.jobs, 'list', None)
        if listing is None:
            return None
        for row in listing(limit=None):
            for receipt in row.get('receipts') or ():
                if receipt.get('key') == 'canvas.' + key and receipt.get('client') == 'canvas':
                    found = []
                    for identity in receipt.get('jobs') or ():
                        try:
                            found.append(self.jobs.get(identity))
                        except Exception:  # forgotten by Jobs since: the rest still answer
                            continue
                    return found
        return None

    def replay(self, canvas, key, rows):
        """The answer of a run Jobs already holds (earlier_run), from each job's own metadata: its card, version and,
        for one of several runs, its seed and place. Nothing is submitted. A version the first attempt did not get to
        write is written now, as the run would have; skipped is empty, the cards left out then being unknown. Jobs'
        key names no canvas: jobs of another canvas's run under the same key are idempotency_conflict, never an
        answer here and never versions on this canvas's cards."""
        metadata = lambda row: (row.get('spec') or {}).get('metadata') or {}
        for row in rows:  # a rewrite made first for the run: watched again, not a version
            origin = metadata(row).get('canvas_enhance')
            if isinstance(origin, dict) and origin.get('canvas') == canvas and origin.get('card'):
                self.watch_enhance(row['id'], canvas, origin['card'], origin.get('sig'), origin.get('force'), origin.get('marks'), origin.get('turn'),
                                   device=origin.get('device'), skills=origin.get('skills'))
        rows = [row for row in rows if not isinstance(metadata(row).get('canvas_enhance'), dict)]
        origins = [metadata(row).get('canvas') for row in rows]
        if any(not isinstance(origin, dict) or origin.get('canvas') != canvas for origin in origins):
            raise RunError('idempotency_conflict', 'This key was already used for a run of another canvas.')
        runs, batches, whole = [], {}, {'job:' + row['id']: went_on_from(row) for row in rows}
        for row, origin in zip(rows, origins):
            if not origin.get('card'):
                continue
            run = dict(card=origin['card'], version=origin.get('version'), ref='job:' + row['id'])
            repeat = origin.get('repeat') if isinstance(origin.get('repeat'), dict) else None
            if repeat is not None:
                run.update(seed=row['spec'].get('seed'), repeat=dict(index=repeat.get('index'), count=repeat.get('count')))
                if isinstance(repeat.get('versions'), list):
                    batches[run['card']] = repeat['versions']
            runs.append(run)

        def build(table):
            changes = {}
            for run in runs:
                card = table.get(run['card'])
                if card is None or run['version'] is None:
                    continue
                change = changes.setdefault(run['card'], dict(versions=[dict(v) for v in (first_kept(card) if whole.get(run['ref']) else card.get('versions') or [])],
                                                              current=None))
                if any(v['id'] == run['version'] or v.get('ref') == run['ref'] for v in change['versions']):
                    continue
                change['versions'].append(dict(id=run['version'], ref=run['ref']))
                if change['current'] is None:
                    change['current'] = run['version']
            return [dict(op='update', id=card, set=change) for card, change in changes.items() if change['current']]
        with self.canvas_lock(canvas):
            result = self.write(canvas, 'run.' + key, build, 'run')
        for run in runs:
            self.watch(run['ref'][4:], canvas, run['card'], run['version'], batch=batches.get(run['card']), back=whole.get(run['ref']))
        revision = result['revision'] if result else self.store.get(canvas)['revision']
        return dict(revision=revision, runs=runs, skipped=[], **canvas_nodes.told([row.get('spec') or {} for row in rows]))

    def write(self, canvas, key, build, kind, *, attempts=8, by=lambda: 'server', engine=False):
        """Apply build(cards)'s operations on the revision just read, reading again when someone changed the canvas in
        between; None when there is nothing to write."""
        for _ in range(attempts):
            found = self.store.get(canvas)
            operations = build(card_table(found['document']))
            if not operations:
                return None
            try:
                result = self.store.apply(canvas, found['revision'], key, operations, by=by(), **(dict(engine=True) if engine else {}))
            except Exception as error:
                if getattr(error, 'code', None) == 'stale_revision':
                    continue
                raise
            self.announce(canvas, result, kind, operations)
            return result
        raise RunError('busy', 'The canvas kept changing; try again.')

    def of_film(self, job):
        """Whether the job is a take of a film (agent/productions)."""
        try:
            return self.jobs is not None and bool((self.jobs.get(job).get('parent') or {}).get('production'))
        except KeyError:
            return False

    def stopper(self, job, by):
        """Who stops it: for a take of a film the user, so the film is told and nobody films it again unasked."""
        return 'user' if self.of_film(job) else by

    def cancel(self, job, *, by='canvas', batch=False):
        """Stop a job. `batch`: with every other run of its card, however many requests they were asked for in, the ones
        waiting before the one at work, so none starts meanwhile; `kept` in the answer is how many of those made together
        with them (repeat) were finished already."""
        if self.jobs is None:
            raise RunError('not_ready', 'Generation is not available yet.')
        if not isinstance(job, str) or not JOB_ID.match(job):
            raise RunError('invalid_job', 'Not a job id.')
        with self.lock:
            origin = dict(self.watched.get(job) or {}) if batch else {}
        if batch and not origin:    # just finished: not watched any more, and the others are to stop all the same
            row = self.jobs.get(job)
            of = ((row.get('spec') or {}).get('metadata') or {}).get('canvas') if isinstance(row, dict) else None
            if isinstance(of, dict) and of.get('canvas') and of.get('card'):
                origin = dict(canvas=of['canvas'], card=of['card'], batch=(of.get('repeat') or {}).get('versions') or [])
        with self.lock:
            mates = {} if not origin else {other: one for other, one in self.watched.items()
                     if (one['canvas'], one['card']) == (origin['canvas'], origin['card'])}
        if mates:
            views = self.objects.views(['job:' + other for other in mates])
            for other in sorted(mates, reverse=True, key=lambda other: views['job:' + other].get('state') != 'running'):
                self.jobs.cancel(other, by=self.stopper(other, by))
        row = self.jobs.cancel(job, by=self.stopper(job, by))
        if mates:
            self.cancel_rewrites([job, *mates], by=by)
        view = self.objects.views(['job:' + job])['job:' + job]
        answer = dict(state=view.get('state'), job=row.get('id') if isinstance(row, dict) else job)
        if mates:
            answer['kept'] = self.finished_of(origin, {version for one in (origin, *mates.values()) for version in one.get('batch') or ()})
        return answer

    def cancel_rewrites(self, stopped, *, by):
        """Stop the rewrites asked for by these stopped runs alone: their card's own switch, or one line of an enhance card's words
        (said_instead). A rewrite of an enhance card itself goes on: its words are that card's."""
        from .agent.jobs import JobError
        for name in dict.fromkeys(name for job in stopped for name in (self.jobs.get(job) or {}).get('depends_on') or ()):
            try:
                row = self.jobs.get(name)
                origin = ((row.get('spec') or {}).get('metadata') or {}).get('canvas_enhance') or {}
                if row.get('kind') == 'enhance' and STATES.get(row.get('status')) in ACTIVE and str(origin.get('card') or SAID).startswith(SAID):
                    self.jobs.cancel(name, by=by)
            except (KeyError, LookupError, JobError):
                continue

    def finished_of(self, origin, batch):
        """How many of a card's runs made together, by their versions, have made something."""
        try:
            card = card_table(self.store.get(origin['canvas'])['document']).get(origin['card']) or {}
        except Exception:  # the canvas went away: the runs are stopped all the same
            return 0
        refs = [version['ref'] for version in card.get('versions') or [] if version['id'] in batch and version.get('ref')]
        views = self.objects.views(refs) if refs else {}
        return sum(ref.startswith('work:') or views[ref].get('state') == 'done' for ref in refs)

    def watch(self, job, canvas, card, version, batch=None, ended=False, back=None):
        """batch: the versions of one card's runs made together (repeat), whose last to finish becomes current.
        ended: the job had ended before a restart (recover): a picture's, whose ref never changes, does not take its
        turn as current again (the person may have picked another version since).
        back: (version, ref) of the preview this is the second pass of: shown again when it is stopped."""
        with self.lock:
            self.watched[job] = dict(canvas=canvas, card=card, version=version, **({'batch': list(batch)} if batch else {}),
                                     **({'ended': True} if ended else {}), **({'back': list(back)} if back else {}))

    def recover(self):
        """After a restart, or once this process has the jobs of another one: watch again the canvas jobs still running, and finish swapping the ones that ended. One whose
        record cannot be read is left out and the others go on; one watched since (a run on the page) stays as it is."""
        if self.jobs is None:
            return
        horizon = self.clock() - WATCH_DAYS * 86400
        for row in self.jobs.list(limit=None):
            with self.lock:
                known = row.get('id') in self.watched or row.get('id') in self.enhancing
            if known:
                continue
            try:
                self.recover_job(row, horizon)
            except Exception:
                logging.getLogger(__name__).warning('[FreeVideo] An earlier job of a canvas could not be followed', exc_info=True)

    def recover_job(self, row, horizon=0):
        """Watch a job by what it says itself of its canvas and card; not one that ended before `horizon`."""
        def named(value, *keys):    # names are text: another kind would stop the one task that follows every canvas (tick)
            return isinstance(value, dict) and all(isinstance(value.get(key), str) and value[key] for key in keys)
        metadata = (row.get('spec') or {}).get('metadata') or {}
        origin = metadata.get('canvas')
        rewrite = metadata.get('canvas_enhance')
        if named(rewrite, 'canvas', 'card'):
            finished = row.get('finished_at')
            if row.get('status') not in ENHANCE_ENDED or (isinstance(finished, (int, float)) and finished >= horizon):
                self.watch_enhance(row['id'], rewrite['canvas'], rewrite['card'], rewrite.get('sig'), rewrite.get('force'), rewrite.get('marks'), rewrite.get('turn'),
                                   device=rewrite.get('device'), skills=rewrite.get('skills'))
            return
        if not named(origin, 'canvas') or not isinstance(origin.get('card'), (str, type(None))):
            return
        ended = row.get('status') in ('succeeded', 'failed', 'cancelled', 'interrupted')
        if ended and not isinstance(row.get('finished_at'), (int, float)) or ended and row['finished_at'] < horizon:
            return
        repeat = origin.get('repeat') if isinstance(origin.get('repeat'), dict) else {}
        batch = repeat.get('versions') if isinstance(repeat.get('versions'), list) else None
        self.watch(row['id'], origin['canvas'], origin.get('card'), origin.get('version'), batch=batch, ended=ended, back=went_on_from(row))

    def brought_back(self, patches):
        """A change put cards back (`patches` hold them whole). A job they name that ended while its card was away was let go, as
        there was nothing to write it on: watched again, so its result comes now and not only after a restart."""
        if self.jobs is None:
            return
        cards = {patch['id']: patch['value'] for patch in patches or () if patch.get('area') == 'cards' and patch.get('value')}
        for job in jobs_named(dict(cards=cards)):
            try:
                row = self.jobs.get(job)
            except Exception:   # forgotten by Jobs: the card says so
                continue
            with self.lock:     # still followed: it is written when it ends, and keeps what is known of who asked for it
                held = job in self.enhancing or job in self.watched and row.get('status') not in ENHANCE_ENDED
            if not held:
                self.recover_job(row)

    def tick(self, only=None):
        """Send each watched job's view when it changed; a finished job's version becomes its saved work."""
        self.tick_enhance(only)
        with self.lock:
            held = dict(self.watched)
            watched = {job: dict(origin) for job, origin in held.items() if only is None or origin['canvas'] == only}
        if not watched:
            return
        views = self.read_now(['job:' + job for job in watched])
        # The saved work of a run that ended: the run waits for the next look when it cannot be read yet.
        works = {view['work'] for view in views.values() if view.get('state') == 'done' and view.get('work')}
        done = self.read_now(sorted(works)) if works else {}
        watched = {job: origin for job, origin in watched.items() if 'job:' + job in views
                   and (views['job:' + job].get('work') not in works or views['job:' + job]['work'] in done)}
        changed = {}
        for job, origin in watched.items():
            ref = 'job:' + job
            if self.shown.get(ref) != views[ref]:
                changed.setdefault(origin['canvas'], {})[ref] = views[ref]
        # A page learns the work's view before the version's ref turns into it: the views go out first, the saved
        # change after, so no page is left holding a ref it has no view for.
        works = {job: views['job:' + job]['work'] for job in watched
                 if views['job:' + job].get('state') == 'done' and views['job:' + job].get('work')}
        for job, work in works.items():
            changed.setdefault(watched[job]['canvas'], {})[work] = done[work]
            back = watched[job].get('back')
            if back:                    # the preview says from now on that its whole video is there
                changed[watched[job]['canvas']].update(self.read_now([back[1]]))
        # What a page was sent is kept only once it was: a change that did not go out is one still on the next look.
        for canvas, values in changed.items():
            try:
                if self.publish is not None:
                    self.publish(canvas, dict(type='objects', views=values))
            except Exception:  # one canvas that cannot be told must not stop the others' progress
                self.went(canvas, False, 'What the runs of a canvas do could not be sent')
                continue
            self.went(canvas, True)
            self.shown.update(values)
        for job, origin in watched.items():
            ref = 'job:' + job
            view = views[ref]
            # A picture's job keeps its ref (it has no saved work to turn into); one of a batch still takes its turn
            # as current when it ends, as a video's does, so the last to finish is the one shown.
            if view.get('node'):
                swapped = self.settle(job, origin) if view.get('state') == 'done' else True
            elif job in works:
                swapped = self.swap(job, origin, works[job])
            elif origin.get('batch') and not origin.get('ended') and view.get('state') == 'done':
                swapped = self.swap(job, origin, None)
            elif origin.get('back') and view.get('state') == 'cancelled':     # also one stopped just before a restart
                swapped = self.turn_back(job, origin)
            else:
                swapped = True
            if swapped is None:
                continue
            if not swapped:
                origin['tries'] = origin.get('tries', 0) + 1
                if origin['tries'] < SWAP_TRIES:  # the canvas was busy: try again on the next tick
                    with self.lock:
                        if job in self.watched:
                            self.watched[job]['tries'] = origin['tries']
                    continue
            if view.get('state') in ('done', 'failed', 'cancelled', 'missing') and self.shown.get(ref) == view:   # its end was sent
                self.mark_made(job, origin)
                with self.lock:
                    if self.watched.get(job) is held[job]:   # else its card was put back meanwhile (brought_back): once more
                        self.watched.pop(job)
                self.shown.pop(ref, None)
                self.shown.pop(works.get(job), None)
                self.failing.pop(ref, None)

    def read_now(self, refs):
        """The views of runs and works as they are now. One that cannot be read at this moment (a file in use, a busy
        database) is left out, not called missing, and holds up none of the others: its card keeps what it shows and the
        next look reads it again, for UNREAD_LOOKS looks."""
        found, unread = {}, set()
        try:
            found = self.objects.views(refs, unread)
        except Exception:
            for ref in refs:
                try:
                    found.update(self.objects.views([ref], unread))
                except Exception:
                    found[ref] = missing(ref.split(':', 1)[0])
                    unread.add(ref)
                    self.went(ref, False, 'What a run on a canvas does could not be read')
        for ref in list(found):
            if ref not in unread:
                self.went(ref, True)
                continue
            if ref not in self.failing or self.failing[ref] < UNREAD_LOOKS:
                del found[ref]
            self.failing[ref] = self.failing.get(ref, 0) + 1
        return found

    def went(self, what, well, trouble=''):
        """Said in the log once, until it goes well again."""
        if well:
            self.failing.pop(what, None)
        elif what not in self.failing:
            self.failing[what] = 0
            logging.getLogger(__name__).warning('[FreeVideo] %s; it is tried again', trouble, exc_info=True)

    def settle(self, job, origin):
        """A finished plugin node's run, written in one change: the card's version, what each output gave, and the cards
        that come down from it (canvas_nodes.finished). Only here do results reach a canvas, from Jobs' own record."""
        try:
            row = self.jobs.get(job)
        except Exception:   # forgotten by Jobs: there is nothing left to write
            return True
        answer, at = row.get('result'), row.get('finished_at')
        if not isinstance(answer, dict) or not isinstance(at, (int, float)):
            return True
        try:
            node = (self.node_table() or {}).get(self.card_type(origin))
        except RunError:   # they are being loaded: written at a later tick, with what each output is known
            return None

        def size(ref):
            view = self.objects.views([ref])[ref]
            return view if view.get('state') != 'missing' else None

        def build(table):
            return canvas_nodes.finished(dict(cards=table), origin['card'], job, at, answer, node, view=size)
        return self.written(origin, 'server.job.' + job, build, engine=True)

    def mark_made(self, job, origin):
        """This run has ended, however it did: what was recorded while a node was still to make its cards again by it (AWAITED) is
        given their marks as they are now."""
        if self.settle_inputs is None:
            return
        try:
            table = card_table(self.store.get(origin['canvas'])['document'])
            self.settle_inputs(origin['canvas'], AWAITED + job + ':', {identity: input_mark(card) for identity, card in table.items()})
        except Exception:  # a note for the page's mark; what was made is in place
            pass

    def card_type(self, origin):
        try:
            return (card_table(self.store.get(origin['canvas'])['document']).get(origin['card']) or {}).get('type')
        except Exception:   # the canvas is gone
            return None

    def swap(self, job, origin, work):
        """The finished version names its saved work instead of the job, which Jobs eventually forgets. `work` None:
        a job with no saved work (a picture's): its ref stays, only its turn as current is taken."""
        def build(table):
            card = table.get(origin['card'])
            if card is None:
                return []
            versions = [dict(version) for version in card.get('versions') or []]
            hit = False
            for version in versions:
                if version.get('ref') == 'job:' + job:
                    hit = True
                    if work is not None:
                        version['ref'] = work
            change = dict(versions=versions) if work is not None else {}
            # One of a card's runs made together: the one that finished last is current, unless the person has picked
            # a version from outside them since.
            if hit and origin.get('batch') and card.get('current') in origin['batch'] and origin.get('version'):
                change['current'] = origin['version']
            return [dict(op='update', id=origin['card'], set=change)] if hit and change else []
        return self.written(origin, 'server.job.' + job, build)

    def written(self, origin, key, build, *, engine=False):
        """build's change written on the canvas: True, False when it could not be, None when it is left for a later tick."""
        # A run being submitted on this canvas holds its lock while it waits for the machine's limit: the swap is left
        # for a later tick, so the one thread that follows every canvas never stands still behind it.
        lock = self.canvas_lock(origin['canvas'])
        if not lock.acquire(blocking=False):
            return None
        try:
            self.write(origin['canvas'], key, build, 'saved', engine=engine)
        except Exception as error:  # the canvas is gone or kept changing; the job view still points at the work
            return getattr(error, 'code', None) == 'not_found'
        finally:
            lock.release()
        return True

    def turn_back(self, job, origin):
        """A second pass that was stopped: its card shows the preview again, unless another version was picked since."""
        def build(table):
            card = table.get(origin['card'])
            versions = {version['id']: version.get('ref') for version in (card or {}).get('versions') or []}
            if card is None or versions.get(card.get('current')) != 'job:' + job or origin['back'][0] not in versions:
                return []
            return [dict(op='update', id=origin['card'], set=dict(current=origin['back'][0]))]
        lock = self.canvas_lock(origin['canvas'])
        if not lock.acquire(blocking=False):        # as swap: left for a later look
            return None
        try:
            self.write(origin['canvas'], 'server.back.' + job, build, 'saved')
        except Exception as error:  # noqa: BLE001 - the canvas is gone or kept changing
            return getattr(error, 'code', None) == 'not_found'
        finally:
            lock.release()
        return True

    def announce(self, canvas, result, kind, operations):
        if self.committed is None or (isinstance(result, dict) and result.get('replayed')):
            return
        try:
            self.committed(canvas, result, kind, operations)
        except Exception:  # telling the pages is best effort; the change itself is stored
            pass



# Routes ---------------------------------------------------------------------------------------------------------
TICK_SECONDS = 1.0
UNREAD_LOOKS = 60    # a run that cannot be read for a minute is called missing
def first_kept(card):
    """A card's versions, the video it was put on the canvas with as its first when it has none of its own yet: a version made
    since would hide it for good."""
    return card.get('versions') or ([dict(id='v1', ref=card['ref'])] if card.get('ref') else [])


def went_on_from(row):
    """(version, ref) of the preview this job is the second pass of, on the card it was asked for; None for any other job."""
    spec = row.get('spec') or {}
    origin, source = (spec.get('metadata') or {}).get('canvas'), spec.get('refine_from')
    if not isinstance(origin, dict) or not isinstance(origin.get('second_pass_of'), str) or not isinstance(source, dict) or not isinstance(source.get('library'), str):
        return None
    return origin['second_pass_of'], 'work:' + source['library']


def material_of(document, cards, together=None):
    """{card: dict(mark=, shown={source card: [version, ref]})}: what a run of these cards is compiled from, which stays the same
    while it runs. Not the compiled request, which changes by itself: a task's name becomes its video's, words are put
    into English or written better. A card made in the same run (`together`, else `cards`) has nothing shown yet."""
    table, into, together, found = card_table(document), incoming_index(document), set(cards if together is None else together), {}
    for identity in cards:
        card, words, shown = table[identity], [], {}
        links = [link for link in into.get(identity, []) if link.get('enabled') is not False]
        for link in links:
            source = table.get(link['from']['card'])
            if source is None:
                continue
            if source['type'] in TEXT_CARDS:
                written = source['type'] == 'enhance' and not by_hand(source)
                words.append(enhance_source(document, source, into, table)[0] if written else source.get('text') or '')
                words += [skill['text'] for skill in enhance_skills(source, into, table)] if written else []
            if source['id'] not in together and current_ref(source):
                shown[source['id']] = [source.get('current'), current_ref(source)]
        words += [source.get('text') or '' for source in shared_cards(identity, into, table)]
        # What its own runs write among a plugin node's settings is not asked for.
        settings = {k: v for k, v in (card.get('settings') or {}).items() if k != 'enhance' and not (is_node(card) and k in RESULTS)}
        mark = json.dumps([settings, card.get('text'), words, links], sort_keys=True, ensure_ascii=False, default=str)
        found[identity] = dict(mark=text_mark(mark), shown=shown)
    return found


def made_from(canvas, requests):
    """{card: its material_of, with the revisions of the characters, scenes and props in it (cast)}, as this canvas's requests keep them."""
    found = {}
    for request in requests:
        metadata = request.get('metadata') or {}
        origin = metadata.get('canvas')
        if isinstance(origin, dict) and origin.get('canvas') == canvas and origin.get('made_from'):
            found[origin['card']] = dict(origin['made_from'], cast=metadata.get('cast_revisions') or {})
    return found


def other_material(one, two):
    """Whether two references a card showed are of different material. A task's own name becomes its video's or picture's
    once it is done, on the page a moment later than here: with one of those among them it is not told."""
    return one != two and not any(str(ref).startswith('job:') for ref in (one, two))


SHOWN_MOST = 5000   # the linked cards one run names, far more than a canvas has
RUN_STATUS = {'not_ready': 503, 'not_found': 404, 'busy': 409, 'locked': 409, 'idempotency_conflict': 409, 'invalid_request': 400, 'invalid_repeat': 400, 'invalid_scope': 400, 'invalid_cards': 400, 'invalid_job': 400}


def register(server=None):
    """Give the canvas routes their object views and add plan, run and cancel; call after canvas_routes.register.
    Does nothing when the canvas routes are off."""
    import asyncio
    if server is None:
        from . import host
        server = host.server()  # ComfyUI's server, or FreeVideo's own page service
    canvases = getattr(server, '_freevideo_canvas', None)
    if canvases is None or canvases.routes is None or getattr(canvases, 'runner', None) is not None:
        return getattr(canvases, 'runner', None)
    from . import host
    from .canvas_store import CanvasError, refs
    from .comfy_monitor import from_this_machine
    from .agent.access import carries_token

    def by_person(request):
        """Asked for on this computer, by the page and not by an assistant."""
        return from_this_machine(request) and not carries_token(request)

    def from_elsewhere(request):
        """Asked for by a person on another device of the network, not by an assistant."""
        return not from_this_machine(request) and not carries_token(request)
    log = logging.getLogger(__name__)
    folders = host.folders()  # ComfyUI's folder_paths, or the own page service's folders
    objects = Objects(lambda: getattr(server, '_freevideo_agent', None), folders.get_output_directory(),
                      folders.get_input_directory(), queue=lambda: getattr(server, '_freevideo_queue', None))
    try:
        from .canvas_script import shot_prompt
    except ImportError:
        shot_prompt = None
    runner = Runner(canvases.store, objects, publish=canvases.publish, committed=canvases.committed, shot_prompt=shot_prompt,
                    stale=lambda revision: CanvasError('stale_revision', 'The canvas changed since it was planned.',
                                                       revision=revision))
    canvases.resolve, canvases.runner = objects.views, runner
    canvases.cancel = runner.cancel   # a deleted canvas's jobs still being made
    canvases.of_film = runner.of_film
    routes, guarded, reply = canvas_prefix_routes(canvases)
    from .canvas_inputs import VersionInputs
    inputs = VersionInputs(canvases.store.path)
    runner.record_inputs = inputs.record
    runner.carry_inputs = inputs.carry
    runner.settle_inputs = inputs.settle
    runner.nodes = canvas_nodes.running

    def heard(canvas, message):
        # A change that names objects its pages were not sent yet (a file dropped on the canvas, a work brought in, a
        # version that points elsewhere, a card an undo brings back): their views follow the change at once, as
        # reopening the canvas would give them. A change names its new references in its operations; an undo, redo,
        # snapshot restore or a card or version taken back from the bin names what it brings back only in its patches
        # (which hold whole cards, so a move is not read there).
        # A run publishes its own views.
        kind, ops = message.get('kind'), message.get('ops')
        if message.get('type') != 'ops' or kind == 'run':
            return
        brings_back = kind in RESTORING or any(isinstance(op, dict) and op.get('op') in RESTORING_OPS for op in ops or ())
        refs = op_refs(message.get('patches') if brings_back else ops)
        if not refs and not brings_back:
            return

        async def send():
            if brings_back:
                try:
                    await asyncio.to_thread(runner.brought_back, message.get('patches'))
                except Exception:
                    log.warning('[FreeVideo] The runs of a card put back could not be followed', exc_info=True)
            if not refs:
                return
            try:
                views = await asyncio.to_thread(objects.views, refs)
            except Exception:
                log.warning('[FreeVideo] Canvas object views unavailable after a change', exc_info=True)
                return
            # A file that came while the others were being read: its page was told it is there before this.
            late = [ref for ref, view in views.items() if ref in landed and (view.get('state') == 'missing' or view.get('arriving'))]
            if late:
                views.update(await asyncio.to_thread(objects.views, late))
            if views:
                canvases.publish(canvas, dict(type='objects', views=views))
                try:
                    ended = await canvases.ended_since(views)
                except Exception:
                    log.warning('[FreeVideo] Canvas object views unavailable after a change', exc_info=True)
                    return
                if ended:
                    canvases.publish(canvas, dict(type='objects', views=ended))
        task = asyncio.get_running_loop().create_task(send())
        sending.add(task)
        task.add_done_callback(sending.discard)
    sending = set()  # kept until done, as the loop holds tasks only weakly
    canvases.listeners.append(heard)

    landed = collections.deque(maxlen=200)    # the files that came last

    def arrived(relative):
        # A canvas names a file it uploads before the file is here (comfy_upload `into`): the pages that show it had it
        # as missing until now.
        ref = 'input:' + relative
        landed.append(ref)
        tell(lambda named: ref == named)

    def moving(into):
        # Its sending began, or ended without the file: other pages say it is on its way, or that it is not here.
        tell(lambda named: named.startswith('input:freevideo/%s/' % into))

    telling = asyncio.Lock()

    def tell(which):
        def showing():
            shown, found = [], set()
            for canvas in list(canvases.sockets):
                try:
                    named = [ref for ref in refs(canvases.store.get(canvas)['document']) if which(ref)]
                    if named:
                        shown.append(canvas)
                        found.update(named)
                except CanvasError:
                    pass
            return shown, objects.views(sorted(found)) if shown else {}

        async def send():
            # One after another, as they happened: "on its way" is never the last word on a file that came.
            async with telling:
                try:
                    shown, views = await asyncio.to_thread(showing)
                except Exception:
                    log.warning('[FreeVideo] Canvas object views unavailable after an upload', exc_info=True)
                    return
                for canvas in shown:
                    canvases.publish(canvas, dict(type='objects', views=views))
        task = asyncio.get_running_loop().create_task(send())
        sending.add(task)
        task.add_done_callback(sending.discard)
    server._freevideo_upload_arrived = (*getattr(server, '_freevideo_upload_arrived', ()), arrived)
    server._freevideo_upload_moving = (*getattr(server, '_freevideo_upload_moving', ()), moving)

    def failed(error):
        return reply(dict(error=error.code, message=str(error), **error.fields), RUN_STATUS.get(error.code, 400))

    def cards_scope(body):
        return body.get('cards'), body.get('scope', 'card')

    def shown_there(request, name):
        """Another device sees the input folder as /view shows it there (request_paths.own_input), and what a canvas
        uses; FileNotFoundError for any other file."""
        from .comfy_monitor import from_this_machine
        if not (from_this_machine(request) or request_paths.own_input(name) or canvases.store.uses('input:%s' % name)):
            raise FileNotFoundError(name)

    posters = asyncio.Semaphore(2)

    @routes.get(PREFIX + '/inputs/poster')
    @guarded(False)
    async def input_poster(request, body):
        from aiohttp import web
        name = request.query.get('name')
        try:
            await asyncio.to_thread(shown_there, request, name)
            large, last = request.query.get('edge') == str(PICTURE_LARGE), request.query.get('at') == 'last'
            tag = await asyncio.to_thread(objects.input_poster_tag, name, large, last)
            headers = {'Cache-Control': 'private, no-cache', 'ETag': tag}
            if request.headers.get('If-None-Match') == tag:
                return web.Response(status=304, headers=headers)
            async with posters:
                data = await asyncio.to_thread(objects.input_poster, name, large, last)
        except Exception:
            # Not an input video or picture, gone, or unreadable: the card shows the video itself.
            return web.Response(status=404, text='Poster unavailable', headers={'Cache-Control': 'no-store'})
        return web.Response(body=data, content_type='image/webp' if data[:4] == b'RIFF' else 'image/jpeg', headers=headers)

    @routes.get(PREFIX + '/inputs/shape')
    @guarded(False)
    async def input_shape(request, body):
        from aiohttp import web
        name = request.query.get('name')
        try:
            await asyncio.to_thread(shown_there, request, name)
            async with posters:
                return web.json_response(await asyncio.to_thread(objects.input_shape, name))
        except Exception:
            return web.Response(status=404, text='Size unavailable', headers={'Cache-Control': 'no-store'})

    sounds = asyncio.Semaphore(1)  # its own, so a long recording being read does not hold up the pictures

    @routes.get(PREFIX + '/inputs/sound')
    @guarded(False)
    async def input_sound(request, body):
        from aiohttp import web
        name = request.query.get('name')
        try:
            await asyncio.to_thread(shown_there, request, name)
            tag = await asyncio.to_thread(objects.input_poster_tag, name)
            headers = {'Cache-Control': 'private, no-cache', 'ETag': tag}
            if request.headers.get('If-None-Match') == tag:
                return web.Response(status=304, headers=headers)
            async with sounds:
                value = await asyncio.to_thread(objects.input_sound, name)
        except Exception:
            # Not an input sound, gone, or unreadable: the card keeps its mark.
            return web.Response(status=404, text='Sound unavailable', headers={'Cache-Control': 'no-store'})
        return web.json_response(value, headers=headers)

    @routes.post(PREFIX + '/canvases/{id}/plan')
    @guarded(True)
    async def plan(request, body):
        cards, scope = cards_scope(body)
        try:
            return reply(await asyncio.to_thread(runner.plan, request.match_info['id'], cards, scope,
                                                 repeat=body.get('repeat'), here=by_person(request), away=from_elsewhere(request), without_words=body.get('without_words'), words=body.get('words'),
                                                 arriving=body.get('arriving'), shown=True, levels=body.get('levels'), seeds=body.get('seeds'), must=body.get('level_must')))
        except RunError as error:
            return failed(error)

    @routes.get(PREFIX + '/canvases/{id}/inputs')
    @guarded(False)
    async def version_inputs(request, body):
        """What the cards' current versions were made from (canvas_inputs), for "Upstream changed"."""
        def read():
            canvas = request.match_info['id']
            # Before the document: a record written after it was read is not taken for one of a version gone.
            at = inputs.clock()
            return dict(inputs=inputs.read(canvas, canvases.store.get(canvas)['document'], before=at))
        return reply(await asyncio.to_thread(read))

    # Exports planned and not yet sent: token -> (canvas, entries, manifest, name, until). An export is planned with the
    # cards (POST, the confirmation's counts) and sent by its token (GET, which the browser's own download takes).
    exports = {}
    EXPORT_KEEP_S, EXPORTS_KEPT = 600, 32

    @routes.post(PREFIX + '/canvases/{id}/export')
    @guarded(True)
    async def export_plan(request, body):
        """Plan an export (canvas_export): {items?: [{card, version?}], name?} -> {token, files, skipped, bytes, most};
        without items, every card's current version."""
        import secrets
        import time
        from . import canvas_export
        canvas = request.match_info['id']

        def prepare():
            found = canvases.store.get(canvas)
            document = found['document']
            try:
                nodes = runner.node_table()
            except RunError:    # the plugins are still loading: told from the cards alone
                nodes = None
            refs = canvas_export.asked_refs(document, body.get('items'), nodes)
            roots = {'output': objects.output_root, 'input': objects.input_root}
            entries, skipped = canvas_export.plan(document, body.get('items'), objects.views(refs), roots, nodes)
            carried = canvas_export.with_settings(entries, objects.output_root)
            title = (document.get('title') or found.get('title') or '').strip() or None
            return entries, skipped, canvas_export.manifest(canvas, title, entries, skipped, document), title, carried
        try:
            entries, skipped, info, title, carried = await asyncio.to_thread(prepare)
        except canvas_export.ExportError as error:
            return reply(dict(error=error.code, message=str(error)), 400)
        now = time.monotonic()
        for token in [t for t, kept in exports.items() if kept[4] < now]:
            exports.pop(token, None)
        while len(exports) >= EXPORTS_KEPT:
            exports.pop(next(iter(exports)))
        token = secrets.token_urlsafe(18)
        name = body.get('name') if isinstance(body.get('name'), str) else None
        if entries:
            exports[token] = (canvas, entries, info, canvas_export.zip_name(name, title), now + EXPORT_KEEP_S)
        return reply(dict(token=token if entries else None,
                          files=[dict(card=e['card'], version=e['version'], file=e['file'], bytes=e['bytes']) for e in entries],
                          skipped=skipped, bytes=sum(e['bytes'] for e in entries), **carried))

    @routes.get(PREFIX + '/canvases/{id}/export/{token}')
    @guarded(False)
    async def export_send(request, body):
        """The planned export as one .zip, written while it is sent; refused when it is gone or not this canvas's.
        ?settings=1: each saved video carries what it was made with (canvas_export.with_settings)."""
        import time
        from aiohttp import web
        from urllib.parse import quote
        from . import canvas_export
        kept = exports.get(request.match_info['token'])
        if kept is None or kept[0] != request.match_info['id'] or kept[4] < time.monotonic():
            return reply(dict(error='not_found', message='This export is no longer here; plan it again.'), 404)
        _, entries, info, name, _ = kept
        # The recipe written into each picture and video, when the confirmation asked for it (internal, plugins growth
        # A: only while plugins are on; canvas_recipe). Built from the canvas as it is now.
        from . import plugin_routes
        if request.query.get('recipe') == '1' and plugin_routes.enabled():
            from . import canvas_recipe, plugin_host, plugin_registry

            def built():
                try:
                    made_with = plugin_registry.current_product_version()
                except Exception:  # noqa: BLE001 - a build without a product version still writes its recipe
                    made_with = None
                document = canvases.store.get(request.match_info['id'])['document']
                return canvas_recipe.encode(canvas_recipe.build(document, plugin_host.listing(), made_with))
            try:
                info = dict(info, recipe=await asyncio.to_thread(built))
            except canvas_recipe.RecipeError:
                pass
        response = web.StreamResponse(headers={'Content-Type': 'application/zip', 'Cache-Control': 'no-store',
                                               'Content-Disposition': "attachment; filename*=UTF-8''" + quote(name)})
        await response.prepare(request)
        queue = asyncio.Queue(maxsize=4)
        stop = canvas_export.stream(entries, info, asyncio.get_running_loop(), queue, settings=request.query.get('settings') == '1')
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                if isinstance(item, Exception):
                    # Headers are gone: the download ends short and the browser says it failed.
                    log.warning('[FreeVideo] Canvas export failed while sending', exc_info=item)
                    if request.transport is not None:
                        request.transport.close()
                    return response
                await response.write(item)
            await response.write_eof()
        finally:
            stop.set()
        return response

    canvas_sent.routes(routes, PREFIX, guarded, reply, failed, canvas_sent.Parts(runner))

    @routes.post(PREFIX + '/canvases/{id}/run')
    @guarded(True)
    async def run(request, body):
        cards, scope = cards_scope(body)
        key, base = body.get('key'), body.get('base_revision')
        if not isinstance(key, str) or not key or len(key) > 120:
            raise CanvasError('invalid', 'An idempotency key is needed.', path='/key')
        if base is not None and (isinstance(base, bool) or not isinstance(base, int)):
            raise CanvasError('invalid', 'The revision the run was planned on.', path='/base_revision')
        shows = body.get('shows')
        if shows is not None and not (isinstance(shows, dict) and len(shows) <= SHOWN_MOST and all(isinstance(ref, str) for ref in shows.values())):
            raise CanvasError('invalid', 'What each linked card shows: {card: its reference}.', path='/shows')
        try:
            here, canvas = by_person(request), request.match_info['id']
            answer = await asyncio.to_thread(runner.run, canvas, cards, scope, key, base_revision=base,
                                             by=canvases.author(request), repeat=body.get('repeat'), shows=shows, here=here, away=from_elsewhere(request),
                                             without_words=body.get('without_words'), words=body.get('words'), levels=body.get('levels'), seeds=body.get('seeds'), must=body.get('level_must'),
                                             second_pass=body.get('second_pass') is True)
            if here:
                await asyncio.to_thread(runner.person_ran, canvas, answer.get('runs') or [])
            return reply(answer)
        except RunError as error:
            return failed(error)

    @routes.post(PREFIX + '/canvases/showcase')
    @guarded(True)
    async def showcase(request, body):
        """The canvas of the works already saved, made once (a page with no canvas opens it)."""
        try:
            found = await asyncio.to_thread(canvases.store.get, SHOWCASE)
            if found.get('deleted_at') is not None:
                # A page with no canvas asks for it: one the person deleted comes back rather than a deleted one opening.
                await asyncio.to_thread(canvases.store.recover, SHOWCASE)
            return reply(dict(id=SHOWCASE, revision=found['revision'], created=False))
        except CanvasError as error:
            if error.code != 'not_found':
                raise
        document = await asyncio.to_thread(showcase_document, objects.output_root)
        try:
            # No stored title: the page shows "My works" in its own language for this canvas.
            made = await asyncio.to_thread(canvases.store.create, identity=SHOWCASE, title=None, document=document)
        except CanvasError as error:
            if error.code != 'invalid' or error.path != '/id':  # only "this id is taken": another page made it meanwhile
                raise
            found = await asyncio.to_thread(canvases.store.get, SHOWCASE)
            return reply(dict(id=SHOWCASE, revision=found['revision'], created=False))
        return reply(dict(id=SHOWCASE, revision=made['revision'], created=True, cards=len(document['cards'])), 201)

    @routes.get(PREFIX + '/jobs/{id}')
    @guarded(False)
    async def job_state(request, body=None):
        """Whether the job a card waits for (a prompt enhance card's rewrite) is still at work."""
        ref = 'job:' + request.match_info['id']
        try:
            parse(ref)
        except ObjectError:
            raise CanvasError('not_found', 'No such job.') from None
        view = (await asyncio.to_thread(objects.views, [ref]))[ref]
        if view.get('state') == 'missing':
            raise CanvasError('not_found', 'No such job.')
        return reply(dict(state=view.get('state')))

    @routes.post(PREFIX + '/jobs/{id}/cancel')
    @guarded(True)
    async def cancel(request, body):
        try:
            return reply(await asyncio.to_thread(runner.cancel, request.match_info['id'], batch=(body or {}).get('batch') is True))
        except RunError as error:
            return failed(error)
        except KeyError:
            raise CanvasError('not_found', 'No such job.') from None

    async def follow():
        recovered = None    # the Jobs.takeovers the earlier jobs were last looked for at
        resumed = False     # whether the joins that were not over when FreeVideo ended go on
        while True:
            # Read before the look: a job store taken over during it is looked through again.
            takeovers = getattr(runner.jobs, 'takeovers', 0) if runner.jobs is not None else None
            if recovered != takeovers:
                try:
                    await asyncio.to_thread(runner.recover)
                    recovered = takeovers
                except Exception:   # tried again before the next look; what was started since is followed meanwhile
                    log.warning('[FreeVideo] The earlier jobs of the canvases could not be read', exc_info=True)
            # Once this process has the jobs: until then the videos a join waits for look as if they were gone, and the
            # process that has them makes the join itself.
            if not resumed and runner.jobs is not None and recovered == takeovers and getattr(runner.jobs, 'owned', True):
                resumed = True
                try:
                    from .canvas_ops import shared
                    await asyncio.to_thread(shared(canvases).joins.resume)
                except Exception:
                    log.warning('[FreeVideo] The joins under way before the restart could not go on', exc_info=True)
            await asyncio.sleep(TICK_SECONDS)
            try:
                await asyncio.to_thread(runner.tick)
            except Exception:
                log.warning('[FreeVideo] Canvas progress could not be read', exc_info=True)

    # On the loop the host serves on (host.background): FreeVideo's own page service makes that loop only when it starts,
    # after this registers, so a loop taken here would be one that never runs and no job's state would reach the canvas.
    host.background(server, follow, done=lambda task: setattr(runner, 'follower', task))
    return runner


PREFIX = '/freevideo/canvas/v1'


def canvas_prefix_routes(canvases):
    """The canvas routes' own table, guard and reply, so these routes answer exactly as theirs do."""
    return canvases.routes, canvases.guarded, canvases.reply


# The first canvas -------------------------------------------------------------------------------------------------
SHOWCASE = 'showcase'
SHOWCASE_LIMIT = 240
SHOWCASE_WIDTH = 1800      # a row's most: a 1280 px window shows 1824 at half size, the smallest the opening view goes
SHOWCASE_GAP = 48          # between neighbours and between rows, as "tidy" leaves (arrange.ts GAP)


SIZE_STEP, SIZE_LEAST, SIZE_MOST = 32, 256, LONGEST_SIDE
SHAPE_SLACK = 0.02   # within 2 % of the work's shape counts as its shape
AREA_SAME = 0.01     # areas within 1 % of the work's are as near as each other


def request_size(width, height):
    """The nearest size a generate request takes (each side a multiple of 32 from 256 to SIZE_MOST) to a work's own (the
    rule, the generation panel's too): among those within 2 % of its shape, the one closest in area, areas within 1 %
    counting as equally close, then the one closest in shape by tenths of a percent, then the smaller (lighter) one;
    with none that close, the one closest in shape. A saved work can be another size (an imported or trimmed video, an
    upscaled one), and a card set to it could never run. Both sides together, so the picture keeps its shape: 320x180
    is 448x256, not 320x256."""
    # A size a request takes stays as it is: from about 6000 pixels a side the next lighter one can lie within the 1 %.
    if all(SIZE_LEAST <= side <= SIZE_MOST and side % SIZE_STEP == 0 for side in (width, height)):
        return int(width), int(height)
    ratio, area, best = width / height, width * height, None
    for w in range(SIZE_LEAST, SIZE_MOST + 1, SIZE_STEP):
        near = round(w / ratio / SIZE_STEP) * SIZE_STEP
        for h in sorted({near - SIZE_STEP, near, near + SIZE_STEP, min(SIZE_MOST, max(SIZE_LEAST, near))}):
            if not SIZE_LEAST <= h <= SIZE_MOST:
                continue
            off, apart = abs(w / h / ratio - 1), abs(w * h - area)
            key = ((0, 0 if apart <= AREA_SAME * area else apart, math.floor(off * 1000), w * h) if off <= SHAPE_SLACK
                   else (1, off, apart, w * h))
            if best is None or key < best[0]:
                best = (key, w, h)
    return best[1], best[2]


def library_rows(output_root, limit=SHOWCASE_LIMIT, *, lister=None):
    """Saved videos, newest first, at most `limit` (the library lists 48 at a time)."""
    if lister is None:
        from .comfy_library import list_videos as lister
    list_videos = lister
    rows, before = [], None
    while len(rows) < limit:
        page = list_videos(output_root, before=before, limit=48)
        items = page.get('items', []) if isinstance(page, dict) else page
        rows.extend(items)
        before = page.get('next') if isinstance(page, dict) else None
        if not before or not items:
            break
    return rows[:limit]


def showcase_document(output_root, *, rows=None, prompt=None):
    """A canvas made from the works already saved: works with the same prompt are versions of one shot card (the newest
    current), cards newest first in rows; each card's settings repeat its newest work's prompt, size and length, so
    running it again makes another take. Nothing is copied: versions name the saved works."""
    if rows is None:
        rows = library_rows(output_root)
    from .comfy_library import one_video, typed_prompt
    if prompt is None:
        from .comfy_library import prompt_text

        def prompt(identity):
            try:
                with one_video():
                    return prompt_text(output_root, identity)
            except (OSError, ValueError, UnicodeDecodeError):
                return None
    groups = {}
    for row in rows:
        identity = row.get('id')
        if not isinstance(identity, str) or not WORK_ID.match(identity):
            continue
        text = ' '.join(str(prompt(identity) or '').split())
        groups.setdefault(text or identity, []).append(row)  # a work with no prompt is a card of its own
    cards = []
    for number, (text, works) in enumerate(groups.items()):
        works = list(reversed(works))  # oldest first, so the newest is the last version
        newest = works[-1]
        geometry = newest.get('geometry') or {}
        settings = {'prompt': text if WORK_ID.match(text) is None else '', 'quality': 'light', 'pass': 'on'}
        sides = [geometry.get(key) for key in ('width', 'height')]
        if all(isinstance(side, (int, float)) and not isinstance(side, bool) and side > 0 for side in sides):
            settings['width'], settings['height'] = request_size(*sides)
        if isinstance(geometry.get('seconds'), (int, float)):
            settings['seconds'] = round(max(1.625, float(geometry['seconds'])), 3)
        versions = [dict(id='v%d' % (index + 1), ref='work:' + work['id']) for index, work in enumerate(works)]
        # No made-up title: the page names a card from its prompt, or in its own language when there is none.
        # Each card its own place in the stacking order, as a card the page adds has (it puts a new one above them all).
        # A prompt with its "@names" written out is titled by what was typed; the card still runs the text as sent.
        with one_video():
            typed = typed_prompt(output_root, newest['id'], settings['prompt'])
        card = dict(id='s%04d' % number, type='shot', title=title_of(typed or settings['prompt'], '') or None, z=number,
                    rect=dict(x=0, y=0, **card_size(dict(type='shot', settings=settings))),
                    settings=settings, versions=versions, current=versions[-1]['id'])
        cards.append(card)
    # Rows by total width, whatever the frames: each card the gap after the one before it, the next row the gap under
    # the tallest of this one, so no two touch and no row is wider than the opening view shows.
    x = y = tall = 0
    for card in cards:
        rect = card['rect']
        if x and x + rect['w'] > SHOWCASE_WIDTH:
            x, y, tall = 0, y + tall + SHOWCASE_GAP, 0
        rect.update(x=x, y=y)
        x, tall = x + rect['w'] + SHOWCASE_GAP, max(tall, rect['h'])
    return dict(cards=cards, links=[], segments=[])

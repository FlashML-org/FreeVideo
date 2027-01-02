"""The canvas and the rest of FreeVideo: where a creation sits on a canvas, a sequence opened in Edit, and a short
drama from Autopilot opened as a canvas sequence.

Nothing here owns data of its own. Canvases stay in canvas_store (read here, and changed only through its operations
by 'server'), edits stay in the editor's project files (written through agent/projects.py, the same save and checks
the Edit view uses) and productions stay in the Agent's production files (only read). So a canvas never hides an old
creation, and going back to an older FreeVideo leaves every file it reads as it was.

- locate(ref): every card, on every canvas, whose versions or own object name a creation (work:, image:, cast:, ...).
- A sequence's "Open this sequence in Edit": each shot card's current version, in the sequence's order, appended to a
  new edit; each picture clip keeps the card it came from in its `ref` (a field the editor already keeps). The edit is
  named as edit_names.edit_name names one from a canvas: "{canvas} · {group}" for a group sent whole, the canvas's
  name for cards, the first card title when the canvas has none, '' (the edit says "Untitled edit") when nothing has.
- A production's canvas: one sequence, one shot card per screenplay shot in order, each saved take a version, the
  chosen take current; continuing shots linked by 'continue', shots opened from the previous shot's last frame by
  'first'. Reshooting and making a shot a new cut stay the production's own actions (production.py); this only
  mirrors what the production holds.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import logging
from pathlib import Path
import re
import threading

from . import canvas_cast, canvas_materials, canvas_origin, request_paths, video_colour
from .agent import drama
from .canvas_store import is_node, running_jobs
from .agent.jobs import JobError
from .edit_names import edit_name

log = logging.getLogger(__name__)

PREFIX = '/freevideo/canvas/v1'
# Shot cards as the canvas lays them out: each at the size the page draws it (canvas_box), 24 apart when placed
# automatically (key screens, section 0).
from .canvas_box import card_box, card_size  # noqa: E402 (beside the sizes it replaces)
GAP = 24
ORIGIN_X, ORIGIN_Y = 80, 120
DRAMA_PREFIX = 'drama-'
DRAMA_SEGMENT = 'film'
EDIT_CHUNK = 64          # operations per project change (agent/schema.py)
WATCH_SECONDS = 2.0      # how often an open production canvas looks for a change in its production
SYNC_TRIES = 3           # a production change worked out again on a canvas that changed meanwhile
MAX_TITLE = 120
SKIP_REASONS = ('no_version', 'not_saved', 'missing', 'not_video')


def _versions(card):
    return card.get('versions') or []


def current_version(card):
    """The version a card passes on: its current one, else its newest."""
    versions = _versions(card)
    return next((v for v in versions if v['id'] == card.get('current')), versions[-1] if versions else None)


def _cards(document):
    cards = document.get('cards') or {}
    return list(cards.values()) if isinstance(cards, dict) else list(cards)


def _links(document):
    links = document.get('links') or {}
    return list(links.values()) if isinstance(links, dict) else list(links)


# Where a creation sits ---------------------------------------------------------------------------------------------
def places_in(document):
    """{ref: [(card id, card title, version id or None, current)]} for the cards of one document (removed ones left out)."""
    found = {}
    for card in _cards(document):
        current = card.get('current')
        for version in _versions(card):
            if version.get('ref'):
                found.setdefault(version['ref'], []).append((card['id'], card.get('title'), version['id'], version['id'] == current))
        if card.get('ref'):
            found.setdefault(card['ref'], []).append((card['id'], card.get('title'), None, True))
        for job in running_jobs(card):
            found.setdefault('job:' + job, []).append((card['id'], card.get('title'), None, True))
    return found


# A picture edited in the picture editor is a version whose id the page starts with an e (app/src/grow/tools.tsx); one put on
# a card is v1 or u1. In these folders of the input folder are pictures made here, a job's own copies and the characters'.
EDITED_VERSION = re.compile(r'e[0-9a-z]{1,8}$')
MADE_HERE = ('freevideo-image/', 'freevideo-image-ref/', 'freevideo-draft/', 'freevideo/agent/')


def own_picture(ref):
    from .canvas_objects import INPUT_KINDS, INPUT_PATH
    kind, _, relative = ref.partition(':')
    return (kind == 'input' and bool(INPUT_PATH.match(relative)) and not relative.startswith(MADE_HERE)
            and INPUT_KINDS.get(relative.rpartition('.')[2].lower()) == 'image')


class Places:
    """locate() over every canvas, with each canvas's index kept until its revision changes."""

    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.kept = {}   # canvas id -> (revision, {ref: [...]})

    def indexes(self):
        """[(canvas row, {ref: [...]})] of every canvas that can be read."""
        rows, found_all = self.store.list(), []
        with self.lock:
            for gone in set(self.kept) - {row['id'] for row in rows}:
                del self.kept[gone]
            for row in rows:
                kept = self.kept.get(row['id'])
                if kept is None or kept[0] != row['revision']:
                    try:
                        found = self.store.get(row['id'])
                    except Exception:  # noqa: BLE001 - a canvas removed meanwhile or unreadable hides only itself
                        log.warning('[FreeVideo] A canvas could not be read for locate', exc_info=True)
                        continue
                    kept = self.kept[row['id']] = (found['revision'], places_in(found['document']))
                found_all.append((row, kept[1]))
        return found_all

    def pictures(self):
        """{ref: title} of the pictures the person put on the canvases themselves: not those made or edited here, nor a
        character's. The title is its card's, on the canvas changed last."""
        titles = {}
        for _, index in sorted(self.indexes(), key=lambda found: -(found[0].get('updated_at') or 0)):
            for ref, cards in index.items():
                if own_picture(ref):
                    for _, title, version, _ in cards:
                        if not (version and EDITED_VERSION.match(version)):
                            titles[ref] = titles.get(ref) or title or ''
        return titles

    def find(self, ref):
        places = []
        for row, index in self.indexes():
            for card, title, version, current in index.get(ref, ()):
                places.append(dict(canvas=row['id'], canvas_title=row.get('title'), card=card, card_title=title,
                                   version=version, current=current, updated_at=row.get('updated_at')))
        # A card whose current version is this creation first, then the canvas changed last.
        places.sort(key=lambda p: (not p['current'], -(p['updated_at'] or 0)))
        for place in places:
            place.pop('updated_at')
        return places


# A sequence opened in Edit -----------------------------------------------------------------------------------------
def segment_rows(document, segment, views, by_place=False, right_to_left=False):
    """([{card, version, work}], [{card, reason}]) for the cards of `segment`, in its order, or with `by_place` in their
    order on the canvas (top to bottom, then left to right: a group as the page draws it; with `right_to_left`, then right to
    left: a group on a page that reads that way).

    `views` maps the job refs among the current versions to their object views: a finished job names its work."""
    found = next((s for s in document.get('segments') or () if s['id'] == segment), None)
    if found is None:
        return None, None
    cards = {card['id']: card for card in _cards(document)}
    order = list(found['cards'])
    if by_place:
        along = -1 if right_to_left else 1
        at = lambda identity: (cards[identity]['rect']['y'], along * cards[identity]['rect']['x']) if identity in cards else (0, 0)
        order.sort(key=at)
    rows, skipped = [], []
    for identity in order:
        card = cards.get(identity)
        if card is None:
            continue
        row, skip = shot_row(card, views)
        if row is None:
            skipped.append(skip)
        else:
            rows.append(row)
    return rows, skipped


def card_rows(document, identity, views):
    """segment_rows for one card (a selected card's Send to edit); (None, None) when the canvas has no such card."""
    card = next((c for c in _cards(document) if c['id'] == identity), None)
    if card is None:
        return None, None
    # Asked for by itself, the video a plugin's node made goes in too; in a sequence it is left out, or the shot it was
    # made from would be in the edit twice.
    row, skip = shot_row(dict(card, type='shot') if is_node(card) else card, views)
    return ([row], []) if row is not None else ([], [skip])


def saved_ref(ref, views):
    """The saved object a version shows: a finished job's work (from its view), else the reference itself."""
    if isinstance(ref, str) and ref.startswith('job:'):
        view = views.get(ref) or {}
        work = view.get('work') if view.get('state') == 'done' else None
        return work if isinstance(work, str) and work.startswith('work:') else None
    return ref


def shot_row(card, views):
    """({card, version, work}, None) for a shot card whose current version is a saved video, else (None, {card, reason})."""
    identity = card['id']
    if card['type'] != 'shot':
        return None, dict(card=identity, reason='not_video')
    version = current_version(card)
    if version is None or not version.get('ref'):
        return None, dict(card=identity, reason='no_version')
    ref = saved_ref(version['ref'], views)
    if not ref or not ref.startswith('work:'):
        return None, dict(card=identity, reason='not_saved')
    return dict(card=identity, version=version['id'], work=ref), None


def edit_key(canvas, segment, key, *order):
    """The project receipt for one press of the button: the same key gives the same edit. `order`: the cards in the
    order they go in, when it is the canvas's (a group): the same key with the cards moved since is a new edit in
    their new order, never the edit of the old one."""
    digest = hashlib.sha256('\n'.join((canvas, segment, key, *order)).encode()).hexdigest()[:32]
    return 'canvas-edit:' + digest


def open_in_edit(projects, canvas, title, rows, skipped, key, sources):
    """Create the edit for `rows` (or find it again by `key`) and return {project, created, clips, skipped}.

    `sources(keys)` is comfy_editor.sources bound to the output folder: a creation whose file is gone is left out
    and named, never inserted as a placeholder. The same key gives the same edit: a repeated press, a lost answer or a
    restart between the steps finishes what the first press began (the clips not yet added, the cards not yet noted)
    and adds nothing twice."""
    rows, skipped = list(rows), list(skipped)
    info = sources([row['work'] for row in rows]) if rows else {}
    usable = []
    for row in rows:
        media = info.get(row['work']) or {}
        if media.get('missing', True) or not media.get('frames'):
            skipped.append(dict(card=row['card'], reason='missing'))
        else:
            usable.append(row)
    if not usable:
        return dict(project=None, created=False, clips=[], skipped=skipped)
    first = info[usable[0]['work']]
    # Named by the caller (edit_name, which keeps it to MAX_TITLE letters and an ellipsis); '' leaves it to the editor
    # to say it has no name.
    name = (title or '').strip()
    try:
        identity = projects.create(dict(project=dict(name=name, width=first['width'], height=first['height'])),
                                   ref=edit_key(canvas, *key))['project']['id']
    except Exception as error:  # noqa: BLE001 - only the replay of this same create is taken
        # The same key after a restart: the editor's own create receipt finds the edit it made, which has clips by
        # now (it changed since it was created), and answers with it.
        if getattr(error, 'code', None) != 'project_changed' or not isinstance(getattr(error, 'project', None), dict):
            raise
        identity = error.project['id']
    # A replayed create answers with the project as it was made; what it holds now is read again.
    project = projects.get(identity)['project']
    clips = _picture(project)
    created = not clips
    # The clips already there are the first cards' (an earlier press stopped part way); the rest are appended. An edit
    # someone changed since is left as it is.
    if all(_source_key(clip) == row['work'] for clip, row in zip(clips, usable)) and len(clips) <= len(usable):
        rest = usable[len(clips):]
        for start in range(0, len(rest), EDIT_CHUNK):
            operations = [dict(op='insert', source=row['work']) for row in rest[start:start + EDIT_CHUNK]]
            project = projects.operations(project['id'], dict(revision=project['revision'], operations=operations))['project']
        clips = _picture(project)
        marks = [dict(op='set_ref', clip_ids=[clip['id']], ref=row['card'])
                 for clip, row in zip(clips, usable) if clip.get('ref') != row['card']]
        for start in range(0, len(marks), EDIT_CHUNK):
            project = projects.operations(project['id'], dict(revision=project['revision'],
                                                              operations=marks[start:start + EDIT_CHUNK]))['project']
    by_card = {clip.get('ref'): clip for clip in _picture(project) if clip.get('ref')}
    done = [dict(row, clip=by_card[row['card']]['id']) for row in usable if row['card'] in by_card]
    return dict(project=project['id'], created=created, clips=done, skipped=skipped)


# A frame of a card's video kept as a picture -------------------------------------------------------------------
# Only the video the card shows now is read, found from the canvas's own document: the request names a card, never a
# file. The picture goes where the image editor keeps the pictures made here (editor_export.store_picture).
FRAME_VIDEO = ('.mp4', '.mov', '.webm', '.mkv', '.m4v')
MAX_AT = 24 * 3600.0


def shown_ref(card):
    """The object a card shows: its current version's, else its own (a creation or a file placed on the canvas)."""
    version = current_version(card)
    return version.get('ref') if version else card.get('ref')


def video_file(ref, output_root, input_root):
    """The video file of a saved creation, an Edit import or a video in the input folder; None for anything else.
    FileNotFoundError when the file is gone, a link, or outside its folder."""
    from .canvas_objects import ObjectError, parse
    try:
        kind, identity = parse(ref)
    except ObjectError:
        return None
    if kind in ('work', 'import'):
        from .comfy_editor import media_path
        try:
            path = media_path(output_root, ref)
        except (OSError, ValueError, KeyError) as error:
            raise FileNotFoundError(ref) from error
        if path.suffix.lower() not in FRAME_VIDEO:
            return None
    elif kind == 'input':
        if not identity.lower().endswith(FRAME_VIDEO):
            return None
        root = Path(input_root).resolve()
        path = Path(input_root) / identity
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise FileNotFoundError(ref)
    else:
        return None
    if not path.is_file():
        raise FileNotFoundError(ref)
    return path


def read_frame(path, at=None):
    """(RGB pixels, frame number from 1) of the frame shown at `at` seconds (the last one at or before it; the first
    when `at` comes before every frame), or of the last frame when `at` is None. The container's rotation is applied."""
    import av
    from .editor_frames import display_frame
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        rate = float(stream.average_rate or stream.guessed_rate or 24)
        end = container.duration / av.time_base if container.duration else None
        target = end if at is None else at
        start = max(0.0, (target if target is not None else 0.0) - 2.0)
        if start > 0:
            try:
                container.seek(int(start / stream.time_base), stream=stream, backward=True)
            except av.FFmpegError:
                container.seek(0)
        chosen, shown = None, 0.0
        for frame in video_colour.frames(container, stream):
            if frame.pts is None:
                continue
            seconds = float(frame.pts * frame.time_base)
            if chosen is not None and target is not None and at is not None and seconds > target + 1e-6:
                break
            chosen, shown = frame, seconds
        if chosen is None:
            raise FileNotFoundError(str(path))
        pixels = video_colour.rgb(display_frame(chosen, stream.sample_aspect_ratio)).to_ndarray()
    return pixels, int(round(shown * rate)) + 1


def _source_key(clip):
    source = clip.get('source') or {}
    return '%s:%s' % (source.get('kind'), source.get('id'))


def _picture(project):
    tracks = project.get('tracks') or []
    return sorted(tracks[0]['clips'], key=lambda c: c['start']) if tracks else []


# A production as a canvas ------------------------------------------------------------------------------------------
def drama_canvas_id(production):
    return DRAMA_PREFIX + production


def _shot_card_id(row):
    return 's%d' % row['index']


def _take_version(take):
    return 't%d' % take['take']


def _screenplay(view, shot_id):
    return next((s for s in (view.get('screenplay') or {}).get('shots') or () if s.get('id') == shot_id), {})


def _shot_title(source):
    return drama.words(source)[:MAX_TITLE] or None


def _being_filmed(take):
    return bool(take.get('task')) and take.get('state') in ('queued', 'running') and not take.get('stale')


def _drama_versions(row):
    """The shot's takes as versions: the saved ones by their work, and by their job the ones being filmed and the last one
    when it failed, so the card shows its progress, its Stop and its failure as any other card does. A stopped take is
    not a version, and a take the film made by itself that failed is one only while the shot has nothing to show."""
    takes = row.get('takes') or ()
    saved = any(t.get('library_id') for t in takes)
    versions = []
    for take in takes:
        failed = take is takes[-1] and take.get('state') == 'failed' and not take.get('stale') and take.get('task') \
            and (take.get('by') == 'user' or not saved)
        if take.get('library_id'):
            versions.append(dict(id=_take_version(take), ref='work:' + take['library_id']))
        elif failed or _being_filmed(take):
            versions.append(dict(id=_take_version(take), ref='job:' + take['task']))
    return versions


def _shown(row, versions, chosen):
    """The version a shot's card shows when nobody has picked one: the film's own take, else what is being filmed, else the
    newest."""
    usable = {_take_version(t) for t in row.get('takes') or () if not t.get('stale')}
    return chosen or next((v['id'] for v in reversed(versions) if v['id'] in usable), None) \
        or (versions[-1]['id'] if versions else None)


def _drama_link(view, row):
    """The link into a shot from the shot before it: 'continue', 'first' (a new cut from its last frame) or None."""
    if row['index'] <= 1:
        return None
    use = 'continue' if row.get('continues') else 'first' if row.get('opens_from') else None
    if use is None:
        return None
    before = 's%d' % (row['index'] - 1)
    return dict(id='drama-%d-%s' % (row['index'], use), use=use, order=0,
                **{'from': dict(card=before, port='out')}, to=dict(card=_shot_card_id(row), port=use))


def _chosen(row, versions):
    if row.get('chosen') is None:
        return None
    identity = 't%d' % row['chosen']
    return identity if any(v['id'] == identity for v in versions) else None


def _shot_words(source):
    """What a shot's card says happens in it, as the user reads and edits it."""
    words = source.get('prompt') or drama.cut_words(source) or source.get('action') or source.get('idea')
    return words.strip() if isinstance(words, str) else ''


def _drama_mark(view, row, chosen):
    """What the canvas remembers of the production on a shot card: which take it last mirrored as chosen, which link into
    the card it last made, and the words and length it last wrote, so a later change of the production is told from a
    change the user made. `told`: the whole shot in words, camera and lines too, for a copy of the card, which is made
    on its own."""
    link, source = _drama_link(view, row), _screenplay(view, row['id'])
    mark = dict(production=view['id'], shot=row['id'], chosen=chosen, link=link['use'] if link else None,
                words=_shot_words(source), seconds=_length(source))
    if source and not source.get('continue') and drama.recording(source):
        mark['recorded'] = True      # its length is the recording's: the page shows it and does not change it
    told = drama.told(view.get('screenplay') or {}, source) if source else None
    if told and told != mark['words']:
        mark['told'] = told
    return mark


def _length(source):
    seconds = source.get('seconds')
    return seconds if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else None


def _drama_settings(view, row, chosen):
    mark = _drama_mark(view, row, chosen)
    settings = dict(drama=mark)
    if mark['words']:
        settings['prompt'] = mark['words']
    if mark['seconds'] is not None:
        settings['seconds'] = mark['seconds']
    return settings


def _same(one, other):
    """Whether two values of a card say the same: spaces and empty lines around the words are nothing the user wrote."""
    return ((one or '').strip() == (other or '').strip() if isinstance(one or '', str) and isinstance(other or '', str) else one == other)


def _followed(settings, mark, wanted, taken=None):
    """The card's settings with the words and the length the production changed since; what the user wrote stays.
    `taken`: the words on the card that the production has just taken: from here on the card says what it made of them."""
    settings, before = dict(settings, drama=wanted), {}
    for key, name in (('prompt', 'words'), ('seconds', 'seconds')):
        on_card, now = settings.get(key), wanted[name]
        if key == 'seconds' and wanted.get('recorded') and now is not None:
            settings[key] = now      # whatever the card said: the recording sets the length
            continue
        if name not in mark:
            # A canvas from before the card kept what was written. What it says may be an older text of the film's or the
            # user's own: it stays, and is not taken for a change to send until it is written in again.
            if not _same(on_card, now):
                before[key] = on_card
            continue
        old = mark.get('before') or {}
        ours = on_card is None or _same(on_card, mark[name]) or key in old and _same(on_card, old[key]) \
            or key == 'prompt' and taken is not None and on_card == taken
        if ours and now != mark[name]:
            if now in (None, ''):
                settings.pop(key, None)
            else:
                settings[key] = now
        elif key in old and _same(on_card, old[key]):
            before[key] = on_card
    if before:
        wanted['before'] = before
    return settings


MEDIA_LABEL = re.compile(r'<(?:Picture|Video|Audio) \d+>')


def _own_media(words, source, card, document):
    """The words with <Picture 1>, … of what the user linked into the card said by its name: a reshoot sends the film's
    own pictures, and that number would be one of those. A label the film's words have is the film's."""
    from .canvas_objects import source_kind
    named, counts = {}, {}
    cards = {c['id']: c for c in _cards(document)}
    links = [l for l in _links(document) if l['to']['card'] == card.get('id') and l.get('enabled') is not False
             and l['use'] in ('reference', 'sound') and l['from']['card'] in cards]
    for link in sorted(links, key=lambda l: (l.get('order', 0), l['id'])):
        kind = {'image': 'Picture', 'video': 'Video', 'audio': 'Audio'}.get(source_kind(cards[link['from']['card']]))
        if kind:
            counts[kind] = counts.get(kind, 0) + 1
            named['<%s %d>' % (kind, counts[kind])] = ' '.join((cards[link['from']['card']].get('title') or '').split())
    film = set(MEDIA_LABEL.findall(_shot_words(source)))
    said = MEDIA_LABEL.sub(lambda found: found[0] if found[0] in film else named.get(found[0], ''), words)
    return words if said == words else re.sub(r'(?<=\S)[ \t]{2,}', ' ', said).strip()


def _card_words(card, document):
    """The words the card is made from, as its box shows them: a linked text card's, else its own."""
    from .canvas_objects import TEXT_CARDS
    cards = {c['id']: c for c in _cards(document)}
    for link in _links(document):
        source = cards.get(link['from']['card'])
        if link['to']['card'] == card.get('id') and link['use'] == 'prompt' and link.get('enabled') is not False \
                and source and source.get('type') in TEXT_CARDS and (source.get('text') or '').strip():
            return source['text']
    return (card.get('settings') or {}).get('prompt')


def drama_changes(source, card, document=None, play=None):
    """What the user wrote on the shot's card since the production wrote it, as changes for a reshoot (none: {}).

    The words are what happens; the camera and the lines the shot has stay as they are. A shot written as cuts keeps its
    cuts while its words still have them one by one, else it becomes one shot of these words, with all its lines. In a
    shorter shot, cuts that would start after its end move with the length; times the user wrote stay as written."""
    settings = card.get('settings') or {}
    mark = settings.get('drama') or {}
    before, changes = mark.get('before') or {}, {}
    words = _card_words(card, document or {})
    words = _own_media(words.strip(), source, card, document or {}) if isinstance(words, str) else ''
    plain = re.sub(r'(?m)^[ \t]*\[Shot \d+\](?:[ \t]*At [\d:.]+,)?[ \t]*', '', words).strip()     # one shot has no cuts to number
    if words and 'words' in mark and not {words, plain} & {mark['words'], (before.get('prompt') or '').strip(), _shot_words(source)}:
        if source.get('prompt'):
            changes['prompt'] = words
        elif source.get('cuts'):
            cuts = drama.cuts_reworded(source, words)
            changes.update(dict(cuts=cuts) if cuts else dict(
                cuts=None, action=plain or words,
                lines=[line for cut in source['cuts'] for line in cut.get('lines') or ()]))
        else:
            changes['action'] = plain or words
    seconds = _length(settings)
    if seconds is not None and 'seconds' in mark and seconds not in (mark['seconds'], before.get('seconds'), _length(source)):
        changes['seconds'] = seconds
        cuts = changes.get('cuts', source.get('cuts'))
        if cuts and [cut.get('at') for cut in cuts] == [cut.get('at') for cut in source['cuts']]:
            within = drama.cuts_within(cuts, drama.shot_seconds(play or {}, source), seconds)
            if within != cuts:
                changes['cuts'] = within
    return changes


def shot_refused(error, changes, shortest, longest):
    """Why a reshoot was refused, when it is the length or the times of the cuts written on the card, as (English,
    Chinese); None for any other reason."""
    if 'the duration matches it' in str(error):      # production.py: the shot uses a recording as it is
        return ('While the audio is set to "Use as is", the duration matches it.', '音频选“原样使用”时，时长与音频相同。')
    if 'seconds' in changes and not shortest <= changes['seconds'] <= longest:
        return ('A shot can be %d to %d seconds long' % (shortest, longest), '时长需在 %d 到 %d 秒之间' % (shortest, longest))
    fields = [str(row.get('field') or '') for row in error.view().get('details') or ()]
    if 'seconds' in changes and any(field.endswith('/continue') for field in fields):     # past the parts one video may have
        return ('At this length the continuous video would be too long. Make the shot shorter', '按这个时长，前后相接的视频会太长，请把镜头调短')
    if changes.get('cuts') and any(field.endswith('/at') for field in fields):
        return ('Each cut has to come after the one before it and before the shot ends', '每次切换要晚于上一次，并早于镜头结束')
    return None


def own_card(card):
    """A copy of a production's shot card as a card of its own: made by itself, from all the words of the shot. Else its
    Reshoot would make the production's shot again, and nothing on the copy."""
    settings = card.get('settings') or {}
    mark = settings.get('drama')
    if not isinstance(mark, dict):
        return card
    settings = {key: value for key, value in settings.items() if key != 'drama'}
    if mark.get('told') and (settings.get('prompt') or '') in ('', mark.get('words')):
        settings['prompt'] = mark['told']
    card = dict(card, settings=settings)
    if str(card.get('ref') or '').startswith('shot:'):
        del card['ref']
    return card


def drama_document(view):
    """The first canvas of a production: one sequence, its shots left to right in screenplay order."""
    cards, links = [], []
    rows = sorted(view.get('shots') or (), key=lambda r: r['index'])
    left = ORIGIN_X
    for column, row in enumerate(rows):
        versions = _drama_versions(row)
        chosen = _chosen(row, versions)
        settings = _drama_settings(view, row, chosen)
        size = card_size(dict(type='shot', settings=settings))
        card = dict(id=_shot_card_id(row), type='shot', z=column + 1, locked=False,
                    rect=dict(x=left, y=ORIGIN_Y, **size),
                    ref='shot:%s/%s' % (view['id'], row['id']), versions=versions,
                    current=_shown(row, versions, chosen),
                    settings=settings)
        left += size['w'] + GAP
        title = _shot_title(_screenplay(view, row['id']))
        if title:
            card['title'] = title
        cards.append(card)
        link = _drama_link(view, row)
        if link:
            links.append(link)
    title = (view.get('title') or '').strip()[:MAX_TITLE] or None
    segments = [dict(id=DRAMA_SEGMENT, title=title, cards=[c['id'] for c in cards], production=view['id'])]
    return dict(cards=cards, links=links, segments=segments)


def _ids(area):
    return set(area) if isinstance(area, dict) else {item['id'] for item in area or ()}


def drama_operations(view, document, taken=None):
    """The operations that bring an open production canvas up to date with its production.

    Only what the production decides changes, and only when the production changed it since the last time: a shot's
    saved takes (as versions, the canvas's own versions kept after them), its current version when the chosen take
    changed (a version the user picked to look at stays picked), the link into a shot when the shot was reshot as a
    new cut. A card or a link the user removed stays removed; places, titles and anything the user added stay."""
    cards = {card['id']: card for card in _cards(document)}
    links = _links(document)
    removed = _ids(document.get('trash'))
    operations, added = [], []
    rows = sorted(view.get('shots') or (), key=lambda r: r['index'])
    # The right edge of what the page draws (a stored width may be an older size).
    right = max((box['x'] + box['w'] for box in map(card_box, cards.values())), default=ORIGIN_X - GAP)
    for row in rows:
        identity = _shot_card_id(row)
        versions = _drama_versions(row)
        chosen = _chosen(row, versions)
        card = cards.get(identity)
        if card is None:
            if identity in removed:
                continue  # the user removed it; it comes back only from Recently deleted
            settings = _drama_settings(view, row, chosen)
            size = card_size(dict(type='shot', settings=settings))
            add = dict(id=identity, type='shot', z=len(cards) + len(added) + 1, locked=False,
                       rect=dict(x=right + GAP, y=ORIGIN_Y, **size),
                       ref='shot:%s/%s' % (view['id'], row['id']), versions=versions,
                       current=_shown(row, versions, chosen),
                       settings=settings)
            title = _shot_title(_screenplay(view, row['id']))
            if title:
                add['title'] = title
            right += GAP + size['w']
            operations.append(dict(op='add', card=add))
            added.append(row)
            continue
        change = {}
        # A take that is no version (stopped) leaves the card; a version the canvas added itself stays.
        ids = {v['id'] for v in versions} | {_take_version(t) for t in row.get('takes') or ()}
        held = {v['id']: v for v in _versions(card)}

        def kept(version):
            # A version the card already has keeps its review mark.
            out = dict(id=version['id'], ref=version.get('ref'))
            if held.get(version['id'], {}).get('flag'):
                out['flag'] = held[version['id']]['flag']
            return out
        merged = [kept(v) for v in versions] + [kept(v) for v in _versions(card) if v['id'] not in ids]
        if merged != [kept(v) for v in _versions(card)]:
            change['versions'] = merged
        settings = card.get('settings') or {}
        mark = dict(settings.get('drama') or {})
        wanted = _drama_mark(view, row, chosen)
        current = card.get('current')
        fresh = [t for t in row.get('takes') or () if _being_filmed(t) and _take_version(t) not in held]
        pressed = next((t for t in reversed(fresh) if t.get('by') == 'user'), None)
        present_ids = {v['id'] for v in merged}
        shown = mark.get('shown') if mark.get('shown') in present_ids else None
        if pressed:
            # Reshot from the card: the new take is on show at once, as with any other card. The one before is kept, for
            # when the new one is stopped.
            wanted['shown'], current = shown if current not in present_ids else current, _take_version(pressed)
        elif chosen != mark.get('chosen') and chosen is not None:
            current = chosen
        elif chosen is None and fresh and (current not in present_ids or _stale(row, current)):
            current = _take_version(fresh[-1])      # the film has no take of this shot: it shows the one being made
        if current not in present_ids:
            current = shown or _shown(row, merged, chosen)
        elif not pressed and shown and any(_being_filmed(t) and _take_version(t) == current for t in row.get('takes') or ()):
            wanted['shown'] = shown
        if current != card.get('current'):
            change['current'] = current
        before_link = mark['link'] if 'link' in mark else _present_link(links, identity)
        if wanted['link'] != before_link:
            prefix = 'drama-%d-' % row['index']
            operations.extend(dict(op='unlink', id=l['id']) for l in links if l['id'].startswith(prefix) and l['to']['card'] == identity)
            added.append(row)
        followed = _followed(settings, mark, wanted, (taken or {}).get(identity))
        if followed != settings:
            change['settings'] = followed
        if change:
            operations.append(dict(op='update', id=identity, set=change))
    # Links only for shots added now or whose link the production changed; the user's own links are never touched.
    known = set(cards) | {op['card']['id'] for op in operations if op['op'] == 'add'}
    present = {l['id'] for l in links} - {op['id'] for op in operations if op['op'] == 'unlink'}
    for row in added:
        link = _drama_link(view, row)
        if link and link['id'] not in present and link['from']['card'] in known and link['to']['card'] in known:
            operations.append(dict(op='link', link=link))
    return operations


def _present_link(links, card):
    """The use of the link this mirrors into `card` (a canvas written before the card kept it), or None."""
    return next((l['use'] for l in links if l['id'].startswith('drama-') and l['to']['card'] == card), None)


def changed_refs(operations):
    """Object refs an operation list adds to a canvas (their views go to the open pages with the change)."""
    refs = set()
    for op in operations:
        card = op.get('card') if op['op'] == 'add' else op.get('set') if op['op'] == 'update' else None
        if not card:
            continue
        if card.get('ref'):
            refs.add(card['ref'])
        refs.update(v['ref'] for v in card.get('versions') or () if v.get('ref'))
    return refs


def _stale(row, version):
    return any(_take_version(t) == version and t.get('stale') for t in row.get('takes') or ())


def shot_actions(view, shot):
    """What the canvas offers on a production's shot card: {shot, index, state, chosen, new_cut, editable}.

    new_cut is true only when the production itself proposes making this shot a new shot from the last frame before
    (its todo: a continuing shot past the parts a video may have, drama-reshoot-cut), so the card never offers a change
    the production would refuse."""
    row = next((r for r in view.get('shots') or () if r['id'] == shot), None)
    if row is None:
        return None
    todo = view.get('todo') or ()
    new_cut = any(t.get('action') == 'reshoot' and t.get('shot') == shot and t.get('changes') == {'continue': False} for t in todo)
    return dict(shot=shot, index=row['index'], state=row.get('state'), chosen='t%d' % row['chosen'] if row.get('chosen') is not None else None,
                new_cut=new_cut, editable=view.get('status') not in ('cancelled', 'joining'))


def production_ref(production, action, key):
    """The production's own idempotency key for one press on the canvas (its pattern: letters, digits, . _ : -)."""
    digest = hashlib.sha256('\n'.join((production, action, key)).encode()).hexdigest()[:32]
    return 'canvas.%s.%s' % (action, digest)


AUTOPILOT_CANVAS = '全自动 · '  # the name of a production's canvas starts with this


class ShotRefused(JobError):
    """A reshoot refused for something written on the card, said as the user can put it right."""
    def __init__(self, error, english, chinese):
        super().__init__(error.code, error.message)
        self.refusal, self.status, self.words = error, getattr(error, 'status', None), dict(error_en=english, error_zh=chinese)

    def view(self):
        return dict(self.refusal.view(), **self.words)


class Dramas:
    """Opens a production as a canvas and keeps the open ones in step with their productions."""

    def __init__(self, store, canvases, productions):
        self.store, self.canvases, self.productions = store, canvases, productions
        self.lock = threading.Lock()
        self.synced = {}   # canvas id -> production revision last mirrored
        self.taken = {}    # (canvas id, card id) -> the card's words, while the production is taking them
        self.films = {}    # canvas id -> what its pages were last told of the film as a whole

    def _view(self, production):
        productions = self.productions()
        if productions is None:
            raise JobError('not_ready', 'Autopilot is off')
        return productions.get(production, compact=False)

    def open(self, production, saving=None):
        """{canvas, segment, created}: the production's canvas, made the first time and brought up to date after.

        `saving`: the canvas the user is on. The first time only, a copy of it is kept (its content and id are not
        touched; the copy is not made again by a second open), so starting Autopilot never costs the user a canvas."""
        from .canvas_store import CanvasError
        view = self._view(production)
        identity = drama_canvas_id(view['id'])
        with self.lock:
            try:
                if self.store.get(identity)['deleted_at'] is not None:
                    self.store.recover(identity)     # asked for again: it comes back, as the showcase does
            except CanvasError as error:
                if error.code != 'not_found':
                    raise
                name = (view.get('title') or '').strip()
                title = (AUTOPILOT_CANVAS + name)[:MAX_TITLE]
                self.store.create(identity=identity, project='drama', title=title, document=drama_document(view), copied=True)
                self.synced[identity] = view['revision']
                self._follow(identity, view)
                saved = self.save_copy(saving) if saving else None
                return dict(canvas=identity, segment=DRAMA_SEGMENT, created=True, saved=saved)
        self.sync(identity, view)
        return dict(canvas=identity, segment=DRAMA_SEGMENT, created=False)

    def save_copy(self, canvas):
        """The id of a copy of the user's canvas (what is still being made left out), or None: failing to copy is logged only."""
        try:
            found = self.store.get(canvas)
            if found['id'].startswith(DRAMA_PREFIX):
                return None
            running = ['job:' + job for job in self.canvases.running(found['document'])]
            return self.store.copy(found['id'], None, without=running)['id']
        except Exception:  # noqa: BLE001 - the production canvas is made either way
            log.warning('[FreeVideo] The canvas the user was on could not be copied', exc_info=True)
            return None

    def sync(self, identity, view=None):
        """Mirror the production into its open canvas; returns the operations applied (empty when nothing changed).

        The change is made on the revision it was worked out from; when the canvas changed meanwhile it is worked out
        again on the new one, so nothing anyone added in between is written over."""
        from .canvas_store import CanvasError
        production = identity[len(DRAMA_PREFIX):]
        view = view or self._view(production)
        with self.lock:
            if self.synced.get(identity) == view['revision']:
                return []
            for _ in range(SYNC_TRIES):
                found = self.store.get(identity)
                operations = drama_operations(view, found['document'], {card: words for (canvas, card), words in list(self.taken.items()) if canvas == identity})
                if not operations:
                    break
                key = 'server.production.%s.%d.%d' % (production, view['revision'], found['revision'])
                try:
                    result = self.store.apply(identity, found['revision'], key, operations, by='server')
                except CanvasError as error:
                    if error.code == 'stale_revision':
                        continue
                    raise
                self.canvases.committed(identity, result, 'change', operations)
                refs = changed_refs(operations)
                if refs:
                    views = self.canvases.resolve(refs) or {}
                    if views:
                        self.canvases.publish(identity, dict(type='objects', views=views))
                break
            else:
                return []  # busy canvas: the next look tries again
            self.synced[identity] = view['revision']
            self._follow(identity, view)
            return operations

    def _follow(self, identity, view):
        """The takes being filmed are followed as the canvas's own runs are: their cards get the progress as it comes."""
        runner = getattr(self.canvases, 'runner', None)
        if runner is None:
            return
        for row in view.get('shots') or ():
            for take in row.get('takes') or ():
                if _being_filmed(take) and take['task'] not in runner.watched:
                    runner.watch(take['task'], identity, _shot_card_id(row), _take_version(take))

    def film(self, production):
        """What the page can do with the film as a whole (productions.film), its shots by their cards: {production, state,
        version, title, output, error: its code, cards: {card: {chosen, later: {version: how many later shots would be
        filmed again}}}}."""
        productions = self.productions()
        if productions is None:
            raise JobError('not_ready', 'Autopilot is off')
        value, view = productions.film(production), productions.get(production, compact=False)
        later = value.pop('later')
        editable = view.get('status') not in ('cancelled', 'joining')
        cards = {_shot_card_id(row): dict(
            chosen=None if row.get('chosen') is None else 't%d' % row['chosen'],
            later={'t%d' % take: count for take, count in later.get(row['id'], {}).items()} if editable else {})
            for row in view.get('shots') or ()}
        return dict(value, production=production, error=(value.get('error') or {}).get('code'), cards=cards)

    def tell(self, identity):
        """Tell the pages that have the canvas open when what they can do with the film changed."""
        found = self.film(identity[len(DRAMA_PREFIX):])
        if self.films.get(identity) != found:
            self.films[identity] = found
            self.canvases.publish(identity, dict(type='film', film=found))
        return found

    def join(self, production, key, name=None):
        """The user's press on the film's Join key. The same press twice, or takes joined before, join nothing."""
        productions = self.productions()
        if productions is None:
            raise JobError('not_ready', 'Autopilot is off')
        productions.join(production, by='user', ref=production_ref(production, 'join', key), **({'name': name} if name else {}))
        return self.tell(drama_canvas_id(production))

    def shot(self, production, shot):
        found = shot_actions(self._view(production), shot)
        if found is None:
            raise JobError('not_found', 'The shot does not exist')
        return found

    def reshoot(self, production, shot, key, *, cut=False):
        """The user's reshoot of a shot from its card; with cut, as a new shot from the last frame before."""
        productions = self.productions()
        if productions is None:
            raise JobError('not_ready', 'Autopilot is off')
        written, card = self._written(production, shot)
        changes = dict(written, **({'continue': False} if cut else {}))
        values = dict(changes=changes) if changes else {}
        taking = (drama_canvas_id(production), card['id']) if written else None
        if taking:
            self.taken[taking] = (card.get('settings') or {}).get('prompt')
        try:
            try:
                productions.reshoot(production, shot, by='user', ref=production_ref(production, 'cut' if cut else 'reshoot', key), **values)
            except JobError as error:
                # The same press sent twice: the first one took the words, so there are none to send now. It is done already.
                if error.code == 'invalid_screenplay' and written:
                    said = shot_refused(error, changes, *productions.shot_range(production, shot, changes))
                    if said:
                        raise ShotRefused(error, *said) from None
                if error.code != 'idempotency_conflict':
                    raise
            return self._after(production, shot)
        finally:
            self.taken.pop(taking, None)

    def _written(self, production, shot):
        """(what the user wrote on the shot's card (drama_changes), the card); nothing when there is no such card."""
        from .canvas_store import CanvasError
        view = self._view(production)
        row = next((r for r in view.get('shots') or () if r['id'] == shot), None)
        try:
            document = self.store.get(drama_canvas_id(view['id']))['document']
        except CanvasError:
            return {}, None
        card = {c['id']: c for c in _cards(document)}.get(_shot_card_id(row)) if row else None
        return (drama_changes(_screenplay(view, shot), card, document, view.get('screenplay')), card) if card else ({}, None)

    def choose(self, production, shot, version, key):
        """The user's choice of a take for the film, from a version on the card."""
        productions = self.productions()
        if productions is None:
            raise JobError('not_ready', 'Autopilot is off')
        if not isinstance(version, str) or not version.startswith('t') or not version[1:].isdigit():
            from .canvas_store import CanvasError
            raise CanvasError('invalid', 'a take version of this card, such as t2', path='/version')
        productions.choose(production, shot, int(version[1:]), by='user', ref=production_ref(production, 'choose', key))
        return self._after(production, shot)

    def _after(self, production, shot):
        identity = drama_canvas_id(production)
        try:
            self.store.get(identity)
            self.sync(identity)
        except Exception:  # noqa: BLE001 - the production changed; its canvas follows at the next look
            log.debug('[FreeVideo] A production canvas was not brought up to date at once', exc_info=True)
        try:
            self.tell(identity)
        except Exception:  # noqa: BLE001 - the pages are told at the next look
            log.debug('[FreeVideo] The pages were not told of the film at once', exc_info=True)
        return self.shot(production, shot)

    async def watch(self):
        """While a production's canvas is open on a page, follow its production."""
        while True:
            await asyncio.sleep(WATCH_SECONDS)
            for identity in [c for c in list(self.canvases.sockets) if c.startswith(DRAMA_PREFIX)]:
                try:
                    await asyncio.to_thread(self.sync, identity)
                    await asyncio.to_thread(self.tell, identity)
                except Exception:  # noqa: BLE001 - a production gone or unreadable leaves its canvas as it was
                    log.debug('[FreeVideo] A production canvas was not brought up to date', exc_info=True)


# The resource rail's shelves -----------------------------------------------------------------------------------------
# Each item is {ref, view}: the ref a card stores and the view it shows (app/API.md "Objects"), with URLs the page uses
# as given. The old page builds these addresses itself; here they are built once, on the server.
SHELF_PAGE, SHELF_MOST = 40, 100
SEARCH_SCAN = 20          # library pages read at most for one search page (48 creations each)


def view_url(subfolder, name, kind):
    from urllib.parse import urlencode
    return '/view?' + urlencode(dict(filename=name, subfolder=subfolder, type=kind))


def work_item(row, title=None):
    """A library row (comfy_library.list_videos) as a shelf item."""
    from urllib.parse import urlencode
    geometry = row.get('geometry') or {}
    return dict(ref='work:' + row['id'], view=dict(
        kind='video', title=title or '', state='done', favorite=bool(row.get('favorite')),
        poster='/freevideo/library/thumbnail?' + urlencode(dict(id=row['id'])),
        video=view_url('FreeVideo/' + row['id'], 'video.mp4', 'output'),
        width=geometry.get('width') or 0, height=geometry.get('height') or 0,
        seconds=geometry.get('seconds'), fps=geometry.get('fps'), created_at=row.get('created_at')))


def _first_line(text, most=MAX_TITLE):
    line = ' '.join(str(text or '').split())
    return line[:most]


def works_page(output, *, before=None, limit=SHELF_PAGE, favorite=None, q=None):
    """Saved videos newest first, a page at a time; `q` keeps those whose prompt holds it (case does not matter).

    A page ends at the last creation it shows: `next` points just past it, so nothing is skipped between pages."""
    from . import comfy_library
    root = Path(output).resolve() / 'FreeVideo'

    def prompt(identity):
        try:
            return comfy_library.prompt_text(output, identity) or ''
        except (OSError, ValueError):
            return ''

    def cursor_of(identity):
        # The library's own order: the video's modification time, then its id.
        return '%d:%s' % ((root / identity / 'video.mp4').stat().st_mtime_ns, identity)
    needle = ' '.join((q or '').split()).casefold()
    items, cursor = [], before
    for _ in range(SEARCH_SCAN):
        page = comfy_library.list_videos(output, before=cursor, limit=48, favorite=favorite)
        for index, row in enumerate(page['items']):
            with comfy_library.one_video():
                text = prompt(row['id'])
                typed = comfy_library.typed_prompt(output, row['id'], text)
            # A search finds what the video is called by and what was sent.
            if needle and not any(needle in ' '.join(words.split()).casefold() for words in (text, typed or '')):
                continue
            items.append(work_item(row, _first_line(typed or text)))
            if len(items) == limit:
                more = index + 1 < len(page['items']) or page['next'] is not None
                try:
                    return dict(items=items, next=cursor_of(row['id']) if more else None)
                except OSError:
                    return dict(items=items, next=page['next'])
        cursor = page['next']
        if cursor is None:
            break
    return dict(items=items, next=cursor)


_PICTURE_NAMED = r'image-(\d{8})-(\d{6})-\d{2}\.(?:png|jpg)'
_PICTURE_LEGACY = r'[0-9a-f]{32}\.png'


def _pictures(input_root):
    """The saved pictures (input/freevideo-image) as (named, stamp, name, made): `named` when the name carries the local
    time it was made (`stamp` its digits), else an older picture named by a hash (`stamp` its modification time);
    `made` is when it was made in ns since the epoch."""
    import re
    import time
    named, legacy = re.compile(_PICTURE_NAMED), re.compile(_PICTURE_LEGACY)
    folder = Path(input_root) / 'freevideo-image'
    rows = []
    try:
        entries = list(folder.iterdir()) if folder.is_dir() and not folder.is_symlink() else []
    except OSError:
        entries = []
    for entry in entries:
        try:
            if entry.is_symlink() or not entry.is_file():
                continue
            found = named.fullmatch(entry.name)
            if found:
                try:
                    made = int(time.mktime(time.strptime(found.group(1) + found.group(2), '%Y%m%d%H%M%S'))) * 10**9
                except (ValueError, OverflowError):
                    made = entry.stat().st_mtime_ns
                rows.append((1, found.group(1) + found.group(2), entry.name, made))
            elif legacy.fullmatch(entry.name):
                mtime = entry.stat().st_mtime_ns
                rows.append((0, '%020d' % (mtime // 10**9), entry.name, mtime))
        except OSError:
            continue
    return rows


def _picture_item(name):
    from urllib.parse import urlencode
    return dict(ref='image:' + name, view=dict(
        kind='image', title='', state='done', width=0, height=0,
        poster='/freevideo/library/picture-thumbnail?' + urlencode(dict(file='freevideo-image/' + name)),
        image=view_url('freevideo-image', name, 'input')))


def images_page(input_root, *, offset=0, limit=SHELF_PAGE):
    """Saved pictures (input/freevideo-image) newest first, by the time in their names; older pictures named by a
    hash come after them."""
    rows = sorted((row[:3] for row in _pictures(input_root)), reverse=True)
    items = [_picture_item(name) for _, _, name in rows[offset:offset + limit]]
    return dict(items=items, next=offset + limit if offset + limit < len(rows) else None)


# The lowest library id: a video cursor at a time with this id is past every video of that time.
_VIDEO_FLOOR = '0000-00-00/' + '0' * 32
VIDEO, PICTURE = 1, 0


def _all_cursor(before):
    """`made:kind:id` (kind 1 a video by its library id, 0 a picture by its file name) -> a key, or None."""
    import re
    from . import comfy_library
    if not before:
        return None
    made, kind, identity = str(before).split(':', 2)
    if not made.isdigit() or kind not in ('0', '1'):
        raise ValueError('Invalid page cursor')
    kind = int(kind)
    pattern = comfy_library._ID if kind == VIDEO else re.compile('(?:%s)|(?:%s)' % (_PICTURE_NAMED, _PICTURE_LEGACY))
    if not pattern.fullmatch(identity):
        raise ValueError('Invalid page cursor')
    return int(made), kind, identity


def all_page(output, input_root, *, before=None, limit=SHELF_PAGE, q=None):
    """Saved videos and pictures together, newest first by when each was made, a page at a time (the rail's All).

    The order is (made, kind, id) from the highest: at the same moment a video comes before a picture, and each by its
    id from the highest, so it never changes between reads. `next` is the key of the last item shown; the next page
    holds what comes after it in that order, so an item added since (newer) or deleted (even the last one shown) moves
    nothing. A search reads prompts, which only videos keep: while searching the pictures are left out here (the image
    shelf, which takes no search, lists them all; the page finds the pictures among them by the names it gives them,
    app/src/library/pictureSearch.ts)."""
    from . import comfy_library
    cursor = _all_cursor(before)
    needle = ' '.join((q or '').split()).casefold()
    if needle:
        if cursor is not None and cursor[1] != VIDEO:
            raise ValueError('Invalid page cursor')
        page = works_page(output, before=None if cursor is None else '%d:%s' % (cursor[0], cursor[2]), limit=limit, q=q)
        # works_page's cursor is the library's (made:id); here it carries the kind as every All cursor does.
        nxt = page['next']
        return dict(items=page['items'], next=None if nxt is None else '%s:%d:%s' % (nxt.split(':', 1)[0], VIDEO, nxt.split(':', 1)[1]))
    pictures = sorted(((made, PICTURE, name) for _, _, name, made in _pictures(input_root)
                       if cursor is None or (made, PICTURE, name) < cursor), reverse=True)
    # Videos after the cursor, in the library's own order (its key is (made, id)): after a picture at a moment, every
    # video of that moment was shown before it.
    video_before = None if cursor is None else '%d:%s' % (cursor[0], cursor[2] if cursor[1] == VIDEO else _VIDEO_FLOOR)

    root = Path(output).resolve() / 'FreeVideo'

    def videos():
        # The library's own key: the video's modification time, then its id (as its cursor and works_page's are).
        page_cursor = video_before
        while True:
            page = comfy_library.list_videos(output, before=page_cursor, limit=48)
            for row in page['items']:
                try:
                    made = (root / row['id'] / 'video.mp4').stat().st_mtime_ns
                except OSError:
                    continue  # deleted while being read
                yield (made, VIDEO, row['id']), row
            page_cursor = page['next']
            if page_cursor is None:
                return

    def prompt(identity):
        try:
            return comfy_library.prompt_text(output, identity) or ''
        except (OSError, ValueError):
            return ''

    stream, items, last, at = videos(), [], None, 0
    video = next(stream, None)
    while video is not None or at < len(pictures):
        if len(items) == limit:
            return dict(items=items, next='%d:%d:%s' % last)
        if at >= len(pictures) or (video is not None and video[0] > pictures[at]):
            key, row = video
            text = prompt(row['id'])
            items.append(work_item(row, _first_line(comfy_library.typed_prompt(output, row['id'], text) or text)))
            video = next(stream, None)
        else:
            key = pictures[at]
            items.append(_picture_item(key[2]))
            at += 1
        last = key
    return dict(items=items, next=None)


def _input_view(file):
    path = str(file or '')
    folder, _, name = path.rpartition('/')
    return view_url(folder, name, 'input') if name else None


CAST_KINDS = ('character', 'setting', 'prop')
CAST_MOST = 1_000_000       # every card: a list in order of time needs them all


def _cast_poster(thumbnail):
    """A cast card's picture: a file in the input folder, or a saved video's first frame."""
    from urllib.parse import urlencode
    if isinstance(thumbnail.get('file'), str):
        return _input_view(thumbnail['file'])
    if isinstance(thumbnail.get('library'), str):
        return '/freevideo/library/thumbnail?' + urlencode(dict(id=thumbnail['library']))
    return None


def cast_page(cast, *, kind=None, q=None, offset=0, limit=SHELF_MOST, environ=None):
    """Cast cards (characters, scenes, props), the newest change first, from the Agent's cast library: `limit` of them
    after the first `offset`; `next` is where the page after it starts, None at the end.

    Without it, `unavailable` says why: 'agent_off' when FreeVideo was started with the Agent interface turned off
    (FREEVIDEO_AGENT=0), 'agent_failed' when it is on but did not start."""
    if cast is None:
        from .agent import enabled
        return dict(items=[], next=None, unavailable='agent_failed' if enabled(environ) else 'agent_off')
    end = offset + limit
    found = cast.list(q=q or None, kind=kind, limit=end)
    rows = found['cards'][offset:end]
    pictures = _cast_pictures(cast, rows)
    items = [_cast_item(row, pictures.get(row['id']) or {}) for row in rows if row['kind'] in CAST_KINDS]
    return dict(items=items, next=end if found.get('total', 0) > end else None)


def _cast_pictures(cast, rows):
    return cast.pictures([row['id'] for row in rows]) if hasattr(cast, 'pictures') else {}


def _cast_item(row, picture):
    # As the canvas's own cast view gives them (canvas_objects): the poster is the whole picture (the front, else
    # the first), which the page crops from the top; face, when the card has one, is its close-up.
    size = canvas_cast.frame(picture.get('full')) if row['kind'] != 'character' else None      # a card of it has its shape
    view = dict(kind=row['kind'], title=row['name'], state='done', width=0, height=0,
                poster=_cast_poster(picture.get('full') or row.get('thumbnail') or {}), voice=bool(row.get('voice')),
                description=row.get('description') or '', revision=row.get('revision'), created_at=row.get('updated_at'),
                **({'also': list(row['also'])} if row.get('also') else {}))
    if size:
        view['frame'] = dict(width=size[0], height=size[1])
    face = _cast_poster(picture['face']) if picture.get('face') else None
    if face:
        view['face'] = face
    return dict(ref='cast:' + row['id'], view=view)


def media_page(output, *, kind=None, offset=0, limit=SHELF_PAGE):
    """Imported videos and sounds (the Edit view's imports), newest first; those still being prepared are left out."""
    rows = _ready_imports(output, kind)
    return dict(items=[_import_item(row) for row in rows[offset:offset + limit]], next=offset + limit if offset + limit < len(rows) else None)


def _ready_imports(output, kind=None):
    from . import comfy_editor
    return [row for row in comfy_editor.list_imports(output) if row.get('state') == 'ready' and (kind is None or row.get('kind') == kind)]


def _import_item(row):
    fps = row.get('fps') or 24
    return dict(ref='import:' + row['id'], view=dict(
        kind=row.get('kind') or 'video', title=row.get('name') or '', state='done', poster=row.get('thumbnail'),
        video=row.get('preview'), width=row.get('width') or 0, height=row.get('height') or 0,
        seconds=round(row['frames'] / fps, 3) if row.get('frames') else None, fps=row.get('fps')))


MATERIAL_KINDS = (*CAST_KINDS, 'image', 'video', 'audio')


def _stamp(value):
    """A time as the cast library writes it (ISO), in ns since the epoch; 0 when it says none."""
    from datetime import datetime
    try:
        return int(datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()) * 10**9
    except (AttributeError, ValueError, OverflowError, OSError):
        return 0


def _after(before):
    """(time, ref) of the last item of the page before, from its `next` ('<ns>:<ref>')."""
    if before is None:
        return None
    stamp, _, ref = before.partition(':')
    if not (stamp.isascii() and stamp.isdigit() and len(stamp) <= 20 and ref):
        raise ValueError('cursor')
    return int(stamp), ref


def materials_page(output, input_root, *, cast, places, resolve, kind=None, q=None, before=None, limit=SHELF_PAGE, environ=None):
    """Everything the person made or brought in to make videos with, in one list, the newest first: characters, scenes and
    props; the pictures they kept (canvas_materials) or put on the canvases (Places.pictures) that are none of these; imported videos and sounds. `kind` keeps one of MATERIAL_KINDS, `q` those whose name (or a character's description) has
    it. `next` names the last item of the page, so an item added meanwhile moves nothing. `unavailable`, as in cast_page, is
    said where characters were asked for; the rest is listed all the same."""
    after, found, page = _after(before), [], {}
    wants = lambda *kinds: kind is None or kind in kinds
    if wants(*CAST_KINDS):
        if cast is None:
            page['unavailable'] = cast_page(None, environ=environ)['unavailable']
        else:
            for row in cast.list(q=q or None, kind=kind, limit=CAST_MOST)['cards']:
                if row['kind'] in CAST_KINDS:
                    found.append((_stamp(row.get('updated_at')), 'cast:' + row['id'], row))
    named = lambda text: not q or q.casefold() in (text or '').casefold()
    if wants('image'):
        held = set()
        if cast is not None:
            rows = [row for row in cast.list(limit=CAST_MOST)['cards'] if row['kind'] in CAST_KINDS]
            held = {view['file'] for views in _cast_pictures(cast, rows).values() for view in views.values()
                    if view and isinstance(view.get('file'), str)}
        kept, out = canvas_materials.read(output)
        titles = {**places.pictures(), **{'input:' + relative: row.get('name') or '' for relative, row in kept.items()}}
        for ref, title in titles.items():
            relative = ref.partition(':')[2]
            if relative in held or not named(title):
                continue
            try:
                came = (Path(input_root) / relative).stat().st_mtime_ns     # brought in again, it is new again (comfy_upload)
            except OSError:     # its file is gone: the card on the canvas says so
                continue
            if relative in kept:
                found.append((int(kept[relative]['at'] * 10**9), ref, title))
            elif came > out.get(canvas_materials.content(relative), 0) * 10**9:
                found.append((came, ref, title))
    if wants('video', 'audio'):
        from . import comfy_editor
        for row in _ready_imports(output, kind):
            if named(row.get('name')):
                try:
                    found.append((comfy_editor.import_stamp(output, row['id']), 'import:' + row['id'], row))
                except OSError:     # removed while it was listed
                    continue
    found.sort(key=lambda item: item[:2], reverse=True)
    left = [item for item in found if after is None or item[:2] < after]
    shown = left[:limit]
    faces = _cast_pictures(cast, [row for _, ref, row in shown if ref.startswith('cast:')]) if cast is not None else {}
    own = {ref for _, ref, _ in shown if ref.startswith('input:')}
    views, items = (resolve(own) or {}) if own else {}, []
    for _, ref, row in shown:
        if ref.startswith('cast:'):
            items.append(_cast_item(row, faces.get(row['id']) or {}))
        elif ref.startswith('import:'):
            items.append(_import_item(row))
        elif (views.get(ref) or {}).get('kind') == 'image':
            items.append(dict(ref=ref, view=dict(views[ref], title=row or views[ref].get('title') or '')))
    return dict(page, items=items, next='%d:%s' % shown[-1][:2] if len(left) > limit else None)


# Routes -------------------------------------------------------------------------------------------------------------
def register(server=None, *, output_root=None, projects=None):
    """Add these routes to the canvas routes (canvas_routes.register must have run). Returns the bridge or None."""
    from .agent import errors
    from .canvas_store import CanvasError
    if server is None:
        from . import host
        server = host.server()  # ComfyUI's server, or FreeVideo's own page service
    canvases = getattr(server, '_freevideo_canvas', None) if server is not None else None
    if canvases is None or canvases.routes is None or getattr(server, '_freevideo_canvas_bridge', None) is not None:
        return getattr(server, '_freevideo_canvas_bridge', None)
    routes, guarded, reply, store = canvases.routes, canvases.guarded, canvases.reply, canvases.store

    def root():
        if output_root is not None:
            return output_root
        from . import host
        return host.folders().get_output_directory()

    def jobs():
        return getattr(server, '_freevideo_agent', None)

    kept = {}

    def edit_projects():
        if projects is not None:
            return projects
        agent = jobs()
        if agent is not None:
            return agent.projects
        if 'projects' not in kept:
            from .agent.projects import Projects
            kept['projects'] = Projects(root())
        return kept['projects']

    places = Places(store)
    dramas = Dramas(store, canvases, lambda: getattr(jobs(), 'productions', None))
    bridge = server._freevideo_canvas_bridge = dict(places=places, dramas=dramas)

    def refused(error):
        status = getattr(error, 'status', None) or (errors.ERRORS[error.code][0] if error.code in errors.ERRORS else 400)
        view = error.view() if hasattr(error, 'view') else dict(error=error.code, message=error.message)
        # The reason in the page's two written languages (the page shows one of them as it is).
        try:
            words = errors.reasons(dict(view, code=error.code))
            view = dict(view, error_en=words.get('error_en'), error_zh=words.get('error_zh'))
        except Exception:  # noqa: BLE001 - the code and the English message still go
            log.debug('[FreeVideo] No worded reason for %s', error.code, exc_info=True)
        return reply(dict(view, error=error.code), status)

    @routes.get(PREFIX + '/locate')
    @guarded(False)
    async def locate(request, body):
        ref = request.query.get('ref', '')
        if not 0 < len(ref) <= 300 or ':' not in ref:
            raise CanvasError('invalid', 'an object reference such as work:<date>/<id>', path='/ref')
        return reply(dict(ref=ref, places=await asyncio.to_thread(places.find, ref)))

    @routes.post(PREFIX + '/canvases/{id}/segments/{segment}/edit')
    @guarded(True)
    async def segment_edit(request, body):
        canvas, segment = request.match_info['id'], request.match_info['segment']
        key = body.get('key')
        if not isinstance(key, str) or not 0 < len(key) <= 128:
            raise CanvasError('invalid', 'an idempotency key of 1-128 characters', path='/key')
        order = body.get('order')
        if order not in (None, 'canvas', 'canvas-rtl'):
            raise CanvasError('invalid', "'canvas' (the cards in their order on the canvas, left to right), 'canvas-rtl' (right to left), or none (the sequence's order)", path='/order')
        found = await asyncio.to_thread(store.get, canvas)
        document = found['document']
        jobs_refs = {v['ref'] for c in _cards(document) for v in [current_version(c)] if v and str(v.get('ref')).startswith('job:')}
        views = (await asyncio.to_thread(canvases.resolve, jobs_refs) or {}) if jobs_refs else {}
        rows, skipped = segment_rows(document, segment, views, by_place=order is not None, right_to_left=order == 'canvas-rtl')
        if rows is None:
            raise CanvasError('not_found', 'The sequence does not exist.', path='/segment')
        group = next(s.get('title') for s in document['segments'] if s['id'] == segment)
        titles = {c['id']: c.get('title') for c in _cards(document)}
        title = edit_name(canvas=found.get('title') or '', group=group or '', shots=[titles.get(row['card']) or '' for row in rows])
        from . import comfy_editor
        output = root()
        try:
            # In the canvas's order, the order itself is part of the receipt (edit_key).
            press = (segment, key) if order is None else (segment, key, 'canvas:' + ','.join(row['card'] for row in rows))
            with canvas_origin.made_from(store, [found.get('title'), group, *(titles.get(row['card']) for row in rows)]):
                result = await asyncio.to_thread(open_in_edit, edit_projects(), canvas, title, rows, skipped, press,
                                                 lambda keys: comfy_editor.sources(output, keys))
        except JobError as error:
            return refused(error)
        if result['project'] is None:
            return reply(dict(error='nothing_to_edit', message='No card in this sequence has a saved video.',
                              skipped=result['skipped']), 409)
        return reply(result, 201 if result['created'] else 200)

    async def card_of(request):
        """The canvas's document and the card the path names (removed cards are not found)."""
        canvas, identity = request.match_info['id'], request.match_info['card']
        found = await asyncio.to_thread(store.get, canvas)
        card = next((c for c in _cards(found['document']) if c['id'] == identity), None)
        if card is None:
            raise CanvasError('not_found', 'The card does not exist.', path='/card')
        return canvas, found, card

    async def views_of(refs):
        refs = {ref for ref in refs if isinstance(ref, str) and ref.startswith('job:')}
        return (await asyncio.to_thread(canvases.resolve, refs) or {}) if refs else {}

    # The same as a sequence's, for one shot card or one plugin node's: a new edit with its current version, never added to another.
    @routes.post(PREFIX + '/canvases/{id}/cards/{card}/edit')
    @guarded(True)
    async def card_edit(request, body):
        key = body.get('key')
        if not isinstance(key, str) or not 0 < len(key) <= 128:
            raise CanvasError('invalid', 'an idempotency key of 1-128 characters', path='/key')
        canvas, found, card = await card_of(request)
        version = current_version(card)
        rows, skipped = card_rows(found['document'], card['id'], await views_of([version and version.get('ref')]))
        title = edit_name(canvas=found.get('title') or '', shots=[card.get('title') or ''])
        from . import comfy_editor
        output = root()
        try:
            with canvas_origin.made_from(store, [found.get('title'), card.get('title')]):
                result = await asyncio.to_thread(open_in_edit, edit_projects(), canvas, title, rows, skipped,
                                                 ('card:' + card['id'], key), lambda keys: comfy_editor.sources(output, keys))
        except JobError as error:
            return refused(error)
        if result['project'] is None:
            return reply(dict(error='nothing_to_edit', message='The card has no saved video.', skipped=result['skipped']), 409)
        return reply(result, 201 if result['created'] else 200)

    # A frame of the card's video, kept as a picture: {at: seconds into the video, or null for the last frame}.
    @routes.post(PREFIX + '/canvases/{id}/cards/{card}/frame')
    @guarded(True)
    async def card_frame(request, body):
        at = body.get('at')
        if at is not None and (isinstance(at, bool) or not isinstance(at, (int, float)) or not 0 <= at <= MAX_AT):
            raise CanvasError('invalid', 'seconds into the video (0 to 86400), or null for the last frame', path='/at')
        canvas, found, card = await card_of(request)
        ref = saved_ref(shown_ref(card), await views_of([shown_ref(card)]))
        if not ref:
            return reply(dict(error='no_video', message='The card has no saved video yet.'), 409)
        try:
            path = await asyncio.to_thread(video_file, ref, root(), input_root())
        except FileNotFoundError:
            return reply(dict(error='missing', message='The video file is gone.'), 409)
        if path is None:
            return reply(dict(error='no_video', message='The card does not show a video.'), 409)
        from .editor_export import store_picture
        try:
            pixels, number = await asyncio.to_thread(read_frame, path, None if at is None else float(at))
        except (FileNotFoundError, IndexError):
            return reply(dict(error='missing', message='The video has no frame to keep.'), 409)
        saved = await asyncio.to_thread(store_picture, pixels)
        return reply(dict(ref='image:' + saved['name'], frame=number, width=saved['width'], height=saved['height']), 201)

    @routes.post(PREFIX + '/productions/{production}/canvas')
    @guarded(True)
    async def production_canvas(request, body):
        try:
            saving = body.get('canvas') if isinstance(body.get('canvas'), str) else None
            result = await asyncio.to_thread(dramas.open, request.match_info['production'], saving)
        except JobError as error:
            return refused(error)
        return reply(result, 201 if result['created'] else 200)

    def press_key(body):
        key = body.get('key')
        if not isinstance(key, str) or not 0 < len(key) <= 128:
            raise CanvasError('invalid', 'an idempotency key of 1-128 characters', path='/key')
        return key

    @routes.get(PREFIX + '/productions/{production}/film')
    @guarded(False)
    async def production_film(request, body):
        try:
            return reply(await asyncio.to_thread(dramas.film, request.match_info['production']))
        except JobError as error:
            return refused(error)

    @routes.post(PREFIX + '/productions/{production}/join')
    @guarded(True)
    async def production_join(request, body):
        name = body.get('name')
        if name is not None and (not isinstance(name, str) or not name.strip()):
            raise CanvasError('invalid', 'what the joined film is called', path='/name')
        name, key = name and ' '.join(name.split()), press_key(body)

        def join():
            canvas_origin.named(name)       # the assistant reads it, among the tasks and the videos
            return dramas.join(request.match_info['production'], key, name)
        try:
            return reply(await asyncio.to_thread(join))
        except JobError as error:
            return refused(error)

    @routes.get(PREFIX + '/productions/{production}/shots/{shot}')
    @guarded(False)
    async def production_shot(request, body):
        try:
            return reply(await asyncio.to_thread(dramas.shot, request.match_info['production'], request.match_info['shot']))
        except JobError as error:
            return refused(error)

    @routes.post(PREFIX + '/productions/{production}/shots/{shot}/reshoot')
    @guarded(True)
    async def production_reshoot(request, body):
        cut = body.get('cut', False)
        if not isinstance(cut, bool):
            raise CanvasError('invalid', 'true or false', path='/cut')
        try:
            return reply(await asyncio.to_thread(dramas.reshoot, request.match_info['production'], request.match_info['shot'],
                                                 press_key(body), cut=cut))
        except JobError as error:
            return refused(error)

    @routes.post(PREFIX + '/productions/{production}/shots/{shot}/choose')
    @guarded(True)
    async def production_choose(request, body):
        try:
            return reply(await asyncio.to_thread(dramas.choose, request.match_info['production'], request.match_info['shot'],
                                                 body.get('version'), press_key(body)))
        except JobError as error:
            return refused(error)

    def number(request, name, default, low, high):
        raw = request.query.get(name)
        if raw is None or raw == '':
            return default
        if not raw.isdigit() or not low <= int(raw) <= high:
            raise CanvasError('invalid', 'a whole number from %d to %d' % (low, high), path='/' + name)
        return int(raw)

    def text(request, name, most=200):
        value = request.query.get(name) or None
        if value is not None and len(value) > most:
            raise CanvasError('invalid', 'text of up to %d characters' % most, path='/' + name)
        return value

    def input_root():
        if output_root is not None:
            return Path(output_root).parent / 'input'
        from . import host
        return host.folders().get_input_directory()

    @routes.get(PREFIX + '/shelves/works')
    @guarded(False)
    async def shelf_works(request, body):
        kind = request.query.get('kind') or 'video'
        limit = number(request, 'limit', SHELF_PAGE, 1, SHELF_MOST)
        if kind == 'image':
            page = await asyncio.to_thread(images_page, input_root(), offset=number(request, 'before', 0, 0, 10**7), limit=limit)
            page['next'] = None if page['next'] is None else str(page['next'])
            return reply(page)
        if kind == 'all':
            # The rail's All: videos and pictures together by when each was made (all_page).
            try:
                page = await asyncio.to_thread(all_page, root(), input_root(), before=request.query.get('before') or None, limit=limit,
                                               q=text(request, 'q'))
            except ValueError:
                raise CanvasError('invalid', 'a cursor from the previous page', path='/before') from None
            return reply(page)
        if kind != 'video':
            raise CanvasError('invalid', 'video, image or all', path='/kind')
        favorite = request.query.get('favorite')
        if favorite not in (None, '', 'true', 'false'):
            raise CanvasError('invalid', 'true or false', path='/favorite')
        try:
            page = await asyncio.to_thread(works_page, root(), before=request.query.get('before') or None, limit=limit,
                                           favorite=None if not favorite else favorite == 'true', q=text(request, 'q'))
        except ValueError:
            raise CanvasError('invalid', 'a cursor from the previous page', path='/before') from None
        return reply(page)

    @routes.get(PREFIX + '/shelves/cast')
    @guarded(False)
    async def shelf_cast(request, body):
        kind = request.query.get('kind') or None
        if kind is not None and kind not in CAST_KINDS:
            raise CanvasError('invalid', ', '.join(CAST_KINDS), path='/kind')
        page = await asyncio.to_thread(cast_page, getattr(jobs(), 'cast', None), kind=kind, q=text(request, 'q'),
                                       offset=number(request, 'before', 0, 0, 10**7),
                                       limit=number(request, 'limit', SHELF_MOST, 1, SHELF_MOST))
        page['next'] = None if page['next'] is None else str(page['next'])
        return reply(page)

    @routes.get(PREFIX + '/shelves/media')
    @guarded(False)
    async def shelf_media(request, body):
        kind = request.query.get('kind') or None
        if kind is not None and kind not in ('video', 'audio'):
            raise CanvasError('invalid', 'video or audio', path='/kind')
        page = await asyncio.to_thread(media_page, root(), kind=kind, offset=number(request, 'before', 0, 0, 10**7),
                                       limit=number(request, 'limit', SHELF_PAGE, 1, SHELF_MOST))
        page['next'] = None if page['next'] is None else str(page['next'])
        return reply(page)

    @routes.get(PREFIX + '/shelves/material')
    @guarded(False)
    async def shelf_materials(request, body):
        kind = request.query.get('kind') or None
        if kind is not None and kind not in MATERIAL_KINDS:
            raise CanvasError('invalid', ', '.join(MATERIAL_KINDS), path='/kind')
        limit = number(request, 'limit', SHELF_PAGE, 1, SHELF_MOST)
        try:
            page = await asyncio.to_thread(materials_page, root(), input_root(), cast=getattr(jobs(), 'cast', None), places=places,
                                           resolve=canvases.resolve, kind=kind, q=text(request, 'q'),
                                           before=request.query.get('before') or None, limit=limit)
        except ValueError:
            raise CanvasError('invalid', 'a cursor from the previous page', path='/before') from None
        return reply(page)

    def own_upload(body):
        ref = body.get('ref')
        if not isinstance(ref, str) or not own_picture(ref) or not request_paths.own_input(ref.partition(':')[2]):
            raise CanvasError('invalid', 'a picture brought in, as input:<path>', path='/ref')
        return ref.partition(':')[2]

    def unreadable():
        return reply(dict(error='unreadable', message='The list of kept pictures is damaged, so nothing in it was changed.'), 409)

    @routes.post(PREFIX + '/shelves/material')
    @guarded(True)
    async def material_kept(request, body):
        relative, name = own_upload(body), body.get('name') or ''
        if not isinstance(name, str):
            raise CanvasError('invalid', 'the name to list it by', path='/name')
        try:
            await asyncio.to_thread(canvas_materials.keep, root(), input_root(), relative, name)
        except FileNotFoundError:
            return reply(dict(error='missing', message='The picture file is gone.'), 409)
        except ValueError:
            return unreadable()
        return reply(dict(ref='input:' + relative))

    @routes.post(PREFIX + '/shelves/material/remove')
    @guarded(True)
    async def material_out(request, body):
        relative = own_upload(body)
        try:
            await asyncio.to_thread(canvas_materials.take_out, root(), relative)
        except ValueError:
            return unreadable()
        return reply(dict(ref='input:' + relative))

    # On the loop the host serves on (host.background): FreeVideo's own page service makes that loop only when it starts,
    # after this registers. A loop asked for here is none yet, and an open film canvas would never show a finished shot.
    from . import host
    host.background(server, dramas.watch, done=lambda task: bridge.update(follower=task))
    return bridge

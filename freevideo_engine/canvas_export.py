"""Export cards of a canvas as one .zip (canvas item 24).

What a card exports is the file its current version shows (its object view's video, picture or sound), as the page
plays it from /view: a file under ComfyUI's output or input folder. A plugin node's card also exports what it made that
no version holds: the other sounds on it, a GIF, its words as a .txt (made_beside). A card with nothing to export (no
result yet, a failed or running one, a text card, an import that has only a preview) is left out and named with its reason.

The files go in the order they sit on the canvas, top to bottom and then left to right, named "{nn} {title}.{ext}",
with manifest.json saying what each one is. An export leaves this machine, so like every download it has no prompt in
it: the manifest names none (nor does a file name: a card with no title of its own is named by its kind, a number
before it), and a video that carries its prompt and workflow goes as a copy without them. The zip is written while it is sent (stored, not compressed: video and
pictures are compressed already), never whole in memory, so an export holds any number of cards and bytes.
An export names cards, or particular versions of them (item 14's review: several versions of one card); several
versions of one card are told apart by the version after the title, and a version's review mark (its `flag` in the
document) goes in the manifest.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import threading
from urllib.parse import parse_qs, urlsplit
import zipfile

from .keep_awake import awake_for

CHUNK = 1024 * 1024

_UNSAFE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]+')


class ExportError(Exception):
    def __init__(self, code, message, **fields):
        super().__init__(message)
        self.code, self.fields = code, fields


def safe_name(text, fallback, *, most=80):
    """A file name part from a title: no path separators, control or reserved characters, no dots or spaces at the
    ends, at most `most` characters; `fallback` when nothing is left."""
    value = _UNSAFE.sub(' ', text or '')
    value = re.sub(r'\s+', ' ', value).strip(' .')
    return value[:most].rstrip(' .') or fallback


def served_file(url, roots):
    """The file a /view address names (filename, subfolder, type output|input), inside that root; None otherwise."""
    if not isinstance(url, str):
        return None
    parts = urlsplit(url)
    if parts.path != '/view':
        return None
    query = parse_qs(parts.query)
    root = roots.get((query.get('type') or [''])[0])
    name, folder = (query.get('filename') or [''])[0], (query.get('subfolder') or [''])[0]
    if root is None or not name:
        return None
    base = Path(root).resolve()
    path = (base / folder / name).resolve()
    if base not in path.parents or not path.is_file() or path.is_symlink():
        return None
    return path


def current_ref(card):
    versions = {v.get('id'): v.get('ref') for v in card.get('versions') or () if isinstance(v, dict)}
    return versions.get(card.get('current')) if card.get('current') in versions else card.get('ref')


def version_ref(card, version):
    """The object of one version of a card (None: its current one, else its own); None when it has no such version."""
    if version is None:
        return current_ref(card)
    return next((v.get('ref') for v in card.get('versions') or () if isinstance(v, dict) and v.get('id') == version), None)


def chosen_items(document, items):
    """[(card id, version or None)] of `items` ([{card, version?}]; None: every card's current version) that name a
    card of the canvas, each once."""
    table = cards_of(document)
    if items is None:
        return [(identity, None) for identity in table]
    if not isinstance(items, list):
        raise ExportError('invalid_items', 'items: a list of {card, version?}.')
    found, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get('card'), str) or not isinstance(item.get('version', ''), str):
            raise ExportError('invalid_items', 'items: a list of {card, version?}.')
        key = (item['card'], item.get('version'))
        if item['card'] in table and key not in seen:
            seen.add(key)
            found.append(key)
    return found


def version_flag(card, version):
    """A version's review mark (item 14: 'pick' or 'reject'), kept on the version in the document; None without one."""
    flag = next((v.get('flag') for v in card.get('versions') or () if isinstance(v, dict) and v.get('id') == version), None)
    return flag if isinstance(flag, str) and flag else None


def cards_of(document):
    table = document.get('cards') or {}
    return dict(table) if isinstance(table, dict) else {c['id']: c for c in table}


KIND_NAMES = {'video': 'Video', 'image': 'Picture', 'sound': 'Sound', 'audio': 'Sound'}


# The parts of a card that hold what somebody wrote for the model, wherever in the document they are.
WRITTEN = {'prompt', 'words', 'told', 'line', 'text', 'action', 'idea'}
RUN, RUN_CJK = 4, 6     # words, or letters of a script without spaces, that a title may not share in a row with any prompt or script
MADE = ' \u00b7 '       # the page names a frame or a larger copy after the title shown, often a prompt's start (app/src/grow/tools.tsx)
_CJK = '\u3040-\u30ff\u3400-\u9fff'
_WORD = re.compile('[%s]|[^\\W%s]+' % (_CJK, _CJK))     # in a script without spaces each letter counts
_SHOWCASE_CARD = re.compile(r's\d{4}')      # the first canvas's cards (canvas_objects.showcase_document)


def _words(text):
    return tuple(_WORD.findall(text.casefold()))


def _size(title):
    return RUN_CJK if re.search('[%s]' % _CJK, title) else RUN


def _runs(text, size):
    words = _words(text)
    return {tuple(words[at:at + size]) for at in range(len(words) - size + 1)}


def _strings(value):
    if isinstance(value, str):
        return [value]
    inner = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return [text for one in inner for text in _strings(one)]


def _written(value):
    from .canvas_store import is_node
    found, stack = set(), [value]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            found.update(text for key, text in value.items() if key in WRITTEN and isinstance(text, str))
            if is_node(value):      # each plugin has names of its own for what somebody wrote
                found.update(_strings(value.get('settings')))
            stack += value.values()
        elif isinstance(value, list):
            stack += value
    return found


class Titles:
    """The titles to send out. No words of a prompt or a script go with them: a title that may hold some, from now or from
    when it was made, is left out, and the file is named by its kind. A title of a few words is a name, though the prompt
    has them too ("Fox"), unless it is the whole of a prompt."""

    def __init__(self, document, roots):
        self.output = roots.get('output')
        titles = {(card.get('title') or '') for card in cards_of(document).values()}
        wanted = set().union(*(_runs(title, _size(title)) for title in titles))
        self.elsewhere = {run for text in _written(document) for size in (RUN, RUN_CJK) for run in wanted & _runs(text, size)} if wanted else wanted

    def of(self, card, view, ref):
        """The title of a card whose `ref` is shown as `view`; '' for none."""
        title, shown = (card.get('title') or '').strip(), (view.get('title') or '').strip()
        if not title:       # a saved or a running work is titled by its prompt, a file by its own name
            return '' if ref.startswith(('work:', 'job:')) else shown
        if ref.startswith(('input:', 'import:')) and shown in (title, title.rpartition('.')[0]):
            return title
        # Titles the program makes from the words of a shot or a prompt, which may have been others then.
        if (MADE in title or (card.get('settings') or {}).get('drama') or str(card.get('ref') or '').startswith('shot:')
                or card.get('type') == 'shot' and _SHOWCASE_CARD.fullmatch(card['id'])):
            return ''
        size, words = _size(title), _words(title)
        runs = _runs(title, size)       # none for a title of a few words
        if not words or runs & self.elsewhere:
            return ''
        found, gone = self.prompts(card)
        texts = _written(card) | found | ({shown} if ref.startswith('work:') else set())
        # The prompt of a video that is gone went with it: a longer title may be from there.
        return '' if runs and gone or any(words == _words(text) or runs & _runs(text, size) for text in texts) else title

    def prompts(self, card):
        """What the card's saved videos were made from, as sent and as typed; whether one of them is gone."""
        from .comfy_library import prompt_text, typed_prompt
        found, gone = set(), False
        for version in card.get('versions') or ():
            ref = version.get('ref') if isinstance(version, dict) else None
            if isinstance(ref, str) and ref.startswith('work:'):
                try:
                    sent = prompt_text(self.output, ref[5:]) or ''
                    found |= {sent, typed_prompt(self.output, ref[5:], sent, letters=None) or ''}
                except FileNotFoundError:
                    gone = True
                except (OSError, ValueError, TypeError):
                    continue
        return found, gone


def made_beside(card, version, ref, nodes=None):
    """[(output, a reference, {file} or {text})]: what a plugin node's card shows of the run it made `ref` in that is not that
    version itself. Not what came down as cards of their own, a mask, or a note about the result. `nodes`: the plugin nodes there are
    (canvas_nodes); where the card's is not among them, all it made is its result when it has no version."""
    from . import canvas_nodes
    from .canvas_objects import ref_kind
    from .canvas_store import is_node, results
    if not is_node(card) or version is not None and ref is None:
        return []
    node = canvas_nodes.declared(card, nodes)
    main, down, found = canvas_nodes.main_output(node) if node else None, results(card).get('made', {}), []
    for port, value in canvas_nodes.run_shown(card, ref).items():
        result = port == main['name'] if main else ref is None
        for item in () if port in down else canvas_nodes.as_list(value):
            words = canvas_nodes.text_of(item)
            shown = result and bool(words.strip()) if words is not None else (
                canvas_nodes.is_file(item) or result and isinstance(value, list) or ref is not None and ref_kind(item) == 'audio')
            if shown and item != ref:
                found.append((port, item))
    return found


def asked_refs(document, items, nodes=None):
    """The references whose views plan() reads."""
    table, found = cards_of(document), []
    for identity, version in chosen_items(document, items):
        ref = version_ref(table[identity], version)
        found += [one for one in (ref, *(item for _, item in made_beside(table[identity], version, ref, nodes))) if one and isinstance(one, str)]
        if version is not None:  # what its number is told from (numbers)
            found += [one for one in versions_of(table[identity]).values() if one and isinstance(one, str)]
    return list(dict.fromkeys(found))


def versions_of(card):
    return {v['id']: v.get('ref') for v in card.get('versions') or () if isinstance(v, dict) and v.get('id')}


def numbers(card, views):
    """{version: the number the page gives it} (app/src/core/counted.ts): one that failed, or was stopped with nothing there, has none."""
    def nothing(view):
        return view.get('state') in ('failed', 'cancelled') and not (view.get('video') or view.get('image') or view.get('audio'))
    made = [version for version, ref in versions_of(card).items() if not nothing(views.get(ref) or {})]
    return {version: number for number, version in enumerate(made, 1)}


def view_file(view, roots):
    return served_file(view.get('video') or view.get('image') or view.get('audio'), roots)


def kept(relative, roots):
    """The file a plugin's node kept for its card (a GIF), or None: only what canvas_store lets a card name and the queue kept itself."""
    from .canvas_store import is_kept_file
    from .plugin_node_queue import kept_file
    return kept_file(relative, roots['output']) if is_kept_file(relative) and roots.get('output') else None


def plan(document, items, views, roots, nodes=None):
    """(entries, skipped): what an export of `items` holds, in canvas order (top to bottom, then left to right; a card's
    versions in its own order). entries: [{card, version, flag (the version's review mark), file, path, bytes, view, ref, title,
    output (the node's, of what it made beside the version), text (its words, which have no path)}]; skipped:
    [{card, version?, reason}] with reason no_result | not_ready | no_file."""
    table = cards_of(document)
    chosen = chosen_items(document, items)
    rect = lambda c: table[c].get('rect') or {}
    places, titles = {}, Titles(document, roots)

    def order(card, version):  # a card may hold any number of versions: read its list once
        if card not in places:
            places[card] = {v.get('id'): n for n, v in enumerate(table[card].get('versions') or ())}
        return places[card].get(version, -1)
    chosen.sort(key=lambda item: (rect(item[0]).get('y', 0), rect(item[0]).get('x', 0), item[0], order(item[0], item[1])))
    found, skipped = [], []
    for identity, version in chosen:
        card = table[identity]
        ref = version_ref(card, version)
        view = views.get(ref) if ref else None
        mark = dict(card=identity, **({'version': version} if version is not None else {}))
        reason = 'no_result' if not view else 'not_ready' if view.get('state') != 'done' else None
        files = [] if reason else [dict(path=view_file(view, roots), view=view, ref=ref)]
        for output, item in made_beside(card, version, ref, nodes):
            if isinstance(item, str):
                seen = views.get(item) or {}
                files.append(dict(output=output, path=view_file(seen, roots), view=seen, ref=item))
            elif 'text' in item:
                files.append(dict(output=output, path=None, view={}, ref=None, text=item['text'].encode('utf-8', 'replace')))
            else:
                files.append(dict(output=output, path=kept(item['file'], roots), view={}, ref=None))
        here = [file for file in files if file['path'] is not None or 'text' in file]
        if not here:
            skipped.append(dict(mark, reason='no_file' if files else reason))
            continue
        shown = version if version is not None else card.get('current')
        found += [dict(file, card=identity, version=shown, flag=version_flag(card, shown),
                       bytes=len(file['text']) if 'text' in file else file['path'].stat().st_size,
                       title=titles.of(card, view or file['view'], (ref if view else file['ref']) or '')) for file in here]
    together = Counter((e['card'], e['version']) for e in found)
    several = {card for card, count in Counter(card for card, _ in together).items() if count > 1}
    counted = {card: numbers(table[card], views) for card in several}
    digits = max(2, len(str(len(found))))
    taken = set()
    for number, entry in enumerate(found, 1):
        stem = '%0*d %s' % (digits, number, safe_name(entry['title'], KIND_NAMES.get(entry['view'].get('kind'), 'Card')))
        if entry['card'] in several and entry['version']:
            number_of = counted[entry['card']]
            stem += ' v%d' % number_of[entry['version']] if entry['version'] in number_of else ' ' + safe_name(entry['version'], '')
        if together[entry['card'], entry['version']] > 1 and entry.get('output'):
            stem += ' ' + safe_name(entry['output'], '')
        suffix = '.txt' if 'text' in entry else entry['path'].suffix.lower()
        name = stem + suffix
        while name.lower() in taken:  # two titles that clean to the same name (never after the number, kept safe)
            stem += '_'
            name = stem + suffix
        taken.add(name.lower())
        entry['file'] = name
    return found, skipped


def manifest(canvas, title, entries, skipped, document, *, now=None):
    """What the zip holds, for a person or a tool reading it later."""
    table = cards_of(document)
    files = []
    for entry in entries:
        card, view = table[entry['card']], entry['view']
        files.append({key: value for key, value in dict(
            file=entry['file'], card=entry['card'], title=entry['title'] or None, type=card.get('type'),
            version=entry['version'], output=entry.get('output'), ref=entry['ref'], flag=entry.get('flag'), seconds=view.get('seconds'), width=view.get('width'), height=view.get('height'), bytes=entry['bytes']).items()
            if value is not None})
    when = (now or datetime.now(timezone.utc)).isoformat(timespec='seconds')
    return dict(format='freevideo.canvas.export', version=1, canvas=canvas, title=title, exported_at=when, files=files,
                skipped=skipped)


class _Pipe:
    """A file-like sink for zipfile that hands what it is given to `send` in chunks (no seeking: zipfile then writes
    data descriptors after each file)."""

    def __init__(self, send):
        self.send, self.buffer, self.written = send, bytearray(), 0

    def write(self, data):
        self.buffer += data
        self.written += len(data)
        if len(self.buffer) >= CHUNK:
            self.flush()
        return len(data)

    def tell(self):
        return self.written

    def flush(self):
        if self.buffer:
            self.send(bytes(self.buffer))
            self.buffer = bytearray()

    def seekable(self):
        return False


@contextmanager
def without_prompt(path, settings=None):
    """The file to send for `path`: itself, or a copy without the prompt and workflow, deleted afterwards. `settings`: the
    text a copy asked for with its settings carries (film_settings.py); one it cannot be written into goes without."""
    from .comfy_metadata import stripped_copy, without_graph
    copy = path.with_name('.download-' + os.urandom(16).hex() + path.suffix.lower())
    try:
        sent = None
        if settings is not None:
            try:
                sent = stripped_copy(path, copy, settings=settings)
            except Exception:  # noqa: BLE001 - the video itself goes all the same
                logging.getLogger(__name__).warning('[FreeVideo] A video went into a canvas export without its settings.', exc_info=True)
        yield sent or without_graph(path, copy)
    finally:
        copy.unlink(missing_ok=True)


def with_settings(entries, output_root):
    """Notes on each saved video what a copy of it with its settings carries (entry['settings'], a text), and answers what
    the confirmation says: {carry, no_prompt, no_settings}, as the library's own download does; {} when none can."""
    from . import film_settings
    from .comfy_library import download_settings
    found = dict(carry=0, no_prompt=0, no_settings=0)
    for entry in entries:
        ref = entry['ref'] or ''
        if entry['path'].suffix.lower() != '.mp4' or not ref.startswith('work:'):
            continue
        told = download_settings(output_root, ref[5:])
        if told is None:
            continue
        found['carry'] += 1
        found['no_settings'] += not told['settings']
        found['no_prompt'] += told['settings'] and not told['prompt']
        if told['settings']:
            entry['settings'] = film_settings.text_of(film_settings.settings_of(output_root, ref[5:]))
    return found if found['carry'] else {}


def write_zip(entries, info, send, *, stopped=lambda: False, settings=False):
    """Write the export to `send(bytes)`: the files in order, then manifest.json. `stopped()` ends it early (the page
    went away). A file whose copy without the prompt cannot be made is left out and named in the manifest."""
    from .comfy_metadata import remove_leftovers
    remove_leftovers(entry['path'].parent for entry in entries if entry['path'] is not None)
    pipe = _Pipe(send)
    sizes, left = {}, []
    # The canvas's recipe (canvas_recipe; asked for with the export), written into each picture and video it fits.
    recipe = info.pop('recipe', None)
    if recipe is not None:
        info['recipe'] = True
    with zipfile.ZipFile(pipe, 'w', compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
        for entry in entries:
            if stopped():
                return
            if 'text' in entry:
                archive.writestr(zipfile.ZipInfo(entry['file'], date_time=datetime.now().timetuple()[:6]), entry['text'])
                continue
            member = zipfile.ZipInfo(entry['file'], date_time=_stamp(entry['path']))
            member.compress_type = zipfile.ZIP_STORED
            started = False
            try:
                with without_prompt(entry['path'], entry.get('settings') if settings else None) as path:
                    started = True
                    with open(path, 'rb') as source, archive.open(member, 'w', force_zip64=True) as target:
                        place = _recipe_place(source, path) if recipe is not None else None
                        room, sent = place[1] if place else None, 0   # bytes before the recipe's place; bytes written
                        while True:
                            block = source.read(CHUNK if room is None else min(CHUNK, room))
                            if not block or stopped():
                                if place and room == 0 and not stopped():
                                    from .canvas_recipe import wrap
                                    block = wrap(place[0], recipe)
                                    target.write(block)
                                    sent += len(block)
                                    place, room = None, None
                                    continue
                                break
                            target.write(block)
                            sent += len(block)
                            if room is not None:
                                room -= len(block)
                        sizes[entry['file']] = sent
            except Exception:
                if started or not entry['path'].is_file():
                    raise
                logging.getLogger(__name__).warning('[FreeVideo] A video was left out of a canvas export: no copy without its prompt.', exc_info=True)
                left.append(entry)
        archive.writestr('manifest.json', json.dumps(_as_sent(info, sizes, left), ensure_ascii=False, indent=2))
    pipe.flush()


def _as_sent(info, sizes, left):
    """The manifest of what went in: the bytes sent, and the files left out while sending with their reason."""
    names = {entry['file'] for entry in left}
    return dict(info, files=[dict(f, bytes=sizes.get(f['file'], f['bytes'])) for f in info.get('files', ()) if f['file'] not in names],
                skipped=[*info.get('skipped', ()), *(dict(card=e['card'], version=e['version'], reason='no_copy') for e in left)])


def _recipe_place(source, path):
    """Where the recipe goes in the open file `source` (canvas_recipe.placement), its position left at the start."""
    from .canvas_recipe import placement
    size = path.stat().st_size
    if size < 24:
        return None
    head = source.read(16)
    source.seek(size - 12)
    tail = source.read(12)
    source.seek(0)
    return placement(head, tail, size, path.suffix)


def _stamp(path):
    when = datetime.fromtimestamp(path.stat().st_mtime)
    return (max(1980, when.year), when.month, when.day, when.hour, when.minute, when.second)


def zip_name(name, title, now=None):
    """The download's name: the page's own (the canvas's name and the date, in its language), else the canvas's title
    and the date; always ending .zip."""
    day = (now or datetime.now()).strftime('%Y-%m-%d')
    stem = safe_name(name or '', '') or '%s %s' % (safe_name(title or '', 'Canvas'), day)
    return stem if stem.lower().endswith('.zip') else stem + '.zip'


def stream(entries, info, loop, queue, *, settings=False):
    """Write the zip on a worker thread, its chunks put on the loop's `queue` (an asyncio.Queue with a maxsize: the
    thread waits while the page has not taken the last ones, so the zip is never held whole); None ends it, an
    Exception says it failed. Returns an Event that stops the thread (the page went away)."""
    import asyncio
    stopped = threading.Event()

    def put(item):
        while not stopped.is_set():
            waiting = asyncio.run_coroutine_threadsafe(queue.put(item), loop)
            try:
                waiting.result(timeout=1)
                return
            except TimeoutError:
                if not waiting.cancel():  # it went in just as the wait ended: not again
                    return

    def work():
        try:
            write_zip(entries, info, put, stopped=stopped.is_set, settings=settings)
            put(None)
        except Exception as error:  # noqa: BLE001 - told to the route, which ends the download
            put(error)

    threading.Thread(target=awake_for('export', work), name='canvas-export', daemon=True).start()
    return stopped

"""Moving an ordinary film or picture into the private folder and out again.

In: everything of it that is worth keeping is sealed, read back from the disk and compared; then the ordinary film goes as a
film deleted for good does, with its records and small pictures (comfy_library.delete_video). Cut off in between, both are
there, never none. What was on the disk unsealed until then may still be found with special tools; only a film made privately
was never there.

Out: the ordinary film is written, read back and compared, and only then listed; then the sealed one is removed.

A picture goes the same way: with its record (the words it was made from), the model's name and the pictures it was made from
(image_gen.service.works_deleted removes what the library knew of it). Sounds are not moved yet.
"""
import contextlib
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import uuid

from . import comfy_library as library, private_vault as vaults
from .long_paths import io_path
from .private_folder import FILE, Refused

# What of a film's folder goes along, besides the film: what was asked for and what it was made from. Not its logs, measurements
# and working files.
KEPT = re.compile(r'video-10bit\.mp4|prompt\.txt|workflow\.json|comfy-request\.json|video\.request\.json|media\.json|(?:first|last)\.png'
                  r'|reference-\d{2}\.(?:png|mp4|wav)|continuation-source\.safetensors|recipe(?:\.local)?\.json|prompt-rewrite\.json')
SUMMARY = 'video.request.json'      # with it the library lists a film: written last
PLACED = {'comfy-request.json', SUMMARY, 'recipe.json', 'recipe.local.json'}       # these say where the film is
MOST_WORDS = 64 << 20
RUN = re.compile('[0-9a-f]{32}')
MATERIAL = 'material/'      # after FILE: a file of the input folder, by its place there
MATERIAL_AGAIN = 600.
CODES = {'editor-in-use': 'edit_in_use', 'foreign-files': 'foreign_files', 'in-use': 'busy', 'continuation-in-use': 'busy'}


def _canvases(path, run):
    """Titles of the canvases that name the film; None for one without a title."""
    path = Path(path)
    if not path.is_file():
        return []
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)) as db:
        return [row[0] for row in db.execute('SELECT c.title FROM canvases c LEFT JOIN canvas_meta m ON m.canvas = c.id '
                                             'WHERE m.deleted_at IS NULL AND instr(c.document, ?) ORDER BY c.updated_at DESC', (run,))]


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for each in value.values() if isinstance(value, dict) else value:
            yield from _strings(each)


def _still_written(path, said):
    """Those of `said` (texts as they are written inside a document) that a canvas still has."""
    from .canvas_store import CanvasStore
    left = set(said)
    if path is None or not Path(path).is_file():
        return set()
    with contextlib.closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)) as db:
        there = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table, _, words in CanvasStore._WORDS:
            for row in db.execute(f"SELECT {', '.join(words)} FROM {table}") if table in there else ():
                left = {text for text in left if not any(text in document for document in row if isinstance(document, str))}
    return set(said) - left


def _digest(stream):
    whole = hashlib.sha256()
    while data := stream.read(1 << 20):
        whole.update(data)
    return whole.digest()


PICTURES, ABOUT = 'freevideo-image/', 'picture.json'
KINDS = {'.png': 'image/png', '.jpg': 'image/jpeg', '.webp': 'image/webp', '.gif': 'image/gif'}
# What a picture's record may say (image_gen.service.work_record, and what a plugin's node and the page add to it).
SAID = ('origin', 'cast_name', 'prompt', 'prompt_hash', 'prompt_ref', 'source', 'plugin', 'node', 'title')


def _about(data):
    """(record, model, names of uploads) of what was kept beside a picture. Anybody with the disk can have sealed it: only what has its
    form is taken, and no name of it is a place before private_store said so."""
    try:
        value = json.loads(data)
        row, model, refs = value['record'], value['model'], value['refs']
    except (ValueError, KeyError, TypeError, RecursionError):
        return {}, None, []
    row = row if isinstance(row, dict) else {}
    record = {key: row[key] for key in SAID if isinstance(row.get(key), str)}
    if isinstance(row.get('reference_refs'), list) and all(isinstance(each, str) and re.fullmatch('[0-9a-f]{64}', each) for each in row['reference_refs']):
        record['reference_refs'] = row['reference_refs']
    return record, model if isinstance(model, str) else None, [each for each in refs if isinstance(each, str)] if isinstance(refs, list) else []


class Moves:
    def __init__(self, folder, output, *, queue=lambda: None, canvases=lambda: None, inputs=lambda: None, images=lambda: None):
        """`output()`: ComfyUI's output folder; `queue()`: its queue; `canvases()`: the file the canvases are in; `inputs()`: where
        the uploads are and what may use them (private_refs.context); `images()`: the picture service, which keeps the pictures."""
        self.folder, self.output, self.queue, self.canvases, self.inputs, self.images = folder, output, queue, canvases, inputs, images
        self._material_turn = threading.RLock()
        self._material, self._material_at = set(), 0.       # uploads of films that went, still shown by a page or open elsewhere
        self._again = set()         # films some of whose files another program still had open
        self._parts = {}            # {a part of a long film, still where it was: the film}
        self._part_of = {}          # {any part removed: the film}
        self._pictures = set()      # pictures that went, of which the library or the output folder still has something

    def standing(self):
        """The identities of removed films of which something still stands on the disk: nobody sees them in the library any more."""
        return {self._part_of.get(each, each) for each in self._in_trash()} | set(self._parts.values()) | self._pictures

    def _in_trash(self):
        try:
            names = os.listdir(Path(self.output()).resolve() / 'FreeVideo' / library._TRASH)
        except OSError:
            return set()
        return {name[:10] + '/' + name[11:43] for name in names if library._TRASH_NAME.fullmatch(name)}

    def remove_left(self, known=()):
        """Tried again now and then, and at every start (comfy_library.finish_deleted): the page says until then that it stands."""
        for part, film in list(self._parts.items()):
            self._remove_part(part, film)
        for name in list(self._pictures):
            self._forget_picture(name)
        self._again.update({each for each in self._in_trash() if self._part_of.get(each, each) in known} if known else ())
        if self._again:
            if self._again & self._in_trash():
                library.finish_deleted(self.output())
            self._again &= self._in_trash()
        if self._material and not self._parts and not self._again and time.monotonic() - self._material_at > MATERIAL_AGAIN:
            self._remove_material(set())

    def _remove_part(self, part, film):
        """Of a long film that has gone. Whether anything of it is left; then it is tried again (remove_left)."""
        output, left = self.output(), []
        self._part_of[part] = film
        try:
            left = self._delete(output, library._video(output, part), part)
        except (FileNotFoundError, NotADirectoryError):
            pass
        except (OSError, ValueError):
            self._parts[part] = film
            return True
        self._parts.pop(part, None)
        return bool(left)

    def used(self, identity, parts=()):
        """Where the film is used: [{kind: canvas | edit | work, title}], `parts` of a long one in edits only: nothing else shows
        them. An OSError when that cannot be told."""
        from .comfy_editor import reference_edits
        output, run = self.output(), identity.split('/')[1]
        found = [dict(kind='edit', title=edit['name']) for each in (identity, *parts) for edit in reference_edits(output, each) if edit['where'] != 'version']
        try:
            found += [dict(kind='canvas', title=title) for title in _canvases(self.canvases(), run)] if self.canvases() else []
        except sqlite3.Error as error:
            raise OSError('The canvas file could not be read.') from error
        root = Path(output).resolve() / 'FreeVideo'
        for path in root.glob('*/*/comfy-request.json'):
            if path.parent.name == run:
                continue
            with contextlib.suppress(OSError, ValueError, AttributeError):
                state = json.loads(path.read_text(encoding='utf-8'))
                if any(isinstance(state.get(key), str) and run in state[key] for key in ('upscaled_preview', 'upscaled_work')):
                    found.append(dict(kind='work', title=None, id='%s/%s' % (path.parent.parent.name, path.parent.name)))
        return found

    def bring_in(self, identity, anyway=False):
        """{id, ok, work?, code?, used?} for the page; `code` says why not, or `original_left`: sealed, and the ordinary film
        could not be removed all the same."""
        try:
            return (self._picture_in if identity.startswith(PICTURES) else self._bring_in)(identity, anyway)
        except (vaults.Locked, vaults.KeysChanged):
            raise
        except library.DeleteRefused as error:
            return dict(id=identity, ok=False, code=CODES.get(error.reason, 'refused'))
        except FileNotFoundError as error:
            logging.warning('[FreeVideo] A work was not moved into the private folder: %s', type(error).__name__)
            return dict(id=identity, ok=False, code='gone')
        except vaults.Damaged:
            return dict(id=identity, ok=False, code='disk')     # it did not read back as it was written
        except OSError as error:
            logging.warning('[FreeVideo] A work was not moved into the private folder: %s', type(error).__name__)
            return dict(id=identity, ok=False, code='disk_full' if error.errno == 28 else 'disk')
        except ValueError as error:
            logging.warning('[FreeVideo] A work was not moved into the private folder: %s', type(error).__name__)
            return dict(id=identity, ok=False, code='gone')

    def _bring_in(self, identity, anyway):
        output = self.output()
        path = library._video(output, identity)
        root = Path(output).resolve() / 'FreeVideo'
        entry, linked = library._work_entry(root, identity)
        if linked or path.parent != entry or not library._plain(path):
            raise library.DeleteRefused('linked-folder')
        work = library.saved_work(output, identity)
        from .comfy_chain import segment_identities
        parts, left = segment_identities([identity]), []
        used = self.used(identity, parts)
        if any(each['kind'] == 'edit' for each in used):        # an edit would lose a clip: it is taken out there first
            return dict(id=identity, ok=False, code='edit_in_use', used=used)
        if work['preview'] and not anyway:      # its first pass does not go along: it could never be finished
            return dict(id=identity, ok=False, code='preview', used=used)
        if used and not anyway:
            return dict(id=identity, ok=False, code='used', used=used)
        if kept := library._foreign(entry):
            logging.info('[FreeVideo] A film with %d files of the person\'s own is not moved', len(kept))
            raise library.DeleteRefused('foreign-files')
        files = sorted(each for each in entry.iterdir() if KEPT.fullmatch(each.name) and library._plain(each) and each.is_file())
        before = self._state([path, *files])
        tokens, material, outside = self._named(files)
        sources = dict(video=(lambda: open(path, 'rb'), 'video/mp4'))
        with contextlib.suppress(Exception):        # one that cannot be decoded goes without a picture
            picture = library.thumbnail(output, identity, cached=True) or library._first_frame(path)
            sources['thumb'] = (lambda: io.BytesIO(picture), 'image/jpeg')
        for each in files:
            sources[FILE + each.name] = (lambda each=each: open(each, 'rb'), 'application/octet-stream')
        for relative, place in material.items():
            sources[FILE + MATERIAL + relative] = (lambda place=place: open(place, 'rb'), 'application/octet-stream')
        uploads, words = self._state(material.values()), [work['prompt'] or '']
        for each in files:
            if each.suffix == '.json' and each.stat().st_size <= MOST_WORDS:
                with contextlib.suppress(OSError, ValueError, RecursionError):
                    words.extend(_strings(json.loads(each.read_text(encoding='utf-8'))))

        def remove():
            if self._state([path, *files]) != before or self._state(material.values()) != uploads:
                raise library.DeleteRefused('in-use')
            left.extend(self._delete(output, path, identity))
            left.extend(part for part in parts if self._remove_part(part, identity))        # of a long video: nobody's once it is gone
        geometry = work['geometry']
        made = self.folder.move_in('film', work['prompt'] or '', sources, remove, favourite=work['favorite'], was=identity,
                                   name=library.prompt_title(output, identity) or '', width=geometry.get('width'), height=geometry.get('height'),
                                   seconds=geometry.get('seconds'), made_at=path_time(before))
        self._forget_english(words)
        self.folder.changed()
        if left:        # what still stands of the film names them itself: after it (remove_left)
            with self._material_turn:
                self._material |= tokens
        used = not left and self._remove_material(tokens)
        return dict(id=identity, ok=True, work=made, **(dict(code='original_left') if left else {}), **(dict(media_left=True) if used else {}),
                    **(dict(media_yours=True) if outside else {}), **self._along(material))

    def _forget_english(self, words):
        """The English kept for what was written for a work that went (prompt_english), where no canvas has the words any more."""
        from . import prompt_english
        try:
            prompt_english.memory().forget([json.dumps(text, ensure_ascii=False)[1:-1] for text in words if text], lambda said: _still_written(self.canvases(), said))
        except Exception as error:
            logging.warning('[FreeVideo] The English kept for a work that was moved stays: %s', type(error).__name__)

    def _named(self, files):
        """The uploads the film was made from: their tokens, {place in the input folder: path}, and whether it was made from other
        files there as well: the person's own, or a production's. Those are neither taken along nor removed, and that is said."""
        from . import private_refs
        context = self.inputs()
        if context is None:
            return set(), {}, False
        tokens, outside = set(), False
        for each in files:
            if each.suffix == '.json':
                text = private_refs._read_text(each)
                tokens |= private_refs.tokens(text)
                if each.name == 'comfy-request.json':
                    outside = self._names_others(text, context['input_root'])
        rows = private_refs.material(context['input_root'], tokens)
        return {(row['kind'], row['key']) for row in rows}, {row['path']: Path(context['input_root']) / row['path'] for row in rows}, outside

    @staticmethod
    def _names_others(text, input_root):
        from . import private_store
        base = os.path.realpath(input_root)
        try:
            named = {re.sub(r' \[input\]$', '', each) for each in _strings(json.loads(text)) if 0 < len(each) <= 1000 and '\0' not in each}
        except (ValueError, RecursionError):
            return False
        for each in named:
            path = os.path.realpath(os.path.join(base, *re.split(r'[\\/]', each)) if not os.path.isabs(each) else each)
            with contextlib.suppress(OSError, ValueError):
                if path.startswith(base + os.sep) and os.path.isfile(path):
                    found = private_store.classify(os.path.relpath(path, base).replace(os.sep, '/'))
                    if found is None or found[0] == 'agent':
                        return True
        return False

    def _remove_material(self, tokens):
        """Whether other works still use some of it. What only a page shows, or another program has open, is tried again
        (remove_left); after a restart the daily cleanup does it (private_refs.run_sweep)."""
        from . import private_refs
        with self._material_turn:
            wanted, self._material_at = tokens | self._material, time.monotonic()
            context = self.inputs()
            if not wanted or context is None:
                return False
            try:
                used, self._material = private_refs.release_now(context, wanted)
            except (OSError, ValueError) as error:       # a record that cannot be read may use any of it
                logging.warning('[FreeVideo] The uploads of a film that was moved stay for now: %s', type(error).__name__)
                self._material = wanted
                return True
            return bool(used & tokens)

    @staticmethod
    def _state(paths):
        return [(info.st_size, info.st_mtime_ns, info.st_ino) for info in map(os.stat, paths)]

    def _delete(self, output, path, identity):
        """What is left of the film. Raises only while the film is still where it was: afterwards the sealed one is all there is."""
        try:
            left = library.delete_video(output, identity, queue=self.queue())['left']
            if left:
                self._again.add(identity)
            return ['files'] * left
        except Exception as error:
            if os.path.lexists(io_path(path)):
                raise
            logging.warning('[FreeVideo] Removing a film that was moved: %s', type(error).__name__)
            self._again.add(identity)
            return ['files']

    # --- pictures

    def _picture_in(self, identity, anyway):
        from . import private_refs, private_store
        from .work_thumbnails import picture_thumbnail
        images, name = self.images(), identity.rpartition('/')[2]
        if images is None:
            raise FileNotFoundError(identity)
        path = images.history_path(identity)
        shown = KINDS.get(path.suffix)
        if not path.is_file() or shown is None:
            raise FileNotFoundError(identity)
        if cards := images.used_by_cards([identity]).get(identity):       # they keep no copy: the character would lose its picture
            return dict(id=identity, ok=False, code='card_uses', used=self._cards(images, identity, cards))
        try:
            used = [dict(kind='canvas', title=title) for title in _canvases(self.canvases(), name)] if self.canvases() else []
        except sqlite3.Error as error:
            raise OSError('The canvas file could not be read.') from error
        if used and not anyway:
            return dict(id=identity, ok=False, code='used', used=used)
        before, record, context = self._state([path]), images.records().get(name, {}), self.inputs()
        refs = private_store.owner('image:' + name, strict=True)['refs']
        rows = private_refs.material(context['input_root'], {private_store.classify(each) for each in refs}) if context is not None and refs else []
        material = {row['path']: Path(context['input_root']) / row['path'] for row in rows}
        about = json.dumps(dict(record=record, model=images.made_by(images.output_directory()).get(name), refs=refs), ensure_ascii=False).encode()
        sources, size = dict(picture=(lambda: open(path, 'rb'), shown)), (None, None)
        with contextlib.suppress(Exception):        # one that cannot be made smaller is shown as it is
            small, _, size = picture_thumbnail(images.input_directory(), identity)
            sources['thumb'] = (lambda: io.BytesIO(small), 'image/webp')
        sources[FILE + ABOUT] = (lambda: io.BytesIO(about), 'application/octet-stream')
        for relative, place in material.items():
            sources[FILE + MATERIAL + relative] = (lambda place=place: open(place, 'rb'), 'application/octet-stream')

        def remove():
            if self._state([path]) != before or images.used_by_cards([identity]):
                raise library.DeleteRefused('in-use')
            try:
                path.unlink()
            except PermissionError:        # Windows: another program shows it
                raise library.DeleteRefused('in-use') from None
            self._forget_picture(identity)
        made = self.folder.move_in('picture', record.get('prompt') or '', sources, remove, was=identity, width=size[0], height=size[1],
                                   made_at=path_time(before))
        self._forget_english([record.get('prompt')])
        self.folder.changed()
        left = any(os.path.lexists(io_path(place)) for place in material.values())
        return dict(id=identity, ok=True, work=made, **(dict(code='original_left') if identity in self._pictures else {}), **(dict(media_left=True) if left else {}), **self._along(material))

    @staticmethod
    def _along(material):
        """The media that stand no longer in the media folder, by their paths in it: the page that moved the work has its browser let go of
        what it kept of them (app/src/private/oldCopies.ts)."""
        gone = [relative for relative, place in material.items() if not os.path.lexists(io_path(place))]
        return dict(media=gone) if gone else {}

    @staticmethod
    def _cards(images, identity, names):
        """The characters, scenes and props that show a picture, so that the page can open one."""
        found = getattr(images, 'cards_showing', None)
        rows = found([identity]).get(identity, []) if found is not None else []
        return [dict(kind='card', title=row['name'], id=row['id'], cast=row['kind']) for row in rows] or [dict(kind='card', title=name) for name in names]

    def _forget_picture(self, identity):
        """What the library knew of a picture that went, and its copy in the output folder. What could not be written or removed just
        now is looked at again (remove_left)."""
        images, name = self.images(), identity.rpartition('/')[2]
        try:
            if os.path.lexists(io_path(images.history_path(identity))):
                self._pictures.discard(identity)        # another picture has the name now: moved out again
                return
            images.works_deleted([identity])
            copies = images.copy_directory_any()
            left = name in images.records(strict=True) or copies is not None and os.path.lexists(io_path(copies / name))
        except Exception as error:
            logging.warning('[FreeVideo] Removing what was known of a picture that was moved: %s', type(error).__name__)
            left = True
        (self._pictures.add if left else self._pictures.discard)(identity)

    def _write_picture(self, record):
        from . import private_refs, private_store
        from .image_gen.service import HISTORY_NAME, LEGACY_NAME
        images, each, was = self.images(), record['files'].get('picture'), record.get('was')
        end = next((end for end, kind in KINDS.items() if each is not None and kind == each['type']), None)
        if images is None or end is None:
            raise Refused('unsupported')
        name = was[len(PICTURES):] if isinstance(was, str) and was.startswith(PICTURES) else ''
        named = (HISTORY_NAME.fullmatch(name) or LEGACY_NAME.fullmatch(name)) and name.endswith(end)
        target = io_path(images.output_directory() / name) if named else None
        if target is None or os.path.lexists(target):
            target = io_path(images.output_path(named=True, suffix=end))
        about, written, context = record['files'].get(FILE + ABOUT), [], self.inputs()
        if about is not None and about['bytes'] > MOST_WORDS:
            raise ValueError('too large for what it is')
        if about is not None:
            with self.folder.vault.open(about['at']) as stream:
                said, model, refs = _about(stream.read())
        else:
            said, model, refs = {}, None, []
        said = said or (dict(origin='generate', prompt=record['prompt']) if record['prompt'] else {})
        said.setdefault('origin', 'generate')
        try:
            self._copy(each, target, written)
            self._put_material(record, written)
            with contextlib.suppress(OSError):
                os.utime(target, (record['made_at'],) * 2)
            vaults._settled(target.parent)
            images.note_record(target, said)
            images.note_model(target, model)
            if set(said) != {'origin'} and images.records(strict=True).get(target.name) != said:      # its words would be lost
                raise OSError('The record of a picture was not written')
            if context is not None and refs:
                private_refs.hold('image:' + target.name, [each for each in refs if private_store.classify(each)], input_root=context['input_root'])
        except BaseException:
            for path in reversed(written):
                path.unlink(missing_ok=True)
            raise
        images.copy_to_output(target)
        return PICTURES + target.name

    # --- out

    def take_out(self, work):
        """The ordinary work's identity."""
        found = self.folder.moved_out(work, lambda record: (self._write_picture if record['kind'] == 'picture' else self._write)(record))
        self.folder.changed()
        return found

    def _write(self, record):
        if record['kind'] != 'film' or 'video' not in record['files']:
            raise Refused('unsupported')
        root = Path(self.output()).resolve() / 'FreeVideo'
        identity = record.get('was')
        # A record is text anybody with the disk could have sealed: the place is made of nothing but a day and a number.
        if not isinstance(identity, str) or not library._ID.fullmatch(identity) or os.path.lexists(io_path(root / identity)):
            day = time.strftime('%Y-%m-%d', time.gmtime(min(max(record['made_at'], 0), time.time())))
            identity = '%s/%s' % (day, uuid.uuid4().hex)
        folder = io_path(root / identity)
        folder.parent.mkdir(parents=True, exist_ok=True)
        if not library._plain(folder.parent):
            raise OSError('The library folder is a link')
        folder.mkdir()
        written = []
        try:
            names = [role[len(FILE):] for role in record['files'] if role.startswith(FILE) and KEPT.fullmatch(role[len(FILE):])]
            for name in names:
                if name != SUMMARY:
                    self._copy(record['files'][FILE + name], folder / name, written, self._placing(name, record, root, identity))
            if 'prompt.txt' not in names:
                written.append(folder / 'prompt.txt')
                (folder / 'prompt.txt').write_text(record['prompt'], encoding='utf-8')
            self._copy(record['files']['video'], folder / 'video.mp4', written)
            self._put_material(record, written)
            with contextlib.suppress(OSError):
                os.utime(folder / 'video.mp4', (record['made_at'],) * 2)     # its place in the library
            if record['favourite']:
                from .monitoring import save
                written.append(folder / 'video.favorite.json')
                save(written[-1], dict(favorite=True), durable=True)
            if SUMMARY in names:
                self._copy(record['files'][FILE + SUMMARY], folder / SUMMARY, written, self._placing(SUMMARY, record, root, identity))
            else:
                from .monitoring import save
                geometry = {key: record[key] for key in ('width', 'height', 'seconds') if record[key] is not None}
                written.append(folder / SUMMARY)
                save(folder / SUMMARY, dict(success=True, geometry=geometry), durable=True)
            vaults._settled(folder)
            vaults._settled(folder.parent)
            library.library_video(self.output(), identity)      # it reads as one of the library's, or raises
        except BaseException:
            for path in reversed(written):
                path.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                folder.rmdir()
            raise
        return identity

    def _put_material(self, record, written):
        """The uploads back where the film's records name them; one that is there already stays as it is."""
        from . import private_store
        context = self.inputs()
        for role, each in record['files'].items():
            relative = role[len(FILE + MATERIAL):] if role.startswith(FILE + MATERIAL) else None
            token = private_store.classify(relative)        # only names of FreeVideo's own, never a way out of the folder
            if token is None or context is None or token[0] == 'agent':
                continue
            target = private_store._base(context['input_root']) / relative
            with private_store.LOCK:
                if os.path.lexists(target):
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                if not all(library._plain(folder) for folder in list(target.parents)[:len(Path(relative).parts) - 1]):
                    raise OSError('A folder for uploads is a link')
                private_store.claim([token])
            self._copy(each, target, written)

    @staticmethod
    def _placing(name, record, root, identity):
        """None, or what makes the bytes of this file say where the film is now: one made privately names a folder that is gone,
        and "upscale" takes no film whose request names another place."""
        if name not in PLACED:
            return None

        def placed(data):
            try:
                value = json.loads(data)
            except (ValueError, RecursionError):
                return data
            if not isinstance(value, dict):
                return data
            found = dict(value)
            if isinstance(value.get('output'), str):
                there = str(root / identity / 'video.mp4')
                before = value['output'].replace('\\', '/').rpartition('/')[0]

                def moved(each):
                    if isinstance(each, dict):
                        return {key: moved(one) for key, one in each.items()}
                    if isinstance(each, list):
                        return [moved(one) for one in each]
                    if before and isinstance(each, str) and each.replace('\\', '/').startswith(before + '/'):
                        return str(Path(there).parent.joinpath(*each[len(before) + 1:].replace('\\', '/').split('/')))
                    return each
                found = dict(moved(value), output=there)
            if name == SUMMARY and record['name'] and isinstance(value.get('editor_export'), dict):
                found['editor_export'] = dict(value['editor_export'], name=record['name'])      # an edit's, the only name the library shows
            if name.startswith('recipe') and value.get('work') == record.get('was') and 'work' in value:
                found['work'] = identity
            return data if found == value else json.dumps(found, indent=1).encode()
        return placed

    def _copy(self, each, target, written, change=None):
        whole = hashlib.sha256()
        with self.folder.vault.open(each['at']) as stream, open(target, 'xb') as out:
            written.append(target)
            if change is not None:
                if stream.size > MOST_WORDS:
                    raise ValueError('too large for what it is')
                stream = io.BytesIO(change(stream.read()))
            while data := stream.read(1 << 20):
                whole.update(data)
                out.write(data)
            out.flush()
            os.fsync(out.fileno())
            if hasattr(os, 'posix_fadvise'):
                os.posix_fadvise(out.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        with open(target, 'rb') as back:
            if _digest(back) != whole.digest():
                raise OSError('What was written does not read back')


def path_time(state):
    return state[0][1] / 1e9

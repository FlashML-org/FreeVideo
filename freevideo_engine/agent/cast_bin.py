"""Deleted characters, scenes and props, kept whole until their time is over (comfy_library.KEEP_DAYS, as the films are).

A card the user deletes goes to cast/.bin/<id>.json as it was, with everything it names; cast/.deleted keeps its tombstone beside it, so the
deletion counts for a FreeVideo from before this too. The record holds the card's files for every cleanup (private_refs.scan reads it), its finished
tasks and its tags stay, and restoring it gives the card back under its own id: what used it finds it again. Mixed into Cast.
"""
from copy import deepcopy
import json
import logging
import os
import re

from .. import shared_file, work_tags
from ..comfy_library import KEEP_DAYS
from .jobs import JobError

EVERY = 3600.       # seconds between two looks for cards whose time is over


def another_name(name, taken):
    """`name`, or with the first number from 2 that nobody has: 小满2, Mara 2."""
    if name.casefold() not in taken:
        return name
    number = 2
    while True:
        end = ('%d' if re.search('[\u0e00-\u0eff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]$', name) else ' %d') % number
        if (other := name + end).casefold() not in taken:
            return other
        number += 1


class Bin:
    def _bin(self):
        return self.directory / '.bin'

    def load_bin(self):
        """After the cards and the tombstones (Cast.load)."""
        from .cast import _check
        self.binned, self._looked = {}, None
        for path in sorted(self._bin().glob('c*.json')):
            try:
                record = json.loads(shared_file.read_text(path))
                since = record['deleted']
                if record['card']['id'] != path.stem or isinstance(since, bool) or not isinstance(since, (int, float)) or not isinstance(record['card']['name'], str):
                    raise ValueError('Not a deleted card')
                _check(record, path.stem)
            except OSError:
                continue        # not readable this time: it stays
            except (ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
                logging.getLogger(__name__).warning('A deleted cast card could not be read; it is left where it is')
                continue
            if path.stem in self.records:       # stopped before the card went, or after it was back: the card is there
                if self.jobs.owned:             # else another FreeVideo may be within that deletion, and this is its copy
                    self._drop(path.stem)
            else:
                self.binned[path.stem] = record
        self.expire()

    def _drop(self, identity):
        """Whether the record is gone from the disk."""
        try:
            (self._bin() / (identity + '.json')).unlink(missing_ok=True)
        except OSError:
            return False
        self.binned.pop(identity, None)
        return True

    def expire(self):
        """What has been here for its time goes for good. Looked for at most once an hour, and only by the FreeVideo that owns the
        folder: another one's list may be old."""
        if not self.jobs.owned:
            return
        now = self.jobs.clock()
        with self.changed:
            if self._looked is not None and 0 <= now - self._looked < EVERY:
                return
            self._looked = now
            over = [identity for identity, record in self.binned.items() if now >= record['deleted'] + KEEP_DAYS * 86400]
        if over:
            self.purge(over)

    def _named_files(self, card):
        """The input files a card names, its small picture too."""
        rows = [row['media'] for key in ('images', 'candidates') for row in card.get(key) or []]
        voice = card.get('voice') or {}
        rows += [voice.get(key) for key in ('clip', 'media')] + [card.get('_small')]
        return list(dict.fromkeys(row['file'] for row in rows if isinstance(row, dict) and isinstance(row.get('file'), str)))

    def deleted_cards(self):
        """For the page: the last deleted first."""
        self.expire()
        from ..private_store import classify
        with self.changed:
            records = sorted(self.binned.values(), key=lambda record: -record['deleted'])
            rows = [(record['card'], record['deleted'], self._picture_of(record['card'])) for record in records]
        items = []
        for card, since, picture in rows:
            size = 0
            for name in self._named_files(card):
                if classify(name):      # a file of ours: a picture of the library stays when the card goes
                    try:
                        size += os.stat(self.jobs.port.input_path(name)).st_size
                    except (OSError, ValueError, JobError):
                        pass
            items.append(dict(id=card['id'], kind=card['kind'], name=card['name'], picture=picture is not None, expires_at=since + KEEP_DAYS * 86400, bytes=size))
        return dict(keep_days=KEEP_DAYS, items=items, bytes=sum(row['bytes'] for row in items))

    def deleted_card(self, identity):
        """A card in Recently deleted as Cast.get shows one, or None: a canvas shows whom its card was of."""
        with self.changed:
            record = self.binned.get(identity)
            card = deepcopy(record['card']) if record else None
        return self._whole_view(card) if card is not None else None

    def _picture_of(self, card):
        from .cast import thumbnail
        chosen = thumbnail(card)
        return chosen.get('file') if chosen else None

    def deleted_picture(self, identity):
        """The small picture of a deleted card: WebP bytes."""
        from ..work_thumbnails import _small
        with self.changed:
            record = self.binned.get(identity)
            name = self._picture_of(record['card']) if record else None
        if name is None:
            raise FileNotFoundError(identity)
        return _small(self.jobs.port.input_path(name))[0]

    def restore(self, identities):
        """{restored: [{id, name}], lost: [id]}. A name another card has by now gets a number; nothing else of the card is changed."""
        restored, lost = [], []
        for identity in dict.fromkeys(identities):
            with self.changed:
                record = deepcopy(self.binned.get(identity))
                if record is None:
                    found = self.records.get(identity)      # back already: a second press, or another page
                    (restored.append(dict(id=identity, name=found['card']['name'])) if found else lost.append(identity))
                    continue
                record.pop('deleted')
                card = record['card']
                for key in ('deleted_at', 'deleted_by'):
                    card.pop(key, None)
                self._without_gone(card)
                name = another_name(card['name'], {other['card']['name'].casefold() for other in self.records.values() if other['card']['kind'] != 'image'})
                if name != card['name']:
                    card.update(name=name, revision=card['revision'] + 1, updated_at=self._now())
                stone = self.directory / '.deleted' / (identity + '.json')
                try:
                    stone.unlink(missing_ok=True)       # first: with it, the card would be taken for deleted (load)
                    self._save(record)
                except Exception as error:      # a picture that is gone, a full disk: it stays here, whole
                    logging.getLogger(__name__).warning('A deleted cast card could not be restored (%s)', type(error).__name__)
                    if identity in self.deleted:
                        try:
                            self._write(stone.parent, self.deleted[identity])
                        except OSError:
                            pass
                    lost.append(identity)
                    continue
                self.deleted.pop(identity, None)
                self._drop(identity)
                restored.append(dict(id=identity, name=name))
        if restored:
            self._named()
        return dict(restored=restored, lost=lost)

    def _without_gone(self, card):
        """A picture of the library that was deleted meanwhile, by the user too, is no picture of the card any more."""
        def there(row):
            name = row['media'].get('file')
            if not isinstance(name, str) or not name.startswith('freevideo-image/'):
                return True
            try:
                return os.path.lexists(self.jobs.port.input_path(name, create=True))
            except Exception:       # not known: as it was
                return True
        for key in ('images', 'candidates'):
            if card.get(key):
                card[key] = [row for row in card[key] if there(row)]

    def purge(self, identities):
        """These go for good: what only they used, their finished tasks and their tags as well."""
        gone = []
        for identity in dict.fromkeys(identities):
            with self.changed:
                record = self.binned.get(identity)
                if record is not None and os.path.lexists(self.directory / (identity + '.json')):
                    self.binned.pop(identity)       # another FreeVideo restored it since this list was read: it is a card again
                    continue
                if record is None or not self._drop(identity):
                    continue
                gone.append(identity)
                self._released(self._named_files(record['card']), immediate=True)
                self.jobs.forget_children_of('cast', identity)
        if gone:
            work_tags.forget('cast:' + identity for identity in gone)       # outside the lock: it reads and writes a file
        return dict(purged=gone)

    def delete_several(self, identities):
        """The user's: {deleted: [id], failed: [{id, reason}]}. One that is gone already counts as deleted."""
        deleted, failed = [], []
        for identity in dict.fromkeys(identities):
            try:
                if identity in self.records:
                    self.delete(identity, by='user')
                deleted.append(identity)
            except OSError as error:
                from ..comfy_library import file_reason
                failed.append(dict(id=identity, reason=file_reason(error, write=True)))
            except Exception as error:
                code = getattr(error, 'code', None)
                if code == 'not_found':
                    deleted.append(identity)
                    continue
                logging.getLogger(__name__).warning('A cast card could not be deleted (%s)', type(error).__name__)
                failed.append(dict(id=identity, reason=code or 'internal_error'))
        return dict(deleted=deleted, failed=failed)
